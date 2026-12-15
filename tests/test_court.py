"""Medium: declarations through HTTP, observed through the audit CLI."""

import json
from pathlib import Path
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import ExitStack, contextmanager
from inspect import isawaitable
from itertools import groupby, pairwise
from typing import Any

import pytest
from pydantic_ai._run_context import get_current_run_context
from pydantic_ai.messages import (
    ModelMessage, ModelMessagesTypeAdapter, ModelResponse, TextPart, ToolCallPart, ToolReturnPart, UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel, DeltaToolCall
from starlette.testclient import TestClient

from ming.web import create_app
from ming.middle.view import Officials
from tests.recorded import RECORDED, RECORDED_REPLIES


def feedback_payload(text: str):
    """The application's JSON payload inside the framework's retry wrapper."""
    return json.JSONDecoder().raw_decode(text, text.index(next(ch for ch in text if ch in "{[")))[0]


def retried(received: list[ModelMessage]) -> list:
    """Rejection feedback as the model received it: retried tool returns, and user turns that answer a response."""
    return [feedback_payload(p.content) if isinstance(p.content, str) else p.content
            for previous, m in pairwise(received) for p in m.parts
            if (isinstance(p, ToolReturnPart) and p.outcome == "retried")
            or (isinstance(p, UserPromptPart) and isinstance(previous, ModelResponse))]


def record_objects(contents):
    objects = []
    return [json.loads(content, object_hook=lambda value: objects.append(value) or value) for content in contents], objects


def replaying(
    replies: Sequence[str | ModelResponse | Exception]
    | Callable[[list[ModelMessage]], str | ModelResponse | Exception | Awaitable[str | ModelResponse | Exception]],
    received: list[ModelMessage] | None = None,
    toolsets: list[list[str]] | None = None,
    identities: list | None = None,
    continuations: dict[str, str] | None = None,
) -> FunctionModel:
    remaining = iter(replies) if not callable(replies) else iter(())

    async def reply(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        # Native async callback; model I/O alone is replaced.
        if identities is not None:
            identities.append(get_current_run_context().deps.identity)
        if received is not None:
            received.extend(_messages)
        if toolsets is not None:
            toolsets.append([tool.name for tool in _info.function_tools])
        if continuations is not None:
            queries = {p.tool_call_id: p.args_as_dict() for m in _messages for p in m.parts if isinstance(p, ToolCallPart)}

            def record_query(part: ToolReturnPart) -> dict | None:
                """Continuation args: read_records keeps its call; set_hall carries kind/key."""
                if part.tool_name == "read_records":
                    return queries[part.tool_call_id]
                result = part.model_response_object()
                if "kind" in result and "key" in result:
                    return {"kind": result["kind"], "key": result["key"]}
                return None

            pending = [p for p in _messages[-1].parts if isinstance(p, ToolReturnPart)
                       and "next" in p.model_response_object() and record_query(p) is not None]
            continuations.update({p.tool_call_id + "-next": continuations.get(p.tool_call_id, p.tool_call_id) for p in pending})
            calls = [ToolCallPart("read_records", {
                **query, "scope": {**query.get("scope", {}), "after": p.model_response_object()["next"]},
            }, tool_call_id=p.tool_call_id + "-next")
                for p in pending if (query := record_query(p)) is not None]
            # Static scripts consume field references too; callbacks own their field requests.
            if not callable(replies):
                for part in _messages[-1].parts:
                    if not isinstance(part, ToolReturnPart) or (query := record_query(part)) is None:
                        continue
                    _, objects = record_objects([part.model_response_str()])
                    # Shared references need one field read, even in repeated requested headers.
                    for index, value in enumerate({json.dumps(value["read"], sort_keys=True): value for value in objects if "read" in value}.values()):
                        call_id = f"{part.tool_call_id}-read-{index}"
                        continuations[call_id] = continuations.get(part.tool_call_id, part.tool_call_id)
                        calls.append(ToolCallPart("read_records", {
                            **query, "scope": {
                                **{k: v for k, v in query.get("scope", {}).items() if k != "after"}, "read": value["read"],
                            },
                        }, tool_call_id=call_id))
            if calls:
                return ModelResponse(parts=calls)
        result = replies(_messages) if callable(replies) else next(remaining)
        if isawaitable(result):
            result = await result
        if isinstance(result, Exception):
            raise result
        return result if isinstance(result, ModelResponse) else ModelResponse(parts=[TextPart(result)])

    async def stream_response(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        for index, part in enumerate((await reply(messages, info)).parts):
            if isinstance(part, TextPart):
                yield part.content
            elif isinstance(part, ToolCallPart):
                yield {index: DeltaToolCall(name=part.tool_name, json_args=part.args_as_json_str(), tool_call_id=part.tool_call_id)}

    return FunctionModel(reply, stream_function=stream_response)


def record_results(queries, returned, continuations):
    """Reassemble the read/next contract, independent of which fields stayed inline."""
    pages = {}
    for call_id, value in returned.items():
        key = continuations.get(call_id, call_id), json.dumps(queries[call_id].get("scope", {}).get("read"), sort_keys=True)
        pages.setdefault(key, []).append(value)
    assert all("next" not in parts[-1] for parts in pages.values())

    def assemble(parts):
        rows = []
        for row, group in groupby(parts, lambda part: part.get("fragment", {}).get("row")):
            rows.extend(group) if row is None else rows.append(json.loads("".join(part["fragment"]["text"] for part in group)))
        result = {}
        for row in rows:
            for key, value in row.items():
                if isinstance(value, list):
                    result.setdefault(key, []).extend(value)
                elif isinstance(value, dict) and key != "next":
                    result.setdefault(key, {}).update(value)
                elif key == "text":
                    result[key] = result.get(key, "") + value
                elif key != "next":
                    result[key] = value
        return result

    def resolve(value, root):
        if isinstance(value, list):
            return [resolve(item, root) for item in value]
        if isinstance(value, dict):
            if "read" in value:
                content = assemble(pages[root, json.dumps(value["read"], sort_keys=True)])
                return resolve(next(content[key] for key in ("items", "object", "text") if key in content), root)
            return {key: resolve(item, root) for key, item in value.items()}
        return value

    return {root: resolve(assemble(parts), root) for (root, reference), parts in pages.items() if reference == "null"}


def configured_directory(directory):
    """An isolated player profile for tests using recorded model responses."""
    (directory / "settings.json").write_text(json.dumps({"model": "recorded", "base_url": "http://127.0.0.1:1/v1"}))
    return directory


@contextmanager
def reopening(directory):
    """Each open ends the previous application's lifespan before creating another."""
    with ExitStack() as clients:
        def open_client():
            clients.close()
            return clients.enter_context(TestClient(create_app(directory)))

        yield open_client


@pytest.mark.parametrize("game_db", ["first_night"], indirect=True)
@pytest.mark.parametrize("acting", [None, "holders", "acting"], ids=["holders", "acting-cabinet", "acting-chief"])
def test_common_declaration_updates_entities_and_displaces_incumbent_atomically(game_db, steps, audit, acting):
    case = json.loads((RECORDED / "appointments.json").read_text())
    replacement = json.loads((RECORDED / "appointments_replace_aliases.json").read_text())
    if acting:
        case["parsed"] = json.loads(case["reply"])
        case["parsed"]["facts"].extend([
            {"entity_type": "incumbency", "entity": office, "create": False, "text": "", "changes": changes}
            for office, changes in (
                ("内阁大学士", [{"field": "holders", "value": []}, {"field": "acting", "value": ["黄立极"]}]),
                ("司礼监掌印太监", [{"field": "holders", "value": []}, {"field": "acting", "value": ["王体乾"]}]),
                ("内阁首辅", [{"field": "holders", "value": ["黄立极"] if acting == "holders" else []},
                            *([{"field": "acting", "value": ["黄立极"]}] if acting == "acting" else [])]),
                ("户部尚书", [{"field": "acting", "value": ["毕自严"]}]),
            )
        ])
        case["reply"] = json.dumps(case["parsed"])
    received = []
    steps["NightDeclaration"] = replaying([case["reply"], replacement["reply"], replacement["reply"]], received)
    before = {e["key"]: e for e in audit(game_db)["entities"] if e["kind"] == "person"}
    with TestClient(create_app(game_db.parent)) as client:
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        client.post("/actions", json={"action": "dismiss"}).raise_for_status()
        client.portal.call(client.app.state.web.game.drain)
        state = client.get("/state").json()["game"]
        assert state["failure"] is None
        assert state["night"]["result"] == "translated"
        ledger = audit(game_db)
        held = {(e["data"]["office"], e["data"]["territory"]): e["data"]["holders"] for e in ledger["entities"] if e["kind"] == "incumbency"}
        assert held[("户部右侍郎", "")] == ["杨嗣昌"]
        assert held[("户部尚书", "")] == ["徐光启"]
        assert held[("內承運庫掌印太监", "")] == ["徐光启"]
        assert set(held[("内阁大学士", "")]) == (set() if acting else {"黄立极", "施凤来", "张瑞图", "韩爌", "毕自严"})
        assert held[("中极殿大学士", "")] == ["李国普"]
        assert held[("知府", "陕西西安府")] == ["李待问"]
        assert held[("巡抚", "山西大同镇")] == ["王绍徽"]
        xian = next(e for e in ledger["entities"] if e["kind"] == "incumbency" and e["data"]["office"] == "知府" and e["data"]["territory"] == "陕西西安府")
        assert [f["detail"]["actual"]["holders"] for f in ledger["facts"] if f["entity_id"] == xian["id"] and f["kind"] == "changed"] == [["杨嗣昌"], ["李待问"]]
        shown = next(e for e in client.get("/records").json()["entities"] if e["kind"] == "person" and e["key"] == "徐光启")
        assert {(a["office"], a["territory"]) for a in shown["data"]["appointments"]} == {("户部尚书", ""), ("內承運庫掌印太监", "")}
        assert held[("知县", "保定府新城县")] == ["李待问"]
        assert held[("知县", "济南府新城县")] == ["练国事"]
        people = {e["key"]: e for e in ledger["entities"] if e["kind"] == "person"}
        assert {k: e["data"] for k, e in people.items()} == {k: e["data"] for k, e in before.items()}
        assert not any({"office", "office_type", "office_region"} & e["data"].keys() for e in people.values())
        assert any(f["entity_id"] == people["郭允厚"]["id"] and f["kind"] == "displaced" for f in ledger["facts"])
        dossier = json.loads((RECORDED / "appointment_dossiers.json").read_text())
        received = []
        steps["scene"] = replaying(ModelMessagesTypeAdapter.validate_python(dossier["messages"]), received)
        client.post("/actions", json={"action": "open"}).raise_for_status()
        client.post("/actions", json={"action": "say", "words": dossier["words"]}).raise_for_status()
        assert client.get("/state").json()["game"]["failure"] is None
        returned = {p.model_response_object()["entities"][0]["key"]: p.model_response_object()
                    for m in received for p in m.parts
                    if isinstance(p, ToolReturnPart) and p.tool_name == "read_records"}
        assert {(a["office"], a["territory"]) for a in returned["徐光启"]["entities"][0]["data"]["appointments"]} == {("户部尚书", ""), ("內承運庫掌印太监", "")}
        assert returned["郭允厚"]["entities"][0]["data"]["appointments"] == []
        assert [(e["detail"]["office"], e["detail"]["territory"], e["detail"]["holders"]) for e in returned["郭允厚"]["facts"] if e["kind"] == "displaced"] == [("户部尚书", "", ["徐光启"])]
        urgent = []
        steps["urgent"] = replaying([RECORDED_REPLIES["urgent"]], urgent)
        client.post("/actions", json={"action": "dismiss"}).raise_for_status()
        client.portal.call(client.app.state.web.game.drain)
        assert client.get("/state").json()["game"]["night"]["result"] == "translated"
        after = audit(game_db)
        held = {(e["data"]["office"], e["data"]["territory"]): e["data"]["holders"] for e in after["entities"] if e["kind"] == "incumbency"}
        assert held[("户部尚书", "")] == ["毕自严"]
        assert held[("內承運庫掌印太监", "")] == ["徐光启"]
        assert held[("户部右侍郎", "")] == []
        assert held[("知县", "保定府新城县")] == ["王绍徽"]
        assert held[("知县", "济南府新城县")] == ["练国事"]
        assert held[("巡抚", "陕西")] == held[("巡抚", "山西")] == ["洪承畴"]
        assert {e["key"]: e["data"] for e in after["entities"] if e["kind"] == "person"} == {k: e["data"] for k, e in before.items()}
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        assert audit(game_db) == after
        returned = client.portal.call(
            client.app.state.web.game.court.read.read_records, Officials(people=["毕自严"]), None, ["国库", "郭允厚"],
        )
        assert next(e["data"]["taels"] for e in returned["entities"] if e["key"] == "国库") == 3200000
        assert not {"dossier", "seed_guilt", "loyalty"}.intersection(
            next(e["data"] for e in returned["entities"] if e["key"] == "郭允厚")
        )
        client.post("/actions", json={"action": "month"}).raise_for_status()
        state = client.get("/state").json()["game"]
        assert (state["failure"], state["date"]["month"]) == (None, 11)
        assert urgent
        assert {p["key"] for p in json.loads(urgent[0].parts[0].content)["speakers"]} == {"黄立极", "王体乾"}
        if acting:
            assert held[("内阁首辅", "")] == (["黄立极"] if acting == "holders" else [])
            received = []
            steps["scene"] = replaying([ModelResponse(parts=[
                ToolCallPart("read_records", {"kind": "office", "key": office}, tool_call_id=office)
                for office in ("内阁大学士", "内阁首辅", "司礼监掌印太监", "户部尚书")
            ]), "done"], received)
            client.post("/actions", json={"action": "open"}).raise_for_status()
            client.post("/actions", json={"action": "say", "words": "查任职"}).raise_for_status()
            returned = {p.tool_call_id: p.model_response_object() for m in received for p in m.parts if isinstance(p, ToolReturnPart)}
            assert returned["内阁大学士"]["appointments"][0]["acting"] == ["黄立极"]
            assert returned["内阁首辅"]["appointments"][0][acting] == ["黄立极"]
            assert returned["司礼监掌印太监"]["status"] == "acting"
            assert returned["户部尚书"]["status"] == "occupied"
            assert returned["户部尚书"]["appointments"][0]["acting"] == ["毕自严"]
            return
        # Income is a one-month contract, independent of the appointment matrix.
        ledger = audit(game_db)
        for name, amount in (("节慎库", 3), ("常盈库", 5)):
            assert [f["detail"]["amount"] for f in ledger["facts"] if f["kind"] == "monthly_income" and f["detail"]["account"] == name] == [amount]
            assert next(e["data"]["taels"] for e in ledger["entities"] if e["kind"] == "account" and e["key"] == name) == {"节慎库": 600000, "常盈库": 1200000}[name] + amount * 10000
        case = json.loads((RECORDED / "cabinet_wei.json").read_text())["cases"]
        # The urgent writers are in office before this month's declaration lands.
        # Joining the cabinet is a local prerequisite only.
        for name, expected, month in (("chief_swap", ["施凤来"], 12), ("chief_exit", [], 1), ("chief_join", ["崔呈秀"], 1), ("chief_invalid", ["崔呈秀"], 2), ("chief_vacancy", [], 3)):
            received = []
            urgent = []
            steps["urgent"] = replaying([RECORDED_REPLIES["urgent"]], urgent)
            if name == "chief_join":
                steps["NightDeclaration"] = replaying([json.dumps({"decrees": [], **case[name]}, ensure_ascii=False)], received)
                client.post("/actions", json={"action": "open"}).raise_for_status()
                client.post("/actions", json={"action": "dismiss"}).raise_for_status()
                client.portal.call(client.app.state.web.game.drain)
            else:
                steps["Declaration"] = replaying([json.dumps(case[name], ensure_ascii=False)] * 2, received)
                client.post("/actions", json={"action": "month"}).raise_for_status()
                assert {p["key"] for p in json.loads(urgent[0].parts[0].content)["speakers"]} == {
                    *held[("内阁首辅", "")], *held[("司礼监掌印太监", "")],
                }
            state = client.get("/state").json()["game"]
            assert (state["failure"], state["date"]["month"]) == (None, month)
            if name == "chief_join":
                assert state["night"]["result"] == "translated"
            ledger = audit(game_db)
            held = {(e["data"]["office"], e["data"]["territory"]): e["data"]["holders"] for e in ledger["entities"] if e["kind"] == "incumbency"}
            assert held[("内阁首辅", "")] == expected
            if name == "chief_swap":
                assert "黄立极" in held[("内阁大学士", "")]
                assert any(f["kind"] == "displaced" and f["detail"]["office"] == "内阁首辅" and f["entity_id"] == people["黄立极"]["id"] for f in ledger["facts"])
            elif name == "chief_exit":
                assert "施凤来" not in held[("内阁大学士", "")]
                assert {f["detail"]["office"] for f in ledger["facts"] if f["kind"] == "displaced" and f["entity_id"] == people["施凤来"]["id"]} >= {"内阁大学士", "内阁首辅"}
            elif name == "chief_join":
                assert "崔呈秀" in held[("内阁大学士", "")]
                assert held[("兵部尚书", "")] == ["崔呈秀"]
            elif name == "chief_invalid":
                assert retried(received)[0]["field"] == "facts[0].changes[0].value[0]"
            assert len([f for f in ledger["facts"] if f["kind"] == "unhandled"]) == int(name in {"chief_invalid", "chief_vacancy"})
        # Border appointments and replacement have ordering, but no month clock.
        case = json.loads((RECORDED / "border_appointments.json").read_text())["cases"]
        for name in ("wei", "wei_replace"):
            steps["NightDeclaration"] = replaying([json.dumps({"decrees": [], **case[name]}, ensure_ascii=False)])
            client.post("/actions", json={"action": "open"}).raise_for_status()
            client.post("/actions", json={"action": "dismiss"}).raise_for_status()
            client.portal.call(client.app.state.web.game.drain)
            state = client.get("/state").json()["game"]
            assert (state["failure"], state["night"]["result"], state["date"]["month"]) == (None, "translated", 3)
        ledger = audit(game_db)
        held = {(e["data"]["office"], e["data"]["territory"]): e["data"]["holders"] for e in ledger["entities"] if e["kind"] == "incumbency"}
        assert held[("正千户", "北直隶兴和千户所")] == ["杨嗣昌"]
        assert held[("卫指挥使", "辽东宁远卫")] == ["练国事"]
        assert held[("卫指挥使", "北直隶延庆卫")] == ["郭允厚"]
        assert held[("卫指挥使", "山西天成卫")] == ["李待问"]
        assert held[("总兵官", "辽东锦州")] == ["孙传庭"]
        assert held[("总兵官", "辽东广宁中屯卫")] == ["练国事"]
        assert held[("卫指挥使", "北直隶山海卫")] == ["郭允厚"]
        assert held[("卫指挥使", "山海关")] == ["孙传庭"]
        assert held[("卫指挥使", "山西高山卫")] == ["卢象升"]
        assert held[("正千户", "山西高山守御千户所")] == ["毕自严"]
        assert held[("卫指挥使", "山西镇虏卫")] == ["洪承畴"]
        assert {(f["entity_id"], f["detail"]["office"], f["detail"]["territory"]) for f in ledger["facts"] if f["kind"] == "displaced"} >= {
            (people["李待问"]["id"], "卫指挥使", "北直隶延庆卫"),
            (people["卢象升"]["id"], "卫指挥使", "山西天成卫"),
        }
        assert {e["key"]: e["data"] for e in ledger["entities"] if e["kind"] == "person"} == {k: e["data"] for k, e in before.items()}


REFORMS = {
    "reform": {"maxItems": 1},
    "capital_reform": "office",
    "missing_territory": {"territory": "required"},
    "local_reform": {"maxItems": 1},
    "local_reform_unresolved": {"maxItems": 1},
    "overstaffed": {"maxItems": 1},
}


def declaration_replies(case, numeric_cases, monthly):
    if case in REFORMS:
        capital = ("office", "户部右侍郎", "multiple", True)
        dongjiang = ("incumbency", "东江游击将军", "multiple", False)
        if case == "reform":
            facts = [capital, ("incumbency", "户部右侍郎", "holders", ["徐光启", "毕自严"])]
            first = facts[::-1]
        elif case == "capital_reform":
            first = [("incumbency", "户部右侍郎", "multiple", True)]
            facts = [capital]
        elif case == "missing_territory":
            rule = ("office", "户部员外郎", "external", True)
            first = [rule, ("incumbency", "户部员外郎", "holders", ["徐光启"])]
            facts = [rule, ("incumbency", "陕西户部员外郎", "holders", ["徐光启"])]
        elif case == "local_reform_unresolved":
            first = facts = [dongjiang]
        elif case == "local_reform":
            first = [dongjiang, ("incumbency", "东江游击将军", "holders", ["耿仲明", "尚可喜"])]
            facts = [dongjiang, ("incumbency", "东江游击将军", "holders", ["耿仲明"]),
                     ("incumbency", "山东登州府游击将军", "holders", ["尚可喜"]),
                     ("incumbency", "辽东游击将军", "holders", ["曹文诏", "卢象升"]),
                     ("incumbency", "陕西游击将军", "multiple", False)]
        else:
            first = [("office", "游击将军", "multiple", False)]
            facts = [("incumbency", "辽东游击将军", "multiple", True), ("incumbency", "陕西游击将军", "multiple", True),
                     *first, ("incumbency", "东江游击将军", "multiple", True)]
        return [json.dumps({"decrees": [], "facts": [
            {"entity_type": kind, "entity": title, "create": False, "text": "", "changes": [{"field": field, "value": value}]}
            for kind, title, field, value in items
        ]}, ensure_ascii=False) for items in (first, facts)]
    reply = (json.dumps({"facts": [f for f in json.loads(json.loads((RECORDED / "range_v9.json").read_text())["reply"])["facts"]
                                  if f["entity_type"] != "person"]}) if case != "purpose_region" else
             json.dumps(json.loads((RECORDED / "declarations_v9.json").read_text())["cases"]["purpose_region"], ensure_ascii=False))
    if case in numeric_cases.keys() - {"scale_recorded", "fiscal_recorded"}:
        reply = json.dumps({"facts": [
            {"entity_type": kind, "entity": name, "create": False, "text": "",
             "changes": [{"field": field, "value": value}]}
            for kind, name, field, value, _ in numeric_cases[case]
        ]})
    recording = {
        "provincial_county": "month_provincial_county.txt",
        "scale_recorded": "month_scale_1982.json",
        "fiscal_recorded": "month_fiscal_values_1982.txt",
    }.get(case)
    reply = (RECORDED / recording).read_text() if recording else reply
    reply = json.dumps({"facts": json.loads(reply)["facts"]}) if case == "provincial_county" else reply
    if case.startswith("acting") or case in {"unqualified", "capital_territory"}:
        reply = {"facts": [{"entity_type": "incumbency", "entity": "陕西巡抚" if case.startswith("acting") else {"unqualified": "巡抚", "capital_territory": "陕西户部尚书"}[case], "create": False,
                            "changes": [*([{"field": "holders", "value": ["洪承畴"]}] if case == "acting_coexist" else []),
                                        {"field": "acting" if case.startswith("acting") else "holders", "value": ["毕自严"]}], "text": ""}]}
        reply["facts"] += ([{**reply["facts"][0], "changes": [{"field": "acting", "value": []}]}]
                           if case == "acting_withdraw" else [])
        reply = json.dumps(reply, ensure_ascii=False)
    reply = reply if monthly else json.dumps({"decrees": [], **json.loads(reply)}, ensure_ascii=False)
    return (
        ModelMessagesTypeAdapter.validate_python(json.loads((RECORDED / "declarations_1972.json").read_text())["cases"][case])
        if case == "bad_territory_retry" else
        [reply.replace('["毕自严"]', '["毕自严", "徐光启"]'), reply] if case == "acting_invalid" else [reply, reply]
    )


def assert_reform(
    case: str, received: list[ModelMessage], rows: dict[tuple[str, str], dict[str, Any]], facts: list[dict[str, Any]],
) -> None:
    feedback = retried(received)
    assert [r["expected"] for r in feedback] == [REFORMS[case]]
    seats = {(e["data"]["office"], e["data"]["territory"]): e["data"] for e in rows.values() if e["kind"] == "incumbency"}
    if case == "reform":
        assert seats["户部右侍郎", ""]["holders"] == ["徐光启", "毕自严"]
    elif case == "capital_reform":
        assert rows["office", "户部右侍郎"]["data"]["multiple"] is True
    elif case == "missing_territory":
        assert feedback[0]["field"] == "facts[1].entity"
        assert seats["户部员外郎", "陕西"]["holders"] == ["徐光启"]
    elif case == "local_reform_unresolved":
        assert seats["游击将军", "东江"]["holders"] == ["耿仲明", "尚可喜"]
        assert not any(f["kind"] in {"changed", "displaced"} for f in facts)
    elif case == "local_reform":
        assert feedback[0]["field"] == "facts[1].changes[0].value"
        assert rows["office", "游击将军"]["data"]["multiple"] is True
        assert seats["游击将军", "东江"]["multiple"] is False
        assert seats["游击将军", "东江"]["holders"] == ["耿仲明"]
        assert seats["游击将军", "山东登州府"]["holders"] == ["尚可喜"]
        assert seats["游击将军", "辽东"]["holders"] == ["曹文诏", "卢象升"]
        assert [f["entity_id"] for f in facts if f["kind"] == "displaced"] == [rows["person", "尚可喜"]["id"]]
    else:
        assert rows["office", "游击将军"]["data"]["multiple"] is False
        assert seats["游击将军", "辽东"]["multiple"] is False
        assert seats["游击将军", "东江"]["multiple"] is True
        assert seats["游击将军", "东江"]["holders"] == ["耿仲明", "尚可喜"]
    if case in {"local_reform", "overstaffed"}:
        assert seats["游击将军", "陕西"]["multiple"] is False
        assert seats["游击将军", "陕西"]["holders"] == []


@pytest.mark.parametrize("case,game_db", [
    (case, "county_night" if case == "provincial_county" else "opening_db")
    for case in ["range", "purpose_region", "provincial_county", "bad_territory_retry", "acting", "acting_coexist", "acting_withdraw", "acting_invalid", "unqualified", "capital_territory", *REFORMS, "scale_recorded", "scale_bounds", "scale_invalid", "salary_invalid", "maintenance_invalid", "fiscal_recorded"]
], indirect=["game_db"])
def test_recorded_r2_reply_lands(game_db, steps, audit, case):
    received = []
    numeric_cases = {
        "scale_recorded": (("region", "陕西", "public_support", -2, 30),),
        "fiscal_recorded": (
            ("fiscal", "工程_base", "value", 8, 8),
            ("fiscal", "工程_rate", "value", 3.5, 3.5),
            ("account", "国库", "taels", 123456, pytest.approx(12110925.2869425)),
        ),
        "scale_bounds": (
            ("region", "河南", "public_support", 80, 100),
            ("region", "山东", "public_support", -80, 0),
            ("power", "蒙古", "satisfaction", -5, 35),
            ("power", "大明", "satisfaction", 80, 100),
            ("power", "后金", "satisfaction", -50, 0),
        ),
        "scale_invalid": (("region", "河南", "public_support", "bad", 40),),
        "salary_invalid": (("army", "京营", "salary_rate", "bad", 1.0),),
        "maintenance_invalid": (("building", "京营火器局", "maintenance", "bad", 1),),
    }
    monthly = case in {"provincial_county", "bad_territory_retry", "scale_recorded", "fiscal_recorded"}
    steps["Declaration" if monthly else "NightDeclaration"] = replaying(declaration_replies(case, numeric_cases, monthly), received)
    with TestClient(create_app(game_db.parent)) as client:
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        for action in (("month",) if monthly else ("open", "dismiss")):
            client.post("/actions", json={"action": action}).raise_for_status()
        client.portal.call(client.app.state.web.game.drain)
        state = client.get("/state").json()["game"]
        assert state["failure"] is None
        assert state["date"]["month"] == (11 if monthly else 10)
        assert "entities" not in json.loads(received[0].parts[0].content.split("\n", 1)[1])
        ledger = audit(game_db)
        assert sum(f["kind"] == "unhandled" for f in ledger["facts"]) == int(case in {
            "unqualified", "capital_territory", "scale_invalid", "salary_invalid", "maintenance_invalid", "local_reform_unresolved",
        })
        rows = {(e["kind"], e["key"]): e for e in ledger["entities"]}
        for kind, name, field, _, expected in numeric_cases.get(case, ()):
            assert rows[(kind, name)]["data"][field] == expected
        if case in REFORMS:
            assert_reform(case, received, rows, ledger["facts"])
        elif case == "fiscal_recorded":
            assert [f["detail"]["actual"]["value"] for f in ledger["facts"]
                    if f["entity_id"] == rows[("fiscal", "工程_rate")]["id"] and f["kind"] == "changed"] == [3, 3.5]
            payment = next(f["detail"] for f in ledger["facts"]
                           if f["kind"] == "monthly_payment" and f["detail"]["recipient"] == "工程_base")
            assert payment["due"] == pytest.approx(8 * 3.5 / 100)
            assert payment["paid"] == payment["due"]
            donations = [f["detail"] for f in ledger["facts"]
                         if f["kind"] == "changed" and "taels" in f["detail"]["actual"]]
            assert [(f["nominal"]["taels"], f["actual"]["taels"], f.get("counterpart"))
                    for f in donations] == [(123456, 123456, None)]
            assert not [f for f in ledger["facts"] if f["kind"] == "received"]
        elif case in numeric_cases and case.endswith("invalid"):
            assert retried(received)[0]["field"] == "facts[0].changes[0].value"
            assert not [f for f in ledger["facts"] if f["kind"] == "changed"]
        elif case.startswith("acting"):
            appointment = next(e["data"] for e in ledger["entities"] if e["kind"] == "incumbency" and e["data"]["office"] == "巡抚" and e["data"]["territory"] == "陕西")
            assert appointment["holders"] == (["洪承畴"] if case == "acting_coexist" else [])
            assert appointment["acting"] == ([] if case == "acting_withdraw" else ["毕自严"])
            assert [content["expected"] for content in retried(received)] == ([{"maxItems": 1}] if case == "acting_invalid" else [])
            assert [f["detail"]["role"] for f in ledger["facts"]
                    if f["kind"] == "displaced"] == (["acting"] if case == "acting_withdraw" else [])
            shown = next(e["data"] for e in client.get("/records").json()["entities"] if e["kind"] == "person" and e["key"] == "毕自严")
            assert any(a["role"] == "acting" and a["territory"] == "陕西" for a in shown["appointments"]) == (case != "acting_withdraw")
            assert ("identity_description" in shown) == (case == "acting_withdraw")
            steps["scene"] = replaying([ModelResponse(parts=[ToolCallPart("read_records", {"kind": "office", "key": "陕西巡抚"}, tool_call_id="acting")]), "done"], received)
            client.post("/actions", json={"action": "open"}).raise_for_status()
            client.post("/actions", json={"action": "say", "words": "目前陕西巡抚可有？最高长官是谁？"}).raise_for_status()
            result = next(p.model_response_object() for m in received for p in m.parts if isinstance(p, ToolReturnPart) and p.tool_call_id == "acting")
            assert result["status"] == {"acting_coexist": "occupied", "acting_withdraw": "vacant"}.get(case, "acting")
            assert result["appointments"][0]["acting"] == appointment["acting"]
            assert result["appointments"][0]["holders"] == appointment["holders"]
            ledger = audit(game_db)
        elif case in {"unqualified", "capital_territory"}:
            failure = retried(received)[0]
            assert failure["expected"] == {
                "unqualified": {"status": "territory_required", "territories": ["北直隶保定六府"], "pairs": []},
                "capital_territory": {"status": "office_not_found", "territories": [], "pairs": []},
            }[case]
            assert not any(e["kind"] == "incumbency" and (e["data"]["office"], e["data"]["territory"]) in {("巡抚", ""), ("户部尚书", "陕西")} for e in ledger["entities"])
        elif case == "range":
            assert rows[("army", "京营")]["data"]["firearm_equipment"] == 100
            assert rows[("army", "京营")]["data"]["cannon_equipment"] == 0
            assert rows[("fiscal", "宗室禄米_base")]["data"]["payment_policy"] == {"factor": 1, "defer": 0}
            actual = {f["entity_id"]: f["detail"] for f in ledger["facts"] if f["kind"] == "changed"}
            assert actual[rows[("fiscal", "宗室禄米_base")]["id"]]["nominal"]["payment_policy"] == {"factor": 1.5, "defer": -0.5}
        elif case == "provincial_county":
            assert {f["detail"]["origin_ref"] for f in ledger["facts"] if f["kind"] == "changed"} == {
                e["id"] for e in ledger["entities"] if e["kind"] == "decree"
            }
            assert next(e["data"]["holders"] for e in ledger["entities"] if e["kind"] == "incumbency"
                        and e["data"]["office"] == "知县" and e["data"]["territory"] == "保定府新城县") == ["徐应秋"]
            assert not retried(received)
        elif case == "bad_territory_retry":
            assert [f["entity_id"] for f in ledger["facts"] if f["kind"] == "changed"] == [rows["territory", "保定府新城县"]["id"]]
            assert set(retried(received)[0]["expected"]["territory"]) == {
                "保定府新城县", "济南府新城县", "建昌府新城县", "杭州府新城县",
            }
        elif case == "purpose_region":
            assert [(f["detail"]["actual"], f["detail"]["purpose"]) for f in ledger["facts"]
                    if f["entity_id"] == rows[("region", "陕西")]["id"] and f["kind"] == "received"] == [(10000, "专项")]
            assert "arrears" not in rows[("region", "陕西")]["data"]
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        assert audit(game_db) == ledger


@pytest.mark.parametrize("game_db", ["first_night"], indirect=True)
def test_translation_queries_preserve_two_table_permissions(game_db, steps, audit):
    recording = json.loads((RECORDED / "declarations_1972.json").read_text())["cases"]
    catalogue = {
        ("office", "户部尚书"): {"aliases": ["别" * 1500], "description": "明" * 2500},
        ("office", "礼部尚书"): {"description": "首" * 5500},
        ("office", "兵部尚书"): {"aliases": ["短" * 500, "长" * 7000], "description": "中" * 2500},
        ("office", "刑部尚书"): {"description": "尾" * 2500},
    }
    received = []
    offices = ["陕西巡抚", "巡抚", "新城知县", "西安知府", "内阁大学士", "陕西巡府", "不存在的官职", "内阁大学士"]
    probes = {
        "departments": {"kind": "office"},
        "nanjing-group": {"kind": "office", "scope": {"department": "南京守备"}},
        "nanjing-office": {"kind": "office", "key": "南京守备"},
        "sili": {"kind": "office", "scope": {"department": "司礼监"}},
        "largest-group": {"kind": "office", "scope": {"department": "户部"}},
        "sili-holder": {"kind": "office", "key": "司礼监掌印太监"},
        "east-holder": {"kind": "office", "key": "东厂提督"},
        "canonical": {"key": "户部尚书"},
        "inline-office": {"kind": "office", "key": "户部尚书"},
        "capital-army": {"kind": "army", "key": "京营"},
        "capital-offices": {"kind": "office", "scope": {"department": "京营"}},
        "counties": {"kind": "territory", "scope": {"region": "北直隶 / 京师", "level": "县"}},
        "empty-date": {"date": {"year": 1400, "month": 1}},
        "single-date": {"date": {"year": 1500, "month": 1}},
        "date-end": {"date": {"year": 1500, "month": 1}, "scope": {"after": {"row": 1}}},
        "bad-date-end": {"date": {"year": 1500, "month": 1}, "scope": {"after": {"row": 2}}},
        "bad-cursor": {"kind": "office", "scope": {"after": {"row": 1_000_000}}},
        "bad-office-character": {"kind": "office", "scope": {"after": {"character": 5}}},
        "bad-person-character": {"kind": "person", "scope": {"after": {"character": 5}}},
        "bad-material-character": {"kind": "person", "key": "郭允厚", "scope": {"after": {"character": 5}}},
        "missing-after": {"kind": "person", "key": "不存在的人", "scope": {"after": {"row": 1_000_000}}},
    }
    for name, case in (("NightDeclaration", "night_catalogue_queries"), ("Declaration", "catalogue_queries")):
        steps[name] = replaying(ModelMessagesTypeAdapter.validate_python(recording[case]), received)
    steps["simulation"] = replaying(
        [ModelResponse(parts=[ToolCallPart("read_records", {"kind": "incumbency", "key": offices}, tool_call_id="batch"),
                              ToolCallPart("read_records", {"kind": "person", "key": ["郭允厚", "郭允厚"], "date": {"year": 1600, "month": 1}}, tool_call_id="people"),
                              ToolCallPart("read_records", {}, tool_call_id="empty"),
                              *(ToolCallPart("read_records", args, tool_call_id=label) for label, args in probes.items()),
                              *(ToolCallPart("read_records", {"key": key}, tool_call_id=f"names-{i}")
                                for i, key in enumerate(["郭允厚", "郭尚书", "毕自严", "南户部", ["郭允厚", "毕自严"], ["郭尚书", "毕尚书"]])),
                              *(ToolCallPart("read_records", {"kind": "incumbency", "key": name}, tool_call_id=name)
                                for name in dict.fromkeys(offices))]),
         RECORDED_REPLIES["simulation"]], received,
    )
    with TestClient(create_app(game_db.parent)) as client:
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        for name, case in catalogue.items():
            client.app.state.web.game.court.record(name, [("changed", {})], case)
        client.app.state.web.game.court.record(("person", "郭允厚"), [("reported", {
            "date": {"year": 1500, "month": 1}, "audience": "public", "text": "",
        })], {"aliases": ["郭允厚", "郭尚书", "郭户部", "户部尚书"]})
        client.post("/actions", json={"action": "dismiss"}).raise_for_status()
        client.portal.call(client.app.state.web.game.drain)
        client.post("/actions", json={"action": "month"}).raise_for_status()
        assert client.get("/state").json()["game"]["failure"] is None
    queries = {p.tool_call_id: p.args_as_dict() for m in received for p in m.parts if isinstance(p, ToolCallPart)}
    results = {p.tool_call_id: p.model_response_object() for m in received for p in m.parts if isinstance(p, ToolReturnPart)}
    assert all(len(p.model_response_str().encode("utf-8")) <= 20_000 for m in received for p in m.parts if isinstance(p, ToolReturnPart))
    observed = {name: results.pop(name) for name in probes}
    queries = {name: args for name, args in queries.items() if name not in probes}
    assert {row["department"] for row in observed["departments"]["catalogue"]} >= {"司礼监", "南京守备", "京营"}
    assert {row["key"] for row in observed["nanjing-group"]["catalogue"]} >= {"南京守备"}
    assert observed["nanjing-office"]["status"] in {"occupied", "vacant", "acting"}
    assert {row["key"] for row in observed["sili"]["catalogue"]} >= {"司礼监掌印太监", "司礼监秉笔太监"}
    assert all("description" in row for row in observed["sili"]["catalogue"])
    assert "户部尚书" in {row["key"] for row in observed["largest-group"]["catalogue"]}
    assert observed["sili-holder"]["appointments"][0]["holders"] == ["王体乾"]
    assert observed["east-holder"]["appointments"][0]["holders"] == ["魏忠贤"]
    assert {"description", "description_source"} <= observed["sili-holder"]["entities"][0]["data"].keys()
    assert [(row["kind"], row["key"]) for row in observed["canonical"]["entities"]] == [("office", "户部尚书")]
    assert all("next" not in observed[name] and observed[name]["entities"][0]["data"][field] == value
               for name in ("canonical", "inline-office") for field, value in catalogue["office", "户部尚书"].items())
    assert {row["kind"] for row in observed["capital-army"]["entities"]} == {"army"}
    assert {row["kind"] for row in observed["capital-offices"]["catalogue"]} == {"office"}
    assert "保定府新城县" in {row["key"] for row in observed["counties"]["catalogue"]}
    catalogue = {(row["kind"], row["key"]): row["data"] for row in audit(game_db)["entities"]}
    assert all(catalogue[row["kind"], row["key"]][field] == value
               for name, args in probes.items() for field, value in args.get("scope", {}).items()
               if field in {"department", "region", "level"} for row in observed[name]["catalogue"])
    assert observed["empty-date"] == observed["date-end"] == {"catalogue": []}
    assert [(row["kind"], row["key"]) for row in observed["single-date"]["catalogue"]] == [("person", "郭允厚")]
    assert observed["missing-after"]["status"] == "not_found"
    assert all(observed[label] == {"status": "invalid_cursor"} for label in (
        "bad-cursor", "bad-date-end", "bad-office-character", "bad-person-character", "bad-material-character",
    ))
    batches = [[(
        {field: result.get(field) for field in ("status", "appointments", "territories", "pairs", "names_and_aliases")},
        [e["id"] for e in result.get("entities", [])],
        [(f["entity_id"], f["kind"]) for f in result.get("facts", [])],
    ) for result in batch] for batch in (results.pop("batch")["offices"], [results[name] for name in offices])]
    assert batches[0] == batches[1]
    queries.pop("batch")
    assert {row["kind"] for row in results.pop("empty")["catalogue"]} >= {"office", "territory", "person"}
    queries.pop("empty")
    people = results.pop("people")
    queries.pop("people")
    assert [(e["kind"], e["key"]) for e in people["entities"]] == [("person", "郭允厚")]
    assert people["facts"] == []
    assert people["entities"][0]["data"]["appointments"][0]["office"] == "户部尚书"
    assert [results.pop(f"names-{i}") for i in (0, 2, 4)] == [results.pop(f"names-{i}") for i in (1, 3, 5)]
    queries = {call_id: query for call_id, query in queries.items() if not call_id.startswith("names-")}
    for call_id, query in queries.items():
        result = results[call_id]
        if query.get("kind") == "incumbency":
            name = query["key"]
            assert result["status"] == {
                "陕西巡抚": "vacant", "巡抚": "territory_required", "新城知县": "territory_required", "西安知府": "vacant",
                "内阁大学士": "occupied", "陕西巡府": "office_not_found", "不存在的官职": "office_not_found",
            }[name]
            if name in {"巡抚", "新城知县"}:
                assert set(result["territories"]) == {
                    "巡抚": {"北直隶保定六府"},
                    "新城知县": {"保定府新城县", "济南府新城县", "建昌府新城县", "杭州府新城县"},
                }[name]
            elif name in {"陕西巡府", "不存在的官职"}:
                assert ("巡抚" in result["names_and_aliases"]["office"]) if name == "陕西巡府" else result["names_and_aliases"] == {}
        elif query.get("key") in {"保定府新城县", "北直隶保定府新城县", "户部尚书"}:
            assert len(result["entities"]) == 1
            assert result["facts"] == []
            assert result["entities"][0]["kind"] in {"office", "territory"}
            assert query.get("key") != "户部尚书" or (result["status"] == "occupied" and result["appointments"][0]["holders"] == ["郭允厚"])
        elif query.get("key") in {"新城县", "县"}:
            assert result["status"] == "not_found"
            assert 1 <= len(result["names_and_aliases"]["territory"]) <= 5
            assert set(result["names_and_aliases"]) == {"territory"}
        elif query.get("kind") == "territory" and "key" not in query:
            assert result["catalogue"]
            assert all("region" in item for item in result["catalogue"])
        elif query.get("kind") == "person":
            assert result["entities"][0]["key"] == "郭允厚"
        elif "date" in query:
            assert "catalogue" in result
        else:
            assert result["status"] == "not_found"
            assert "names_and_aliases" not in result

    candidates = {row["key"]: row["data"]["aliases"] for row in audit(game_db)["entities"]
                  if row["kind"] == "territory" and row["key"] in {
                      "保定府新城县", "济南府新城县", "建昌府新城县", "杭州府新城县",
                  }}
    candidates["保定府新城县"].append("候选" * 3500)
    received = []
    continuations = {}
    queries = {
        "typed": {"kind": "territory", "key": "新城县"},
        "untyped": {"key": "新城县"},
        "batch": {"key": ["保定府新城县", "新城县"]},
        "partial": {"kind": "territory", "key": "候选"},
        "deferred-office": {"kind": "office", "key": ["礼部尚书", "兵部尚书", "兵部尚书", "刑部尚书"]},
        "deferred-untyped": {"key": ["礼部尚书", "兵部尚书", "刑部尚书"]},
        "deferred-candidate": {"kind": "office", "key": ["礼部尚书", "兵部", "兵部"]},
    }
    steps["scene"] = replaying([
        ModelResponse(parts=[ToolCallPart("read_records", args, tool_call_id=name) for name, args in queries.items()]),
        RECORDED_REPLIES["scene"],
    ], received, continuations=continuations)
    with TestClient(create_app(game_db.parent)) as client:
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        client.app.state.web.game.court.record(("territory", "保定府新城县"), [("changed", {})], {"aliases": candidates["保定府新城县"]})
        client.post("/actions", json={"action": "open"}).raise_for_status()
        client.post("/actions", json={"action": "say", "words": "查阅属地。"}).raise_for_status()
        assert client.get("/state").json()["game"]["failure"] is None
    results = {p.tool_call_id: p for m in received for p in m.parts if isinstance(p, ToolReturnPart)}
    assert queries.keys() <= results.keys()
    assert all(len(p.model_response_str().encode("utf-8")) <= 20_000 for p in results.values())
    firsts = {name: results[name].model_response_object()["names_and_aliases"]["territory"] for name in ("typed", "untyped", "batch", "partial")}
    assert all(first.keys() == ({"保定府新城县"} if name == "partial" else candidates.keys()) for name, first in firsts.items())
    assert all(isinstance(aliases, list) and (
        aliases[:-1] == candidates[key][:-1] and aliases[-1]["read"]["text"]["container"] is False
        if key == "保定府新城县" else aliases == candidates[key]
    ) for first in firsts.values() for key, aliases in first.items())
    queries = {p.tool_call_id: p.args_as_dict() for m in {id(message): message for message in received}.values() for p in m.parts if isinstance(p, ToolCallPart)}
    observed = record_results(queries, {call_id: part.model_response_object() for call_id, part in results.items()}, continuations)
    assert all(observed[name] == {
        "status": "not_found", "names_and_aliases": {"territory": candidates if name != "partial" else {"保定府新城县": candidates["保定府新城县"]}},
    } for name in firsts)
    assert all({entity["key"] for record in observed[name].get("offices", [observed[name]]) for entity in record["entities"]} == {"礼部尚书", "兵部尚书", "刑部尚书"}
               for name in ("deferred-office", "deferred-untyped"))
    assert all(entity["data"] == catalogue["office", entity["key"]] for name in ("deferred-office", "deferred-untyped")
               for record in observed[name].get("offices", [observed[name]]) for entity in record["entities"])
    assert [entity["key"] for record in observed["deferred-office"]["offices"] for entity in record["entities"]] == queries["deferred-office"]["key"]
    assert len(observed["deferred-candidate"]["offices"]) == len(queries["deferred-candidate"]["key"])
    assert all(record["names_and_aliases"]["office"]["兵部尚书"] == catalogue["office", "兵部尚书"]["aliases"]
               for record in observed["deferred-candidate"]["offices"][1:])
    assert all(entity["data"]["description"] == catalogue["office", entity["key"]]["description"]
               for call_id, query in queries.items() if continuations.get(call_id, call_id) in {"deferred-office", "deferred-untyped"} and not query.get("scope", {}).get("read")
               for result in [results[call_id].model_response_object()] for record in result.get("offices", [result]) for entity in record["entities"])
    assert all(record["names_and_aliases"]["office"]["兵部尚书"][0] == catalogue["office", "兵部尚书"]["aliases"][0]
               for call_id, query in queries.items() if continuations.get(call_id, call_id) == "deferred-candidate" and not query.get("scope", {}).get("read")
               for record in results[call_id].model_response_object()["offices"] if "names_and_aliases" in record)
