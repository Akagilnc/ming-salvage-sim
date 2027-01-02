"""Medium: audience behavior through the HTTP boundary and CLI ledger reads."""

import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import (
    ModelMessagesTypeAdapter,
    ModelResponse,
    ToolCallPart,
    ToolReturnPart,
)
from httpx import ASGITransport, AsyncClient
from starlette.testclient import TestClient

from ming.audience import speech
from ming.middle.calendar import CAPITAL
from ming.middle.court import Entity
from ming.middle.scene import HallResult
from ming.middle.view import Officials
from ming.month_steps.petitions import DELIBERATION_OPTIONS
from ming.web import create_app
from tests.desk_models import decree, request, told, works
from tests.recorded import INVALID_RECORDING, RECORDED, RECORDED_REPLIES
from tests.test_court import configured_directory, fact, record_results, replaying, retried
from tests.test_desk import player
from tests.test_web import state_updates

__all__ = ["player"]
ATTACH_META = frozenset({"ok", "kind", "key", "treasuries"})


def attached_records(value: dict) -> dict:
    """Person page on set_hall attach success (no hall wrapper)."""
    return {key: value[key] for key in value if key not in ATTACH_META and key not in HallResult.model_fields}


def tool_returns(received: list) -> dict:
    return {
        part.tool_call_id: (part.tool_name, part.model_response_object())
        for message in received
        for part in message.parts
        if isinstance(part, ToolReturnPart)
    }


def balances(court, hall: list[str]) -> dict:
    return {account.key: account.data.get("taels") for account in court.read.entities(Officials(people=hall), kind="account")}


def assert_set_hall_page(value: dict, court, names: list[str], hall: list[str]) -> None:
    assert value["ok"] is True
    assert "hall" not in value
    assert (value["kind"], value["key"], value["treasuries"]) == ("person", names, balances(court, hall))
    expected = court.read.query(Officials(people=hall), "person", names)
    assert attached_records(value) == expected
    if value.get("entities"):
        assert {"dossier", "seed_guilt"} <= value["entities"][0]["data"].keys()


def test_a_night_remembers_its_lookups_and_an_admission_shows_current_balances(player, game_db):
    def line(words: str, *replies, **said) -> list[list]:
        """Every request the model was sent for one line."""
        requests, script = [], iter(replies)
        player.steps["scene"] = replaying(lambda messages: requests.append(list(messages)) or next(script))
        assert player.act("say", words=words, **said) == 204
        player.settle()
        return requests

    def call(call_id: str, name: str, **args) -> ModelResponse:
        return ModelResponse(parts=[ToolCallPart(name, args, tool_call_id=call_id)])

    def told(request: list, call_id: str) -> dict:
        return tool_returns(request)[call_id][1]["treasuries"]

    def held() -> dict:
        accounts = player.client.app.state.web.game.court.read.entities("audit", kind="account")
        return {e.key: e.data["taels"] for e in accounts}

    def parts(request: list) -> list:
        return [(p.part_kind, p.args_as_dict() if isinstance(p, ToolCallPart) else p.content) for m in request for p in m.parts]

    ledger = held()
    names, books = dict.fromkeys(ledger), dict.fromkeys(ledger) | {"国库": ledger["国库"]}
    assert player.act("open") == 204
    first = line("宣温体仁。", call("asked", "read_records", kind="account", key=list(ledger)),
                 call("outsider", "set_hall", add=["温体仁"], remove=[]), "臣在。")[-1]
    assert told(first, "outsider") == names
    # A 户部 seat reads the 户部 treasury, and no other; whoever is admitted then, the whole hall's knowledge is given.
    second = line("宣杨嗣昌。", call("revenue", "set_hall", add=["杨嗣昌"], remove=[]),
                  call("again", "set_hall", add=["温体仁"], remove=[]), "臣在。")[-1]
    assert told(second, "revenue") == told(second, "again") == books
    before = line("杨嗣昌退下。", call("leave", "set_hall", add=[], remove=["杨嗣昌"]), "臣告退。",
                  context={"label": "旧疏", "excerpt": "臣谨奏。"}, public_decree=True)[-1]
    player.reopen()
    # A line lands whole or not at all.
    for kind in ("turn", "exchange"):
        with closing(sqlite3.connect(game_db)) as save:
            save.execute(f"CREATE TRIGGER cut BEFORE INSERT ON facts WHEN NEW.kind = '{kind}' BEGIN SELECT RAISE(ABORT, 'cut'); END")
            line("他方才怎么说？", "未落。")
            save.execute("DROP TRIGGER cut")
        assert player.state["failure"]["action"] == "say"
        assert player.act("discard") == 204
    after, = line("他方才怎么说？", "回万岁。")
    assert parts(after) == [*parts(before), ("text", "臣告退。"), ("user-prompt", speech("他方才怎么说？"))]
    assert list(tool_returns(after)) == ["asked", "outsider", "revenue", "again", "leave"]
    # It is the night's own memory: whoever reads the records is not handed it.
    read = player.client.app.state.web.game.court.read
    assert len(read.facts("audit", kind="exchange", date=None)) == 4
    for reader in ("world", "open", "emperor", Officials(people=["王承恩", "杨嗣昌"])):
        assert not read.facts(reader, kind="exchange", date=None)

    assert player.act("dismiss") == 204
    player.press()
    assert player.act("open") == 204
    asked, answered = line("宣杨嗣昌。", call("later", "set_hall", add=["杨嗣昌"], remove=[]), "臣在。")
    assert not tool_returns(asked)
    settled = held()
    assert settled["国库"] != ledger["国库"]
    assert told(answered, "later") == names | {"国库": settled["国库"]}


def scene_tool_script(case: dict) -> list:
    return [
        ModelResponse(parts=[ToolCallPart("read_records", {"kind": "office", "key": case["offices"]}, tool_call_id="offices")]),
        ModelResponse(parts=[ToolCallPart("read_records", {"kind": "person", "key": "王体乾"}, tool_call_id="before")]),
        ModelResponse(parts=[ToolCallPart("set_hall", {"add": ["王体乾"], "remove": []}, tool_call_id="admit")]),
        # Mixed reject while 王体乾 is already in the hall must not attach his dossier.
        ModelResponse(parts=[ToolCallPart("set_hall", {"add": ["王体乾", "张三"], "remove": []}, tool_call_id="mixed")]),
        ModelResponse(parts=[ToolCallPart("read_records", {"kind": "person", "key": "王体乾"}, tool_call_id="after")]),
        ModelResponse(parts=[ToolCallPart("set_hall", {"add": ["王体乾"], "remove": []}, tool_call_id="again")]),
        ModelResponse(parts=[ToolCallPart("set_hall", {"add": [], "remove": ["王体乾"]}, tool_call_id="remove")]),
        ModelResponse(parts=[ToolCallPart("set_hall", {"add": ["王体乾"], "remove": ["王体乾"]}, tool_call_id="inout")]),
        *ModelMessagesTypeAdapter.validate_python(case["scene_responses"]),
    ]


def assert_scene_tool_returns(received, events, court, continuations, multi: tuple) -> None:
    names, multi_id = multi
    returned = tool_returns(received)
    # Rejected and unchanged successful set_hall calls have no visible transition.
    assert [event["data"] for event in (events.get_nowait() for _ in range(events.qsize()))
            if event["event"] == "hall"] == [
        ["王承恩", "王体乾"],
        ["王承恩"],
        ["王承恩", "杨嗣昌", "王绍徽"],
        ["王承恩", "王绍徽", "郭允厚"],
        ["王承恩", "郭允厚"],
    ]
    assert [result["status"] for result in returned["offices"][1]["offices"]] == ["occupied", "occupied"]
    assert [result["appointments"][0]["holders"] for result in returned["offices"][1]["offices"]] == [["黄立极"], ["郭允厚"]]
    before, after = (returned[key][1]["entities"][0] for key in ("before", "after"))
    assert before["key"] == after["key"] == "王体乾"
    for field in ("name", "location", "appointments"):
        assert before["data"][field] == after["data"][field]
    assert not {"dossier", "seed_guilt"}.intersection(before["data"])
    assert {"dossier", "seed_guilt"} <= after["data"].keys()

    admit_hall = ["王承恩", "王体乾"]
    for call_id, admitted in (("admit", ["王体乾"]), ("again", ["王体乾"])):
        assert_set_hall_page(returned[call_id][1], court, admitted, admit_hall)
    assert returned["remove"][1]["ok"] is True
    assert attached_records(returned["remove"][1]) == {}
    assert returned["inout"][1]["ok"] is True
    assert "王体乾" not in returned["inout"][1]["hall"]
    assert attached_records(returned["inout"][1]) == {}

    mixed = returned["mixed"][1]
    assert mixed["ok"] is False
    assert {(f["name"], f["found"]) for f in mixed["failures"]} == {("张三", False)}
    assert "王体乾" in mixed["hall"]
    assert attached_records(mixed) == {}

    absent = next(value for name, value in returned.values()
                  if name == "set_hall" and not value["ok"] and value is not mixed)
    assert {(f["name"], f["found"]) for f in absent["failures"]} == {("徐光启", True), ("张三", False)}
    assert set(absent["hall"]) == {"王承恩", "杨嗣昌", "王绍徽"}
    assert attached_records(absent) == {}
    xuguangqi = next(value["entities"][0]["data"] for name, value in returned.values()
                     if name == "read_records" and value.get("entities") and value["entities"][0]["key"] == "徐光启")
    assert xuguangqi["location"] == "松江府上海县"
    assert xuguangqi["status"] == "offstage"
    assert not {"loyalty", "ability", "integrity", "courage", "intrigue"}.intersection(xuguangqi)

    # Multi-admit first page carries continuation query; pages stay within budget and assemble fully.
    first_page = returned[multi_id][1]
    multi_hall = ["王承恩", *names]
    assert first_page["ok"] is True and "hall" not in first_page
    assert (first_page["kind"], first_page["key"]) == ("person", names)
    assert "next" in first_page
    parts = {
        part.tool_call_id: part
        for message in received for part in message.parts if isinstance(part, ToolReturnPart)
    }
    assert all(
        len(part.model_response_str().encode("utf-8")) <= 20_000
        for call_id, part in parts.items()
        if continuations.get(call_id, call_id) == multi_id or call_id == multi_id
    )
    queries = {
        part.tool_call_id: part.args_as_dict()
        for message in received for part in message.parts if isinstance(part, ToolCallPart)
    }
    assembled = record_results(queries, {i: o for i, (_, o) in returned.items()}, continuations)[multi_id]
    assert "next" not in assembled and "hall" not in assembled
    complete = told(court.read.read_records(Officials(people=multi_hall), "person", names))
    assert {e["key"]: e for e in assembled["entities"]} == {e["key"]: e for e in complete["entities"]}


@pytest.mark.parametrize("recording,steps", [("approved", "approved"), ("new_office", "new_office")], indirect=["steps"])
@pytest.mark.parametrize("game_db", ["first_night"], indirect=True)
def test_nights_are_persistent_and_translate_only_after_dismissal(
    tmp_path: Path, game_db: Path, steps, audit, recording
) -> None:
    case = json.loads((RECORDED / f"night_{recording}.json").read_text())
    setting = {"time_of_day": "戌时", "location": "乾清宫西暖阁"}
    responses = [m for m in ModelMessagesTypeAdapter.validate_python(case["scene_responses"]) if isinstance(m, ModelResponse)]
    steps["scene"] = replaying(responses)
    with TestClient(create_app(tmp_path)) as client:
        events = asyncio.Queue()
        client.app.state.web.listeners.add(events)
        save = client.post(
            "/actions", json={"action": "load", "save": game_db.name}
        ).json()["save"]
        assert [state["game"]["face"] for state in state_updates(events)] == ["audience"]
        assert client.get("/state").json()["game"]["night"]["setting"] == setting
        client.post("/actions", json={"action": "say", "words": case["words"][0]})
        assert [
            (state["game"]["running"], len(state["game"]["night"]["turns"]))
            for state in state_updates(events)
        ] == [(True, 0), (False, 1)]
        first = client.get("/state").json()["game"]["night"]
        assert first["setting"] == setting
        assert first["closed"] is False
        assert first["result"] is None
        assert not [
            e for e in audit(tmp_path / save)["entities"] if e["kind"] == "decree"
        ]
    with TestClient(create_app(tmp_path)) as client:
        events = asyncio.Queue()
        client.app.state.web.listeners.add(events)
        client.post("/actions", json={"action": "continue"})
        assert [(state["game"]["night"]["id"], len(state["game"]["night"]["turns"]))
                for state in state_updates(events)] == [(first["id"], 1)]
        assert client.get("/state").json()["game"]["night"] == first
        for index, words in enumerate(case["words"][1:], start=1):
            client.post("/actions", json={"action": "say", "words": words})
            client.portal.call(client.app.state.web.game.drain)
            assert [
                (state["game"]["running"], len(state["game"]["night"]["turns"]),
                 state["game"]["night"]["result"])
                for state in state_updates(events)
            ] == [
                (True, index, None), (False, index + 1, None),
                *([(False, index + 1, "translated")]
                  if recording == "approved" and index == len(case["words"]) - 1 else []),
            ]
        if recording == "new_office":
            client.post("/actions", json={"action": "dismiss"}).raise_for_status()
            client.portal.call(client.app.state.web.game.drain)
            assert [(state["game"]["night"]["closed"], state["game"]["night"]["result"])
                    for state in state_updates(events)] == [(True, None), (True, "translated")]
            client.post("/actions", json={"action": "dismiss"}).raise_for_status()
            assert state_updates(events) == []
        client.post("/actions", json={"action": "load", "save": save})
        night = client.get("/state").json()["game"]["night"]
        assert night["closed"] is True
        assert night["result"] == "translated"
        assert night["setting"] == setting
        records = client.get("/records").json()["entities"]
        assert next(e["data"]["setting"] for e in records if e["id"] == first["id"]) == setting
        ledger = audit(tmp_path / save)
        orders = [e for e in ledger["entities"] if e["kind"] == "decree"]
        assert orders
        shown_orders = [e for e in records if e["kind"] == "decree"]
        assert {e["data"]["origin"] for e in shown_orders} == {"御旨"}
        assert {e["data"]["origin"] for e in orders} == {"emperor"}
        assert all(e["data"]["night_id"] == first["id"] for e in orders)
        assert all(e["data"].get("secret") is False for e in orders)
        assert all(e["data"]["turn"] == {"approved": 4, "new_office": 2}[recording] for e in orders)
        assert all(
            set(e["data"])
            == {"text", "origin", "people", "night_id", "secret", "handler", "turn", "endorsements", "interim"}
            and e["data"]["handler"] is None
            for e in orders
        )
        ids = {e["key"]: e["id"] for e in ledger["entities"] if e["kind"] == "person"}
        for name in ("王承恩", "徐光启") if recording == "approved" else ("王承恩",):
            assert {
                f["detail"]["decree_id"]
                for f in ledger["facts"]
                if f["entity_id"] == ids[name] and f["kind"] == "decreed"
            } == {e["id"] for e in orders}
        if recording == "approved":
            assert not [f for f in ledger["facts"] if f["entity_id"] == ids["杨嗣昌"] and f["kind"] == "decreed"]
            assert all(e["data"]["endorsements"] == [] for e in orders)
        else:
            held = {(e["data"]["office"], e["data"]["territory"]): e["data"]["holders"] for e in ledger["entities"] if e["kind"] == "incumbency"}
            assert held[("户部右侍郎", "")] == ["张我续"]
            steps["work"] = works(({"kind": "夜旨", "text": orders[0]["data"]["text"]}, {"facts": [
                fact("incumbency", "户部右侍郎", "杨嗣昌由户部郎中特擢户部右侍郎。", holders=["杨嗣昌"]),
            ]})).model()
            assert "杨嗣昌" in held[("户部郎中", "")]
            assert {e["data"]["interim"] for e in orders} == {True, False}
            assert [x["endorser"] for e in orders for x in e["data"]["endorsements"]] == ["御笔"]
        assert client.get("/state").json()["game"]["petitions"] == []
        client.post("/actions", json={"action": "month"}).raise_for_status()
        assert client.get("/state").json()["game"]["date"]["month"] == 11
        ledger = audit(tmp_path / save)
        if recording == "new_office":
            assert next(e["data"]["holders"] for e in ledger["entities"] if e["kind"] == "incumbency"
                        and e["data"]["office"] == "户部右侍郎") == ["杨嗣昌"]
        assert {f["entity_id"] for f in ledger["facts"] if f["kind"] == "landed" and f["entity_id"] in {e["id"] for e in orders}} == {e["id"] for e in orders}
        client.post("/actions", json={"action": "open"})
        second = client.get("/state").json()["game"]["night"]
        assert first["id"] != second["id"]
        assert second["turns"] == []
        assert second["setting"] == setting
        assert second["date"] == {"year": 1627, "month": 11}


def assert_twenty_person_set_hall_budget(client, steps) -> None:
    """Twenty four-character names with a full first page: set_hall result ≤20,000 UTF-8 bytes."""
    client.post("/actions", json={"action": "open"}).raise_for_status()
    court = client.app.state.web.game.court
    names = [f"测人{i:02d}" for i in range(20)]
    for name in names:
        court.record(("person", name), [("changed", {})], {"location": CAPITAL, "name": name})
    # Inline pad near PAGE_BYTES so the first page is full (carries next), not deferred to field read.
    court.record(("dossier", names[0]), [("changed", {})], {"pad": "字" * 6100})
    received: list = []
    cont: dict[str, str] = {}
    steps["scene"] = replaying([
        ModelResponse(parts=[ToolCallPart("set_hall", {"add": names, "remove": []}, tool_call_id="twenty")]),
        "ok",
    ], received, continuations=cont)
    client.post("/actions", json={"action": "say", "words": "宣二十人。"})
    client.portal.call(client.app.state.web.game.drain)
    parts = {
        part.tool_call_id: part
        for message in received for part in message.parts if isinstance(part, ToolReturnPart)
    }
    first = parts["twenty"].model_response_object()
    assert first["ok"] is True and "hall" not in first
    assert (first["kind"], first["key"]) == ("person", names)
    assert "next" in first
    assert all(len(part.model_response_str().encode("utf-8")) <= 20_000 for part in parts.values())
    queries = {
        part.tool_call_id: part.args_as_dict()
        for message in received for part in message.parts if isinstance(part, ToolCallPart)
    }
    assembled = record_results(queries, {i: p.model_response_object() for i, p in parts.items()}, cont)["twenty"]
    hall = client.get("/state").json()["game"]["night"]["hall"]
    assert first["treasuries"] == balances(court, hall)
    complete = told(court.read.read_records(Officials(people=hall), "person", names))
    assert {e["key"]: e for e in assembled["entities"]} == {e["key"]: e for e in complete["entities"]}


def run_scene_tools_night(client, case, received, translated, multi):
    court = client.app.state.web.game.court
    # Oversized private files force the recorded multi-admit through #2017 pages.
    for name in multi:
        court.record(("dossier", name), [("changed", {})], {"pad": "字" * 5000})
    for turn, hall in zip(case["turns"], (
        {"王承恩", "杨嗣昌", "王绍徽"},
        {"王承恩", "郭允厚", "王绍徽"},
        {"王承恩", "郭允厚"},
    ), strict=True):
        client.post("/actions", json={"action": "say", "words": turn["emperor_words"]})
        client.portal.call(client.app.state.web.game.drain)
        game = client.get("/state").json()["game"]
        assert game["failure"] is None
        assert set(game["night"]["hall"]) == hall
        assert game["night"]["turns"][-1]["emperor_words"] == turn["emperor_words"]
        assert next(part.content for message in reversed(received)
                    for part in message.parts if part.part_kind == "user-prompt") == speech(turn["emperor_words"])
    assert received[0].parts[0].part_kind == "system-prompt"
    assert received[0].parts[1].part_kind == "system-prompt"
    material = json.loads(received[0].parts[1].content)
    assert isinstance(material["imperial_prestige"], str)
    assert set(material["news"]) == {e["line"] for e in game["desk"]["world"]}
    assert court.nights()[0].result == "translated"
    assert request(translated)["turns"] == [t.model_dump(mode="json") for t in court.nights()[0].turns]
    first, second = sorted(
        court.read.entities("audit", kind="decree"), key=lambda d: d.data["turn"]
    )
    # Knowledge follows the hall at approval, before that turn's scene tools.
    for person, known in (
        ("杨嗣昌", {first.id}),
        ("王绍徽", {first.id, second.id}),
        ("郭允厚", {second.id}),
    ):
        assert {
            d.id for d in court.read.entities(Officials(people=[person]), kind="decree")
        } == known
    return court


def test_scene_material_only_includes_public_decrees_from_this_month(game_db):
    with TestClient(create_app(game_db.parent)) as client:
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        court = client.app.state.web.game.court
        date = court.read.calendar().data
        assert court.scene_material()["today"] == f"{date['year']}年{date['month']}月20日"
        assert "decrees" not in court.scene_material()
        for order, issued in (
            (decree("密查库银。", handler="李若琏"), date),
            (decree("旧旨。"), {**date, "year": date["year"] - 1}),
            (decree(""), date),
            (decree("准发边饷。"), date),
        ):
            court.record(Entity("decree", "", "", order), [
                ("decreed", {**order, "date": issued}), ("landed", {"date": issued}),
            ])
        assert court.scene_material()["decrees"] == ["准发边饷。"]


@pytest.mark.parametrize("game_db", ["first_night"], indirect=True)
def test_scene_tools_use_physical_location_not_office_and_project_dossiers(
    tmp_path: Path, game_db: Path, steps
) -> None:
    case = json.loads((RECORDED / "night_tools.json").read_text())
    case["offices"] = ["内阁首辅", "户部尚书"]
    received: list = []
    continuations: dict[str, str] = {}
    multi = ["杨嗣昌", "王绍徽"]
    translated: list = []
    events = asyncio.Queue()
    with TestClient(create_app(tmp_path)) as client:
        client.app.state.web.listeners.add(events)
        client.post("/actions", json={"action": "load", "save": game_db.name})
        steps["scene"] = replaying(scene_tool_script(case), received, continuations=continuations)
        steps["NightDeclaration"] = replaying(case["replies"], translated)
        court = run_scene_tools_night(client, case, received, translated, multi)
        book = client.get("/records").json()
        person = next(e for e in book["entities"] if e["kind"] == "person" and e["key"] == "王体乾")
        assert person["data"]["waiting_audience"] is False
        assert [f["detail"]["night_id"] for f in book["facts"]
                if f["kind"] == "audience_admitted" and f["entity_id"] == person["id"]] == [
            client.get("/state").json()["game"]["night"]["id"]
        ]
        assert_scene_tool_returns(
            received, events, court, continuations,
            (multi, "toolu_01HpPBW2pUSsbkYWHzFR5vLd"),
        )
        assert_twenty_person_set_hall_budget(client, steps)


@pytest.mark.parametrize("game_db", ["first_night"], indirect=True)
@pytest.mark.parametrize("case", [
    "retry", "dismiss_tool", "dismiss_tool_translation", "dismiss_button", "button_in_flight", "next_night", "reopen",
])
def test_continuation_failure_after_a_successful_tool(
    tmp_path: Path, game_db: Path, steps, case,
) -> None:
    first_calls: list[list] = []
    tool = "dismiss" if case in {"dismiss_tool", "dismiss_tool_translation", "next_night", "reopen"} else "set_hall"
    frozen = tmp_path / "frozen" / game_db.name

    async def continuation_failure() -> ModelHTTPError:
        if case == "reopen":
            # The save as committed when the tool's dismissal request has landed and this turn is still in flight.
            frozen.parent.mkdir()
            with closing(sqlite3.connect(game_db)) as source, closing(sqlite3.connect(frozen)) as target:
                source.backup(target)
        if case == "button_in_flight":
            # The player presses the dismiss button through the HTTP entry while this turn is still in flight.
            async with AsyncClient(transport=ASGITransport(client.app), base_url="http://game") as live:
                (await live.post("/actions", json={"action": "dismiss"})).raise_for_status()
        return ModelHTTPError(429, "recording")

    def first_replies():
        yield ModelResponse(parts=[ToolCallPart(
            tool, {"add": ["杨嗣昌"], "remove": []} if tool == "set_hall" else {}, tool_call_id="first",
        )])
        yield continuation_failure()

    replies = first_replies()
    steps["scene"] = replaying(lambda messages: first_calls.append(list(messages)) or next(replies))
    if case == "dismiss_tool_translation":
        # The night's translation also fails: both failures stay on the desk, each with its own action.
        steps["NightDeclaration"] = replaying([ModelHTTPError(429, "recording")])
    with TestClient(create_app(tmp_path)) as client:
        client.post("/actions", json={"action": "load", "save": game_db.name})
        client.post("/actions", json={"action": "say", "words": "宣杨嗣昌。"})
        client.portal.call(client.app.state.web.game.drain)
        if case == "dismiss_button":
            # The turn failed first; the player then closes the night, and the retryable failure becomes the report.
            client.post("/actions", json={"action": "dismiss"}).raise_for_status()
            client.portal.call(client.app.state.web.game.drain)
        game = client.get("/state").json()["game"]
        assert game["night"]["turns"] == []
        if case != "retry":
            # Whoever closed the night, its failed last turn is reported and never retried.
            assert (game["face"], game["night"]["closed"]) == ("desk", True)
            assert (game["reported"]["action"], game["reported"]["payload"]["type"]) == ("say", "ModelHTTPError")
            if case == "dismiss_tool_translation":
                assert game["failure"]["action"] == "translation"
            else:
                assert game["failure"] is None
                assert client.post("/actions", json={"action": "retry"}).status_code == 409
            if case == "reopen":
                # Reopened from that commit, the resumed turn fails again: the report survives the restart.
                steps["scene"] = replaying(lambda _: ModelHTTPError(429, "recording"))
                with TestClient(create_app(configured_directory(frozen.parent))) as reopened:
                    reopened.post("/actions", json={"action": "load", "save": frozen.name}).raise_for_status()
                    reopened.portal.call(reopened.app.state.web.game.drain)
                    state = reopened.get("/state").json()["game"]
                    assert (state["night"]["closed"], state["failure"], state["reported"]["action"],
                            state["reported"]["payload"]["type"]) == (True, None, "say", "ModelHTTPError")
                    assert reopened.post("/actions", json={"action": "retry"}).status_code == 409
            if case == "next_night":
                # The report belongs to its own night; a later night closed normally does not inherit it.
                client.post("/actions", json={"action": "open"}).raise_for_status()
                client.post("/actions", json={"action": "dismiss"}).raise_for_status()
                client.portal.call(client.app.state.web.game.drain)
                later = client.get("/state").json()["game"]
                assert (later["night"]["id"] != game["night"]["id"], later["night"]["turns"], later["reported"]) == (
                    True, [], None,
                )
            return
        assert game["failure"]["action"] == "say"
        assert game["reported"] is None
        assert "杨嗣昌" in game["night"]["hall"]

        retry_calls: list[list] = []
        retry_received: list = []
        retry_replies = iter([
            ModelResponse(parts=[ToolCallPart("set_hall", {"add": ["杨嗣昌"], "remove": []}, tool_call_id="retry")]),
            "臣杨嗣昌见驾。",
        ])
        steps["scene"] = replaying(
            lambda messages: retry_calls.append(list(messages)) or next(retry_replies),
            retry_received,
        )
        client.post("/actions", json={"action": "retry"}).raise_for_status()
        client.portal.call(client.app.state.web.game.drain)
        game = client.get("/state").json()["game"]
        assert game["failure"] is None
        assert len(game["night"]["turns"]) == 1
        assert "杨嗣昌" in game["night"]["hall"]
        court = client.app.state.web.game.court

        # Retry starts from the same input as the first attempt; failed tool traffic is not history.
        def prompt_parts(messages):
            return [
                (part.part_kind, getattr(part, "content", None))
                for message in messages for part in message.parts
                if part.part_kind in {"system-prompt", "user-prompt"}
            ]

        assert prompt_parts(retry_calls[0]) == prompt_parts(first_calls[0])
        assert not any(
            isinstance(part, (ToolCallPart, ToolReturnPart))
            for message in retry_calls[0] for part in message.parts
        )

        hall = client.get("/state").json()["game"]["night"]["hall"]
        assert_set_hall_page(tool_returns(retry_received)["retry"][1], court, ["杨嗣昌"], hall)


@pytest.mark.parametrize("recording,case,game_db", [
    ("endorsed", case, "backed_night") for case in ["approved", "held", "form", "source", "name", "person"]
] + [("double", "approved", "double_backed_night")], indirect=["game_db"])
def test_backing_follows_its_decree_and_signers(game_db, steps, audit, case, recording):
    recording = json.loads((RECORDED / f"night_{recording}.json").read_text())
    reply = json.loads(recording["replies"][-1])
    declared = reply["decrees"][0]["endorsements"]
    received = []
    if case not in {"approved", "held"}:
        decree = reply["decrees"][0]
        if case == "person":
            decree["people"][0] = "不存在的领旨者"
        else:
            declared[0] = {
                "form": {"form": "力保", "source_chat_turn_id": declared[0]["source_chat_turn_id"]},
                "source": {**declared[0], "source_chat_turn_id": "other-night"},
                "name": {**declared[0], "endorser": "不存在的担名人"},
            }[case]
        steps["NightDeclaration"] = replaying([json.dumps(reply, ensure_ascii=False)] * 2, received)
    else:
        steps["NightDeclaration"] = replaying(recording["replies"])
    steps["deliberation"] = replaying(
        [(RECORDED / "deliberation_rejected.txt").read_text() if case == "held" else RECORDED_REPLIES["deliberation"]], received,
    )
    with TestClient(create_app(game_db.parent)) as client:
        client.post("/actions", json={"action": "load", "save": game_db.name})
        client.post("/actions", json={"action": "dismiss"}).raise_for_status()
        client.portal.call(client.app.state.web.game.drain)
        state = client.get("/state").json()["game"]
        assert state["failure"] is None
        if case not in {"approved", "held"}:
            assert state["night"]["result"] == "unhandled"
            retries = retried(received)
            assert len(retries) == 1
            if case == "form":
                errors = retries[0]
                assert any(
                    item["type"] == "missing"
                    and item["loc"] == ["decrees", 0, "endorsements", 0, "endorser"]
                    and item["input"] == {
                        "form": "力保", "source_chat_turn_id": declared[0]["source_chat_turn_id"],
                    }
                    for item in errors
                )
                assert any(
                    item["type"] == "literal_error"
                    and item["loc"] == ["decrees", 0, "endorsements", 0, "form"]
                    and item["input"] == "力保"
                    for item in errors
                )
            if case in {"name", "person"}:
                failure = retries[0]
                assert (failure["field"], failure["current"]) == {
                    "name": ("decrees[0].endorsements[0].endorser", "不存在的担名人"),
                    "person": ("decrees[0].people[0]", "不存在的领旨者"),
                }[case]
                assert failure["expected"] == {"catalogue": "person"}
                assert set(failure) == {"field", "current", "expected", "action"}
            ledger = audit(game_db)
            assert not [e for e in ledger["entities"] if e["kind"] == "decree"]
            assert len([f for f in ledger["facts"] if f["kind"] == "unhandled"]) == 1
            assert [f["detail"] for f in client.get("/records").json()["facts"] if f["kind"] == "unhandled"] == [{}]
            # One terminal night failure proves month handoff; the other
            # invalid fields still prove rejection and opening the next night.
            if case == "source":
                client.post("/actions", json={"action": "month"}).raise_for_status()
                state = client.get("/state").json()["game"]
                assert (state["face"], state["failure"], state["date"]["month"]) == ("desk", None, 11)
            client.post("/actions", json={"action": "open"}).raise_for_status()
            assert client.get("/state").json()["game"]["night"]["turns"] == []
            return
        assert state["night"]["result"] == "translated"
        ledger = audit(game_db)
        decree = next(e for e in ledger["entities"] if e["kind"] == "decree")
        # The ledger lands exactly what the replayed declaration declared.
        assert decree["data"]["endorsements"] == declared
        assert not received
        for endorsement in (e for e in declared if e["endorser"] != "御笔"):
            assert [f["detail"]["decree_id"] for f in ledger["facts"]
                    if f["kind"] == "endorsed" and f["entity_id"] == next(e["id"] for e in ledger["entities"] if e["key"] == endorsement["endorser"])] == [decree["id"]]
        assert state["petitions"] == []
        client.post("/actions", json={"action": "month"}).raise_for_status()
        assert json.loads(received[-1].parts[0].content)["context"]["decree"]["data"]["endorsements"] == decree["data"]["endorsements"]
        if case == "held":
            state = client.get("/state").json()["game"]
            assert state["petitions"][0]["options"] == [DELIBERATION_OPTIONS[key].model_dump() for key in ("forced", "withdrawn", "held", "endorsed")]
            client.post("/actions", json={"action": "choose", "petition": state["petitions"][0]["id"], "option": 2}).raise_for_status()
            client.portal.call(client.app.state.web.game.drain)
        ledger = audit(game_db)
        assert not [f for f in ledger["facts"] if f["kind"] == "changed" and f["detail"]["origin_ref"] == decree["id"] and "imperial_prestige" in f["detail"]["actual"]]
        assert not [f for f in ledger["facts"] if f["kind"] == "interim"]
        assert not [f for f in ledger["facts"] if f["kind"] == "changed" and "satisfaction" in f["detail"].get("actual", {})]
        signers = [e for e in declared if e["endorser"] != "御笔"]
        dossiers = []
        dossier_recording = json.loads((RECORDED / "endorsed_dossier.json").read_text())
        steps["scene"] = replaying(
            ModelMessagesTypeAdapter.validate_python(dossier_recording["messages"]), dossiers
        )
        client.post("/actions", json={"action": "open"}).raise_for_status()
        client.post("/actions", json={"action": "say", "words": dossier_recording["words"]}).raise_for_status()
        assert client.get("/state").json()["game"]["failure"] is None
        returned = {
            p.model_response_object()["entities"][0]["key"]: p.model_response_object()
            for m in dossiers for p in m.parts
            if isinstance(p, ToolReturnPart) and p.tool_name == "read_records"
        }
        for signer in signers:
            events = [{"kind": f["kind"], **f["detail"]} for f in returned[signer["endorser"]]["facts"]]
            assert [
                (e["decree_id"], e["endorser"], e["form"])
                for e in events if e["kind"] == "endorsed"
            ] == [(decree["id"], signer["endorser"], signer["form"])]


def test_failed_night_translation_is_terminal_and_reaches_following_nights(
    tmp_path: Path, game_db: Path, steps, audit
) -> None:
    cases = INVALID_RECORDING["cases"]
    steps["scene"] = replaying([case["scene"] for case in cases.values()])
    steps["NightDeclaration"] = replaying(
        [case["reply"] for case in cases.values() for _ in range(2)],
    )
    with TestClient(create_app(tmp_path)) as client:
        save = client.post(
            "/actions", json={"action": "load", "save": game_db.name}
        ).json()["save"]
        before = audit(tmp_path / save)["entities"]
        nights = []
        for case in cases:
            assert client.post("/actions", json={"action": "open"}).status_code == 204
            assert (
                client.post(
                    "/actions",
                    json={"action": "say", "words": INVALID_RECORDING["emperor_words"]},
                ).status_code
                == 204
            )
            state = client.get("/state").json()["game"]
            assert state["face"] == "audience"
            assert len(state["night"]["turns"]) == 1
            assert state["failure"] is None
            assert (
                client.post("/actions", json={"action": "dismiss"}).status_code == 204
            )
            client.post("/actions", json={"action": "load", "save": save})
            state = client.get("/state").json()["game"]
            assert state["face"] == "desk"
            assert state["night"]["result"] == "unhandled"
            assert state["failure"] is None
            ledger = audit(tmp_path / save)
            nights.append(state["night"]["id"])
            assert [
                e for e in ledger["entities"] if e["kind"] != "night"
            ] == before
        assert {
            f["entity_id"]
            for f in client.get("/records").json()["facts"]
            if f["kind"] == "unhandled"
        } == set(nights)
        assert all(
            not f["detail"]
            for f in client.get("/records").json()["facts"]
            if f["kind"] == "unhandled"
        )
        assert client.post("/actions", json={"action": "open"}).status_code == 204
    with TestClient(create_app(tmp_path)) as client:
        assert client.get("/state").json()["game"] is None
        client.post("/actions", json={"action": "continue"})
        state = client.get("/state").json()["game"]
        assert state["face"] == "audience"
        assert state["night"]["turns"] == []
        assert client.post("/actions", json={"action": "month"}).status_code == 409
