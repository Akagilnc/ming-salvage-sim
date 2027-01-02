"""Medium: one recorded mixed night through HTTP actions and identity read doors."""

import asyncio
import json
from collections import Counter
from pathlib import Path
from uuid import UUID

import pytest
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelMessagesTypeAdapter, ModelResponse, ToolCallPart, ToolReturnPart
from starlette.testclient import TestClient

from ming.middle.view import Officials, character_input
from ming.web import create_app
from tests.test_court import fact, record_results, reopening, replaying
from tests.test_desk import player
from tests.conftest import CALLS
from tests.desk_models import WORLD_PROPOSAL, decree, matter, matters, works, echoed, request
from tests.recorded import CASH, RECORDED, RECORDED_REPLIES

__all__ = ["player"]


def recorded(file: str, decree: int = 0) -> dict:
    """One decree's part of a recorded month, as that item's own declaration."""
    parts = json.loads((RECORDED / file).read_text())
    return {name: [{k: v for k, v in row.items() if k != "decree"} for row in rows if row.get("decree", 0) == decree] for name, rows in parts.items()}


def record_queries(catalogue):
    date = {"year": 1627, "month": 10}
    return {
        "empty": {},
        "class": {"kind": "person"},
        "sichuan": {"kind": "person", "scope": {"region": "四川"}},
        "provinces": {"kind": "person", "scope": {"level": "各省"}},
        "abroad": {"kind": "person", "scope": {"level": "外藩外国"}},
        "named": {"kind": "person", "key": ["秦良玉", "德川家光"]},
        "date": {"date": date},
        "class-date": {"kind": "person", "date": date},
        "dated": {"kind": "person", "key": "王承恩", "date": date},
        "prior": {"kind": "person", "key": "王承恩", "date": {"year": 1627, "month": 9}},
        "prior-class": {"kind": "person", "date": {"year": 1627, "month": 9}},
        "date-original": {"date": {"id": "world", **date}},
        "date-reordered": {"date": {"month": 10, "year": 1627, "id": "world"}},
        "pair": {"kind": "person", "key": ["温体仁", "杨嗣昌"]},
        "many": {"key": [e["key"] for e in catalogue if e["kind"] == "account"]
                         + [e["key"] for e in catalogue if e["kind"] == "army"][:12] + ["杨嗣昌"]},
        "unknown-key": {"key": "不存在的人"},
        "unknown-kind": {"kind": "不存在的类"},
        "hidden-group": {"kind": "account", "scope": {"department": "户部"}},
        "hidden-field": {"kind": "person", "key": "王体乾", "scope": {"read": {
            "row": 0, "text": {"column": "data", "path": "$.seed_guilt"},
        }}},
        "foreign-dossier": {"kind": "person", "key": "王体乾", "scope": {"read": {
            "row": 0, "text": {"column": "data", "path": "$", "container": True, "dossier": True},
        }}},
    }


def assert_model_read_tools(received, tools, model_invocations, court, continuations):
    expected = {
        "scene": Officials(people=["王承恩"]),
        "NightDeclaration": "world", "deliberation": "open", "work": "world", "matters": "open", "world": "open", "rumour": "public",
        "secret_report": Officials(people=["王承恩"]), "whisper": Officials(people=["王承恩"]),
    }
    for name, messages in received.items():
        assert model_invocations[name]
        # A petitioner reads as himself alone, and nothing of any secret.
        if name == "petition":
            assert sorted(model_invocations[name], key=lambda i: i.people) == [
                Officials(people=[person], exclude_secrets=True, drafting={"id": "world", "year": 1627, "month": 11})
                for person in ("王体乾", "黄立极") for _ in range(len(model_invocations[name]) // 2)]
        else:
            assert all(identity == expected[name] for identity in model_invocations[name])
        identity = model_invocations[name][0]
        assert tools[name]
        assert all("read_records" in available and "read_person" not in available for available in tools[name])
        returns = [p.model_response_object() for m in messages for p in m.parts
                   if isinstance(p, ToolReturnPart) and p.tool_call_id == "office"]
        assert returns and all(r["appointments"][0]["holders"] == ["郭允厚"] for r in returns)
        returned = [p for message in messages for p in message.parts if isinstance(p, ToolReturnPart)]
        assert all(len(part.model_response_str().encode("utf-8")) <= 20_000 for part in returned)
        raw = {part.tool_call_id: part.model_response_object() for part in returned}
        pages = {label: [data, *(page for call_id, page in raw.items() if continuations.get(call_id) == label)]
                 for label, data in raw.items() if label not in continuations}
        responses = {label: {**group[0], **{
            field: [item for page in group for item in page.get(field, [])]
            for field, value in group[0].items() if isinstance(value, list)
        }} for label, group in pages.items()}
        if name != "petition":
            assert ("dossier" in responses["person"]["entities"][0]["data"]) == (
                isinstance(identity, Officials) and "王体乾" in identity.people
            )
            assert ("taels" in next(iter(responses["treasury"].get("entities", [])), {"data": {}})["data"]) == (
                identity in ("world", "open") or "王承恩" in getattr(identity, "people", ())
            )
        if isinstance(identity, Officials) and name != "petition":
            factions = {e["key"]: e["data"] for e in responses["factions"]["entities"]}
            assert "satisfaction" not in factions["阉党"]
            assert factions["东林"] == {"name": "东林"}
        if name in READERS:
            assert {row["kind"] for row in responses["empty"]["catalogue"]} >= {"office", "territory", "person"}
            assert all(responses[label]["status"] == "not_found" and "names_and_aliases" not in responses[label]
                       for label in ("unknown-key", "unknown-kind"))
            assert responses["hidden-group"] == {"status": "invalid_scope"}
            assert responses["hidden-field"] == responses["foreign-dossier"] == {"status": "invalid_cursor"}
            assert {e["key"] for e in responses["pair"]["entities"]} == {"温体仁", "杨嗣昌"}
            assert {e["kind"] for e in responses["class"]["catalogue"]} == {"person"}
            capital, provinces, abroad = ({r["key"] for r in responses[k]["catalogue"]} for k in ("class", "provinces", "abroad"))
            assert "秦士文" in capital and "秦良玉" in provinces and "德川家光" in abroad
            assert {"秦良玉", "尹同皋"} <= {r["key"] for r in responses["sichuan"]["catalogue"]} <= provinces
            assert not (capital & provinces or capital & abroad or provinces & abroad)
            assert capital | provinces | abroad == {p.key for p in court.entities(identity, kind="person")}
            assert {e["key"] for e in responses["named"]["entities"]} == {"秦良玉", "德川家光"}
            accounts = {e["key"]: e["data"] for e in responses["many"]["entities"] if e["kind"] == "account"}
            assert {row["key"]: row["description"] for row in responses["account"].get("catalogue", [])} == {
                key: data.get("description", data.get("distinction")) for key, data in accounts.items()
            }
            assert responses["date"] == responses["date-original"] == responses["date-reordered"]
            if name == "scene":
                # 王承恩 reads the balances the emperor's page shows, and of the other treasuries the name.
                assert accounts == {key: {"name": key} | ({"taels": CASH[key]} if key in ("国库", "内库") else {})
                                    for key in ("国库", "内库", "节慎库", "常盈库")}
            elif name == "rumour":
                assert responses["account"] == {"status": "not_found"}
                assert accounts == {}
                assert not [f for f in responses["many"]["facts"] if f["kind"] == "reported"]
            else:
                assert {key: data["taels"] for key, data in accounts.items()} == {
                    e.key: e.data["taels"] for e in court.entities("audit", kind="account")
                }
                assert {tuple(f["detail"]["date"][k] for k in ("year", "month"))
                        for f in responses["dated"]["facts"]} == {(1627, 10)}
                assert "王承恩" in {e["key"] for e in responses["class-date"]["catalogue"]}
                assert responses["prior"]["facts"] == []
                assert responses["prior-class"]["catalogue"] == []
                assert next(e["data"] for e in responses["many"]["entities"] if e["key"] == "杨嗣昌").items() >= {
                    "loyalty": "颇知向背", "ability": "足任大事", "integrity": "操守平常",
                    "courage": "敢任其事", "identity": "党色极深", "intrigue": "善藏行迹",
                }.items()
                assert next(e.data["loyalty"] for e in court.entities("world", kind="person", key="杨嗣昌")) == 75
                assert {(e["key"], field): e["data"][field] for e in responses["many"]["entities"] if e["kind"] == "army"
                        for field in ("firearm_equipment", "cannon_equipment")} == {
                    (e.key, field): e.data[field] for e in court.entities("audit", kind="army")[:12]
                    for field in ("firearm_equipment", "cannon_equipment")
                }
        if name in {"petition", "deliberation", "secret_report"}:
            for identity, message in zip(model_invocations[name], (
                m for m in messages if m.kind == "request" and m.parts[0].part_kind == "user-prompt"
            ), strict=True):
                data = json.loads(message.parts[0].content)
                if name == "deliberation":
                    assert "speakers" not in data and data["context"]["bench"]
                    continue
                # Check speakers against the task identities, not inferred prompt visibility.
                assert data["speakers"] == [e.model_dump(mode="json") for person in identity.people
                                            for e in court.entities(identity, kind="person", key=person)]
                assert all({"seed_guilt", "dossier"}.issubset(e["data"]) for e in data["speakers"])
                assert "factions" not in data["context"]


READERS = ("scene", "matters", "rumour")


@pytest.mark.parametrize("game_db", ["secret_night"], indirect=True)
def test_every_model_call_reads_identity_scoped_records(game_db, steps):
    received = {name: [] for name in CALLS}
    tools = {name: [] for name in received}
    model_invocations = {name: [] for name in received}
    report = "官报：户部实存银若干。"
    outputs = {
        **RECORDED_REPLIES, "scene": "done",
        # Spec boundary: two public tasks share readers, and a second secret task
        # shares the recorded night's handler.
        "NightDeclaration": json.dumps({"decrees": [
            *[{"text": origin, "origin": origin, "secret": False, "turn": 1, "people": people}
              for origin, people in (("emperor", ["洪承畴", "王承恩"]), ("minister", ["洪承畴"]))],
            {"text": "", "origin": "emperor", "secret": True, "turn": 1, "people": ["王承恩"], "handler": "王承恩"},
        ]}),
        "matters": json.dumps({"matters": [
            matter(title, [signer], ("person", "洪承畴")) for title, signer in (("陕西饥荒", "黄立极"), ("陕西军粮", "王体乾"))]}),
    }
    scripts = {"work": works(WORLD_PROPOSAL, ({"secret": False, "kind": "夜旨"}, {"facts": [], "reports": [{
        "entity_type": "incumbency", "entity": "户部尚书", "text": report, "audience": "official",
    }]}))}
    continuations = {}
    running = Counter()
    overlap = set()
    for name in received:
        async def respond(messages, name=name):
            running[name] += 1
            if running[name] > 1:
                overlap.add(name)
            await asyncio.sleep(0)  # Yield at the model boundary, never wait on a wall clock.
            running[name] -= 1
            returned = {p.tool_call_id: p.model_response_object() for m in messages for p in m.parts
                        if isinstance(p, ToolReturnPart)}
            if name in READERS and not returned:
                return ModelResponse(parts=[
                    ToolCallPart("read_records", {"kind": kind}, tool_call_id=kind) for kind in ("account", "army")])
            if "office" in returned:
                if name == "world":
                    return echoed(request(messages))
                if name in scripts:
                    return scripts[name].reply(messages, None)
                if name == "deliberation" and json.loads(messages[0].parts[0].content)["context"]["decree"]["data"]["origin"] == "minister":
                    return (RECORDED / "deliberation_rejected.txt").read_text()
                return outputs[name]
            return ModelResponse(parts=[
                *(ToolCallPart("read_records", args, tool_call_id=label)
                  for label, args in (record_queries(
                      returned["account"].get("catalogue", []) + returned["army"].get("catalogue", [])
                  ) if name in READERS else {}).items()),
                ToolCallPart("read_records", {"kind": "incumbency", "key": "户部尚书"}, tool_call_id="office"),
                *([] if name == "petition" else [
                    ToolCallPart("read_records", {"kind": "person", "key": "王体乾"}, tool_call_id="person"),
                    ToolCallPart("read_records", {"kind": "account", "key": "国库"}, tool_call_id="treasury"),
                    ToolCallPart("read_records", {"kind": "faction", "key": ["阉党", "东林"]}, tool_call_id="factions"),
                ]),
            ])

        steps[name] = replaying(respond, received[name], tools[name], model_invocations[name], continuations)
    with TestClient(create_app(game_db.parent)) as client:
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        for action in ({"action": "open"}, {"action": "say", "words": "目前陕西巡抚可有？最高长官是谁？"}, {"action": "dismiss"}, {"action": "month"}):
            client.post("/actions", json=action).raise_for_status()
        client.portal.call(client.app.state.web.game.drain)
        state = client.get("/state").json()["game"]
        assert state["failure"] is None
        court = client.app.state.web.game.court.read
        refused = next(str(d.id) for d in court.entities("audit", kind="decree") if d.data["origin"] == "minister")
        assert [(f.detail["decree_id"], f.detail["signers"]) for f in court.facts("audit", kind="matter") if f.detail["decree_id"]] == [(refused, ["黄立极"])]
        assert overlap == {"deliberation", "work", "petition"}
        assert all(t == ["read_records"] for name in ("world", "matters") for t in tools[name])
        office = next(e for e in court.entities("audit", kind="incumbency") if e.data["office"] == "户部尚书")
        assert court.facts(Officials(people=["郭允厚"]), entity_id=office.id, kind="reported")
        for identity in ("public", "emperor"):
            assert not court.facts(identity, entity_id=office.id, kind="reported")
        assert_model_read_tools(received, tools, model_invocations, court, continuations)


@pytest.mark.parametrize("game_db", ["secret_night"], indirect=True)
def test_affair_news_follows_the_speaker_and_current_hall(game_db, steps):
    affair, other, hidden = "陕赈", "陕道", "陕察"
    witness, outsider = "王体乾", "王承恩"
    text = {"arrival": "抵陕", "change": "所涉人物的变动", "personal": "查明起解" * 2000, "report": "已封贮"}
    facts = [{"entity_type": "affair", "entity": key, "create": True, "changes": [], "text": text["arrival"],
              **({"discovered": True} if key == other else {})}
             for key in (affair, other, hidden)]
    facts.append({"entity_type": "person", "entity": witness, "create": False, "affair": hidden,
                  "changes": [{"field": "loyalty", "value": 70}], "text": text["change"]})
    facts.extend({"entity_type": "person", "entity": person, "create": False, "changes": [],
                  "affair": key, "audience": "personal", "text": text["personal"]}
                 for person, key in ((witness, affair), (outsider, other), ("徐光启", hidden)))
    # The handler (王承恩) and the subject cannot pool partial access to a discovery.
    facts.append({"entity_type": "person", "entity": witness, "create": False, "changes": [],
                  "affair": hidden, "audience": "personal", "discovered": True, "text": "密查"})
    steps["work"] = works(({"secret": True, "kind": "夜旨"}, {"facts": facts, "reports": [
        {"entity_type": "affair", "entity": other, "audience": "official", "text": text["report"]},
    ]})).model()
    queries = {
        "list": {"kind": "affair"}, "near": {"kind": "affair", "key": "陕"},
        "secret": {"kind": "affair", "key": hidden}, "absent": {"kind": "affair", "key": "无此事"},
        "one": {"kind": "affair", "key": affair}, "news": {"kind": "affair", "key": other},
        "people": {"kind": "person", "key": [witness, outsider]},
    }
    messages, continuations = {}, {}
    with TestClient(create_app(game_db.parent)) as client:
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        client.post("/actions", json={"action": "month"}).raise_for_status()
        client.portal.call(client.app.state.web.game.drain)
        # Both readers need the affairs landed by the first month.
        steps["work"] = works(WORLD_PROPOSAL).model()
        steps["matters"] = matters(matter("陕西赈务", [witness]))
        for step in ("petition", "scene"):
            script = [ModelResponse(parts=[ToolCallPart("read_records", args, tool_call_id=label) for label, args in queries.items()])]
            if step == "scene":
                script.extend([
                    ModelResponse(parts=[ToolCallPart("set_hall", {"add": [witness], "remove": []}, tool_call_id="admit")]),
                    ModelResponse(parts=[
                        ToolCallPart("read_records", {"kind": "affair", "key": [affair, other]}, tool_call_id="both"),
                        ToolCallPart("read_records", queries["secret"], tool_call_id="joint"),
                        ToolCallPart("read_records", queries["people"], tool_call_id="present"),
                    ]),
                ])
            messages[step] = []
            steps[step] = replaying([*script, RECORDED_REPLIES[step]], messages[step], continuations=continuations)
        client.post("/actions", json={"action": "open"}).raise_for_status()
        client.post("/actions", json={"action": "say", "words": "疏说迄未起解，正月邸报写已有实赈，哪个是真"}).raise_for_status()
        client.portal.call(client.app.state.web.game.drain)
        assert client.get("/state").json()["game"]["failure"] is None
        assert client.app.state.web.game.court.read.query("emperor", **queries["news"])["facts"] == []
        client.post("/actions", json={"action": "dismiss"}).raise_for_status()
        client.post("/actions", json={"action": "month"}).raise_for_status()
        client.portal.call(client.app.state.web.game.drain)
        assert client.get("/state").json()["game"]["failure"] is None
    for step, history in messages.items():
        assert "taels_wan" not in str(history)  # What a man owns is in nobody's papers, his own and the hall's included.
        returned = {p.tool_call_id: p for m in history for p in m.parts if isinstance(p, ToolReturnPart)}
        assert all(len(p.model_response_str().encode()) <= 20_000 for p in returned.values())
        result = record_results(
            {p.tool_call_id: p.args_as_dict() for m in history for p in m.parts if isinstance(p, ToolCallPart)},
            {key: p.model_response_object() for key, p in returned.items()},
            continuations,
        )
        assert {e["key"] for e in result["list"]["catalogue"]} == set(result["near"]["names_and_aliases"]["affair"]) == (
            {affair, other} if step == "petition" else {other}
        )
        assert result["secret"] == result["absent"] == {"status": "not_found"}
        assert {e["key"] for e in result["people"]["entities"]} == {witness, outsider}
        people = {e["key"]: e["id"] for e in result["people"]["entities"]}
        assert Counter((f["entity_id"], f["detail"].get("person"), f["detail"].get("affair"), f["detail"]["text"])
                       for f in result["people"]["facts"] if f["kind"] == "changed") == Counter([
            # What the errand wrote of a man is its handler's to know, and no paper's.
            *([(people[witness], None, None, text["change"])] if step == "scene" else []),
            (people[witness], witness, affair, text["personal"]) if step == "petition" else
            (people[outsider], outsider, other, text["personal"]),
        ])
        assert not result["news"]["entities"]
        expected = {"news": [("reported", other, None, text["report"])]}
        if step == "petition":
            assert {"kind": "affair"} in json.loads(history[0].parts[0].content)["catalogue"]["catalogue"]
            assert not result["one"]["entities"]
            expected["one"] = [("changed", affair, witness, text["personal"])]
        else:
            assert result["one"] == result["absent"] == result["joint"]
            expected["news"].extend([("changed", other, outsider, text["personal"]), ("changed", None, None, text["arrival"])])
            expected["both"] = [*expected["news"], ("changed", affair, witness, text["personal"])]
        for label, rows in expected.items():
            assert Counter((f["kind"], f["detail"].get("affair"), f["detail"].get("person"), f["detail"]["text"])
                           for f in result[label]["facts"]) == Counter(rows)


def test_a_secret_case_and_what_it_wrote_of_a_man_stay_with_its_handler(player, steps):
    def grant(name):
        return fact("affair", name, "立案。", True, monthly_funding={"amount": 10_000, "account": "国库"})

    steps["work"] = works(
        ({"secret": True, "kind": "夜旨"}, {"facts": [
            fact("army", "密练新营", "募成。", True, manpower=5_000, salary_rate=1, owner_power="大明", pay_account="国库"),
            fact("building", "密造炮厂", "开炉。", True, status="active", output_metric="国库", output_amount=3, condition=100),
            grant("暗查魏宅"), fact("person", "魏忠贤", "书札九封，皆通外镇。", style="暗结外镇"),
            fact("person", "崔呈秀", "夜半就逮。", status="下狱")]}),
        ({"secret": False, "kind": "夜旨"}, {"facts": [grant("陕西赈务"), fact("person", "魏忠贤", "面谕勤慎。")]}),
    ).model()
    player.night(decree("暗查魏忠贤产业。", ["魏忠贤"], handler="李若琏"), decree("发内帑赈陕西。", ["孙传庭"]))
    player.settle()
    read = player.client.app.state.web.game.court.read
    # Before it is promulgated an open decree is known to whom it names; a secret one is not.
    assert {name: {d.data["text"] for d in read.entities(Officials(people=[name]), kind="decree")} for name in ("孙传庭", "魏忠贤", "毕自严")} == {
        "孙传庭": {"发内帑赈陕西。"}, "魏忠贤": set(), "毕自严": set()}
    assert player.press()["failure"] is None
    minister, = next(e.data["holders"] for e in read.entities("audit", kind="incumbency") if e.data["office"] == "户部尚书")
    listed = [item for item in read.entities("audit", kind="account", key="国库")[0].data["payment_order"] if item != {"entity_type": "affair", "entity": "暗查魏宅"}]
    assert {"entity_type": "affair", "entity": "陕西赈务"} in listed
    for reader in ("魏忠贤", minister, "毕自严", "王承恩", "public", "李若琏", "emperor"):
        identity = reader if reader in ("public", "emperor") else Officials(people=[reader])
        seen = [read.query(identity, kind, key) for kind, key in (("person", "魏忠贤"), ("account", "国库"))]
        told = json.dumps([*seen, *(f.model_dump(mode="json") for f in read.facts(identity))], ensure_ascii=False)
        # Whoever heard the order given knows of it; the man it is about does not.
        ordered = {d.data["text"] for d in read.entities(identity, kind="decree")}
        assert ("暗查魏忠贤产业。" in ordered) == ("暗查魏忠贤产业。" in told) == (reader in ("李若琏", "王承恩", "emperor")), reader
        assert ("书札九封" in told) == (reader in ("李若琏", "emperor")), reader
        assert not {word for word in ("暗查魏宅", "暗结外镇") if word in told} or reader in ("李若琏", "emperor"), reader
        # What was done openly, and a man put in gaol, anyone may know; whoever keeps the purse still reads what it pays.
        assert "面谕勤慎" in told, reader
        assert read.entities(identity, kind="person", key="崔呈秀")[0].data["status"] == "下狱", reader
        order = read.entities(identity, kind="account", key="国库")[0].data.get("payment_order") if isinstance(identity, Officials) else None
        assert order == listed if reader == minister else order in (None, listed), reader

    # Whoever pays the armies must list them all, the secret corps too.
    armies = [*read.entities("audit", kind="account", key="国库")[0].data["army_order"], "密练新营"]
    steps["work"] = works(({"kind": "夜旨"}, {"facts": [
        fact("account", "国库", "定军饷先后。", army_order=armies)]})).model()
    player.answer()
    player.night(decree("定军饷先后。"))
    for _ in range(2):
        assert player.press()["failure"] is None
        player.answer()
    assert read.entities("audit", kind="account", key="国库")[0].data["army_order"] == armies
    assert read.entities(Officials(people=[minister]), kind="account", key="国库")[0].data["army_order"] == armies[:-1]
    # His balance adds up to what he can see: the hidden pay and the hidden takings are both left out.
    flows = [f.detail for f in read.facts("audit", entity_id=read.entities("audit", kind="account", key="国库")[0].id, kind=("monthly_payment", "monthly_income"), date=None)]
    hidden = sum(10_000 * (f.get("amount", 0) - f.get("paid", 0)) for f in flows if f.get("recipient", f.get("source")) in ("密练新营", "密造炮厂", "暗查魏宅"))
    true, shown = (read.entities(who, kind="account", key="国库")[0].data["taels"] for who in ("audit", Officials(people=[minister])))
    assert hidden and true - shown == pytest.approx(hidden)
    paid = {f.detail.get("recipient", f.detail.get("source")) for f in read.facts("open", kind=("monthly_payment", "monthly_income"))}
    assert armies[0] in paid and not {"密练新营", "密造炮厂", "暗查魏宅"} & paid


def configure_secret_order_retries(steps, case, handler, failure):
    declaration = json.loads(case["replies"][0])
    declaration["decrees"][0]["people"] = ["毕自严", "王承恩"] if handler == "南户部" else ["王承恩"]
    declaration["decrees"][0].pop("handler")
    declaration["decrees"][0].update({} if handler == "南户部" else {"handler": "户部那位老先生"})
    invalid = json.dumps(declaration, ensure_ascii=False)
    declaration["decrees"][0]["handler"] = handler
    steps["scene"] = replaying([m for m in ModelMessagesTypeAdapter.validate_python(case["scene_responses"]) if isinstance(m, ModelResponse)])
    steps["NightDeclaration"] = replaying([invalid, json.dumps(declaration, ensure_ascii=False)])


@pytest.mark.parametrize("game_db", ["first_night"], indirect=True)
@pytest.mark.parametrize("handler,failure", [("南户部", None), ("徐光启", "report")], ids=["alias", "report-retry"])
def test_secret_orders_keep_their_readers_and_monthly_products(
    game_db: Path, steps, audit, failure, handler
) -> None:
    case = json.loads((RECORDED / "night_secret.json").read_text())
    configure_secret_order_retries(steps, case, handler, failure)
    handler = "毕自严" if handler == "南户部" else handler
    material = []
    declaration = recorded("month_secret_appointment.json" if failure is None else "month_journey_dates.json")
    work = works(({"secret": True}, declaration))
    steps["work"] = work.model()
    if failure == "report":
        steps["secret_report"] = replaying([ModelHTTPError(429, "recorded")])
    else:
        steps["secret_report"] = replaying(
            ([ModelResponse(parts=[ToolCallPart("read_records", {"kind": "person", "key": ["毕自严", "徐光启"]})])]
             if failure is None else []) + [RECORDED_REPLIES["secret_report"]] * 2, material
        )
    with reopening(game_db.parent) as reopen:
        client = reopen()
        client.post(
            "/actions", json={"action": "load", "save": game_db.name}
        ).raise_for_status()
        for words in case["words"]:
            client.post("/actions", json={"action": "say", "words": words}).raise_for_status()
        client.portal.call(client.app.state.web.game.drain)
        assert client.get("/state").json()["game"]["failure"] is None
        court = client.app.state.web.game.court.read
        secret, public = court.entities("audit", kind="decree")
        assert (secret.data["secret"], public.data["secret"]) == (True, False)
        rumours = []
        steps["rumour"] = replaying([
            ModelResponse(parts=[ToolCallPart("read_records", {"kind": "decree", "key": secret.key}, tool_call_id="secret")]),
            RECORDED_REPLIES["rumour"],
        ] * 4, rumours)
        assert (secret.data["turn"], public.data["turn"]) == (3, 6)
        assert secret.data["handler"] == handler
        assert public.data.get("handler") is None
        assert not court.facts("audit", kind="unhandled")
        assert "exposure" not in secret.data
        for person, expected in (
            (handler, {secret.id}),
            ("王承恩", {secret.id, public.id}),
            ("杨嗣昌", {secret.id}),
            ("王绍徽", {public.id}),
            ("魏忠贤", set()),
        ):
            assert {
                d.id for d in court.entities(Officials(people=[person]), kind="decree")
            } == expected
            assert [
                e.detail["date"]
                for e in court.facts(Officials(people=[person]), entity_id=list(expected), kind="decreed")
            ] == [court.calendar().data] * len(expected)
        assert not court.entities("public", kind="decree")
        assert {
            d.id
            for d in court.entities(
                Officials(people=["王承恩"], exclude_secrets=True), kind="decree"
            )
        } == {public.id}
        assert not court.facts("audit", kind="deliberation")
        client.post("/actions", json={"action": "month"}).raise_for_status()
        client.portal.call(client.app.state.web.game.drain)
        assert {f.entity_id for f in court.facts("audit", kind="deliberation")} == {public.id}
        if failure == "report":
            assert (
                client.get("/state").json()["game"]["failure"]["payload"]["type"]
                == "ModelHTTPError"
            )
            before = audit(game_db)
            views = [client.get("/records").json()]
            client = reopen()
            client.post(
                "/actions", json={"action": "load", "save": game_db.name}
            ).raise_for_status()
            client.portal.call(client.app.state.web.game.drain)
            views.append(client.get("/records").json())
            assert all(value == values[0] for values in (
                [[(e["id"], e["data"].get("location"), e["data"].get("transit_to"))
                  for e in view["entities"] if e["kind"] == "person"] for view in views],
                [[(f["entity_id"], f["kind"], f["detail"].get("date"))
                  for f in view["facts"] if f["kind"] in {"changed", "arrived", "departed"}] for view in views],
            ) for value in values[1:])
            assert all(
                {e.id for e in client.app.state.web.game.court.read.entities("emperor", **selection)} == expected
                for selection, expected in (
                    ({"ids": [secret.id]}, {secret.id}),
                    ({"ids": [UUID(int=0)]}, set()),
                    ({"ids": []}, set()),
                    ({"ids": [secret.id], "kind": "decree"}, {secret.id}),
                    ({"ids": [secret.id], "kind": "calendar"}, set()),
                    ({"ids": [secret.id], "key": public.key}, set()),
                    ({"ids": [secret.id], "key": [secret.key, public.key]}, {secret.id}),
                )
            )
            assert audit(game_db) == before
            steps["secret_report"] = replaying(
                [RECORDED_REPLIES["secret_report"]] * 2, material
            )
            client.post("/actions", json={"action": "retry"}).raise_for_status()
            client.portal.call(client.app.state.web.game.drain)
        assert all(
            [p["key"] for p in json.loads(part.content)["speakers"]] == [handler]
            for message in material for part in message.parts if part.part_kind == "user-prompt"
        )
        court = client.app.state.web.game.court.read
        if failure is None:
            returned = next(p.model_response_object() for m in material for p in m.parts if isinstance(p, ToolReturnPart))
            assert {e["key"]: e["data"]["location"] for e in returned["entities"]} == {
                "毕自严": "济南府淄川县", "徐光启": "松江府上海县",
            }
            assert any(f["kind"] == "departed" for f in returned["facts"])
            assert returned == character_input(client.portal.call(court.read_records, Officials(people=[handler]), "person", ["毕自严", "徐光启"]))
        # Repeated months keep recorded knowledge without an exposure accumulator.
        for month in range(2):
            court = client.app.state.web.game.court.read
            assert client.get("/state").json()["game"]["failure"] is None
            if failure is None:
                assert [(
                    court.office_record(identity, "陕西巡抚")["status"],
                    any(a["office"] == "巡抚" and a["territory"] == "陕西"
                        for a in court.entities(identity, kind="person", key="洪承畴")[0].data["appointments"]),
                ) for identity in ("world", "emperor", "public", Officials(people=[handler]), Officials(people=["王体乾"]))] == [
                    ("occupied", True), ("occupied", True), ("not_found", False), ("occupied", True), ("not_found", False),
                ]
                private = {f.entity_id for f in court.facts("audit", kind="changed") if f.detail.get("discovered")}
                assert private
                for person in ("emperor", handler, "王承恩", "杨嗣昌", "韩爌"):
                    assert private & {f.entity_id for f in court.facts("emperor" if person == "emperor" else Officials(people=[person]), kind="changed")} == (private if person in ("emperor", handler) else set())
            assert {d.id for d in court.entities("public", kind="decree")} == {public.id}
            assert not court.facts("audit", entity_id=secret.id, kind="exposure", date=None)
            assert "exposure" not in court.entities("audit", ids=[secret.id])[0].data
            # Both valid declarations are final. Neither becomes a monthly task of its own again.
            assert not court.facts("audit", kind="unhandled")
            assert [f.entity_id for f in court.facts("audit", kind="worked")] == [secret.id, public.id]
            assert [i["secret"] for given in work.inputs for i in given["items"] if i["kind"] == "夜旨"] == [True, False]
            for person, count in (
                (handler, 1),
                ("王承恩", 0),
                ("杨嗣昌", 0),
                ("王绍徽", 0),
                ("魏忠贤", 0),
            ):
                assert (
                    len(court.facts(Officials(people=[person]), kind="secret_report"))
                    == count
                )
            assert [
                f.detail["date"] for f in court.facts("emperor", kind="secret_report")
            ] == [{"id": "world", "year": 1627, "month": 11}]
            assert not court.facts("public", kind="secret_report")
            if month < 1:
                client = reopen()
                client.post(
                    "/actions", json={"action": "load", "save": game_db.name}
                ).raise_for_status()
                client.post("/actions", json={"action": "month"}).raise_for_status()
                client.portal.call(client.app.state.web.game.drain)
        assert {p.model_response_object()["status"] for m in rumours for p in m.parts
                if isinstance(p, ToolReturnPart) and p.tool_call_id == "secret"} == {"not_found"}
        assert all(not {"entities", "facts", "names_and_aliases"}.intersection(p.model_response_object())
                   for m in rumours for p in m.parts if isinstance(p, ToolReturnPart) and p.tool_call_id == "secret")
        for prompt in [json.loads(part.content) for message in material for part in message.parts if part.part_kind == "user-prompt"]:
            assert prompt["context"]["decree"]["id"] == str(secret.id)
            assert all("emperor_words" not in f for f in prompt["context"]["facts"] + prompt["context"]["products"])
            assert "exposure" not in prompt["context"]["decree"]["data"]
            assert all(f["kind"] != "exposure" for f in prompt["context"]["products"])


@pytest.mark.parametrize("game_db", ["secret_night"], indirect=True)
@pytest.mark.parametrize("quiet", [False, True], ids=["done-in-decree-month", "done-next-month"])
def test_discoveries_stay_private_and_completion_stops_only_reports(
    tmp_path: Path, game_db: Path, steps, quiet
) -> None:
    declaration = recorded("month_secret_completed.txt")
    if quiet:
        declaration["facts"].append({"entity_type": "affair", "entity": "密谕续查", "create": False,
                                     "discovered": True, "text": "复核。", "changes": [{"field": "status", "value": "往事"}]})
    completed = works(({"secret": True}, declaration))
    steps["work"] = (works(({"secret": True}, {"facts": [{"entity_type": "affair", "entity": "密谕续查", "create": True,
                                                  "text": "核查账册。", "discovered": True, "changes": []}]})) if quiet else completed).model()
    with reopening(tmp_path) as reopen:
        client = reopen()
        client.post(
            "/actions", json={"action": "load", "save": game_db.name}
        ).raise_for_status()
        court = client.app.state.web.game.court.read
        secret = next(
            d for d in court.entities("audit", kind="decree") if d.data["secret"]
        )
        for month in range(3):
            client.post("/actions", json={"action": "month"}).raise_for_status()
            client.portal.call(client.app.state.web.game.drain)
            assert client.get("/state").json()["game"]["failure"] is None
            court = client.app.state.web.game.court.read
            done = month >= quiet
            assert len(
                court.facts("audit", entity_id=secret.id, kind="completed", date=None)
            ) == int(done)
            for identity in ("emperor", Officials(people=["王承恩"])):
                assert len(court.facts(identity, kind="secret_report")) == min(
                    month + 1, 1 + quiet
                )
            assert not court.facts("audit", entity_id=secret.id, kind="exposure", date=None)
            assert "exposure" not in court.entities("audit", ids=[secret.id])[0].data
            changed = [
                f
                for f in court.facts("audit", kind="changed")
                if f.detail.get("origin_ref") == str(secret.id)
            ]
            assert len(changed) == 2 * done + quiet * (1 + done)
            assert [
                e.detail["date"]
                for e in court.facts(Officials(people=["王承恩"]), entity_id=court.entities("audit", kind="person", key="王承恩")[0].id, kind="changed")
            ] == [f.detail["date"] for f in changed if not f.detail["discovered"]]
            assert (
                court.entities("audit", kind="person", key="韩爌")[0].data["intrigue"]
                == 75
            ) == done
            for identity, discoveries in (
                ("emperor", True),
                ("public", False),
                (Officials(people=["王承恩"]), True),
                (Officials(people=["杨嗣昌"]), False),
                (Officials(people=["韩爌"]), False),
                (Officials(people=["魏忠贤"]), False),
            ):
                assert {f.entity_id for f in court.facts(identity, kind="changed")} == {
                    f.entity_id
                    for f in changed
                    if discoveries and not (identity == "emperor" and
                        f.entity_id in {a.id for a in court.entities("audit", kind="affair")})
                }
                assert all(
                    "origin_ref" not in f.detail
                    for f in court.facts(identity, kind="changed")
                )
            steps["work"] = completed.model()
            client = reopen()
            client.post(
                "/actions", json={"action": "load", "save": game_db.name}
            ).raise_for_status()
        assert not [i for given in completed.inputs[1:] for i in given["items"] if i["secret"]]
