"""The next desk distinguishes an actual admission from merely opening court."""

import json

import pytest
from pydantic_ai.messages import ModelResponse, ToolCallPart

from tests.desk_models import decree, pin, pin_store, request, returns, worlds
from tests.test_court import replaying
from tests.test_desk import ACCEPTED, ARMY, player

__all__ = ["player"]


def test_world_separates_admitted_and_still_waiting(player, steps):
    court = player.client.app.state.web.game.court
    assert court.read.waiting_audience() == []
    for name, status, waiting in (
        ("黄立极", "active", True), ("郭允厚", "active", True),
        ("张瑞图", "inactive", True), ("王体乾", "active", False),
    ):
        court.record(("person", name), [("changed", {})], {"status": status, "waiting_audience": waiting})
    steps["scene"] = replaying([
        ModelResponse(parts=[ToolCallPart("set_hall", {"add": ["黄立极"], "remove": []})]),
        "【黄立极】臣叩见陛下。",
    ])
    steps["NightDeclaration"] = replaying(['{"decrees":[]}'])
    assert player.act("open") == 204
    assert set(court.read.waiting_audience()) == {"黄立极", "郭允厚"}
    assert player.act("say", words="宣黄立极入殿") == 204
    assert "黄立极" in player.settle()["night"]["hall"]
    assert player.act("dismiss") == 204
    player.settle()
    assert court.read.waiting_audience() == ["郭允厚"]
    world = worlds()
    steps["world"] = world.model()
    state = player.press()
    assert state["failure"] is None
    assert court.read.waiting_audience() == []
    assert world.inputs[0]["waiting_people"] == []
    people = court.read.entities("audit", kind="person", key=["郭允厚", "张瑞图"])
    assert {e.key: e.data["waiting_audience"] for e in people} == {"郭允厚": False, "张瑞图": False}
    assert player.press()["failure"] is None
    assert world.inputs[1]["previous_whispers"] == []


def test_public_headlines_whispers_and_real_visitors(player, steps):
    court = player.client.app.state.web.game.court
    for name in ("田尔耕", "许显纯"):
        court.record(("person", name), [("changed", {})], {"status": "jailed", "waiting_audience": True})
    brief = {
        "echoes": [],
        "waiting": "郭允厚候见，禀田尔耕、许显纯狱事。",
        "waiting_people": ["郭允厚", "田尔耕", "许显纯"],
        "whisper": "皇爷，可问户部。",
        "world": [{"line": "兵变。", "known": "public", "priority": "头条"},
                  {"line": "密议军饷。", "known": "official"},
                  {"line": "修桥。", "known": "public", "priority": "琐事"}],
    }
    seen = []
    steps["world"] = replaying([json.dumps(brief)])
    steps["rumour"] = replaying(lambda m: seen.append(request(m)) or "街谈。")
    state = player.press()
    assert state["failure"] is None
    assert state["waiting_people"] == ["郭允厚"]
    assert [r["priority"] for r in state["desk"]["world"]] == ["头条", "大事", "琐事"]
    assert seen[0]["context"]["public_reports"] == ["兵变。", "修桥。"]
    world = worlds()
    steps["world"] = world.model()
    assert player.press()["failure"] is None
    assert world.inputs[0]["previous_whispers"] == [brief["whisper"]]


@pytest.mark.parametrize("ordered", [1, 2])
def test_review_gets_the_decree_without_the_words_it_came_from(player, steps, ordered):
    """A secret is spoken of in the public decree's turn, and ordered there or only in the next."""
    spoken = ("西边田亩要查实", "朕疑崔呈秀匿赃", "方才那桩你悄悄去办", "烛影摇红", "奴婢记下了")
    said = [f"{spoken[0]}。{spoken[1]}。", f"{spoken[2]}。"]
    scene = f"【旁白】{spoken[3]}。\n【王承恩】{spoken[4]}。"

    def translate(messages):
        turn = request(messages)["turns"][0]["id"]
        return json.dumps({"decrees": [
            decree("着户部清丈陕西。", ["郭允厚"], endorsements=[
                {"endorser": "郭允厚", "form": "会签", "source_chat_turn_id": turn}]),
            decree("访查崔呈秀家产。", handler="王承恩", turn=ordered)]})

    sent = []

    def review(messages):
        sent[:] = messages
        return ACCEPTED if len(messages) > 1 else ModelResponse(parts=[ToolCallPart("take_seat", {"name": "黄立极"})])

    steps["scene"], steps["NightDeclaration"], steps["deliberation"] = replaying([scene] * 2), replaying(translate), replaying(review)
    for action in ({"action": "open"}, *({"action": "say", "words": words} for words in said), {"action": "dismiss"}):
        assert player.act(**action) == 204
    player.settle()
    assert player.press()["failure"] is None
    given = request(sent)["context"]["decree"]["data"]
    assert given["text"] == "着户部清丈陕西。"
    assert [(e["endorser"], e["form"]) for e in given["endorsements"]] == [("郭允厚", "会签")]
    material = json.dumps([request(sent), *returns(sent)], ensure_ascii=False)
    assert not [words for words in (*spoken, "访查崔呈秀家产") if words in material]


@pytest.mark.parametrize("change", [{"location": "陕西"}, {"status": "jailed"}, {"transit_to": "山东"}])
def test_review_uses_current_seats_and_retries_unavailable_signer(player, steps, change):
    court = player.client.app.state.web.game.court
    player.night(decree("传朕旨意，核饷。"))
    player.settle()
    court.record(("person", "黄立极"), [("changed", {})], change)
    calls = []

    def answer(messages):
        calls.append(request(messages)["context"])
        return json.dumps({**json.loads(ACCEPTED), "signer": "黄立极" if len(calls) == 1 else "郭允厚"})

    steps["deliberation"] = replaying(answer)
    assert player.press()["failure"] is None
    assert len(calls) == 2
    bench = calls[0]["bench"]
    assert bench["holders"]["户部尚书"] == ["郭允厚"] and "四川巡按御史" not in bench["holders"]
    assert all("黄立极" not in names for role in bench.values() for names in role.values())
    verdict, = court.read.facts("audit", kind="deliberation")
    assert verdict.detail["signer"] == "郭允厚"


@pytest.mark.parametrize("signer, other", [("郭允厚", "许誉卿"), ("许誉卿", "郭允厚")])
def test_review_reads_as_its_signer_alone(player, steps, signer, other):
    court = player.client.app.state.web.game.court
    player.night(decree("清丈陕西，核关宁兵额。", people=["郭允厚"]))
    player.settle()
    pin(court, "region", 陕西={"hidden_land": 1234.56})
    pin_store(court, "陕西", C_中饱=3.2178)
    pin(court, "army", **{ARMY: {"actual_manpower": 61_237}})
    pin(court, "account", 国库={"taels": 7_654_321, "known_to": ["郭允厚"]})
    sent = []

    def look():
        return [ToolCallPart("read_records", {"kind": kind, "key": key}) for kind, key in (
            ("region", "陕西"), ("army", ARMY), ("account", "国库"), ("person", other))]

    def review(messages):
        sent[:] = messages
        verdict = {**json.loads(ACCEPTED), "signer": signer}
        return [
            ModelResponse(parts=look()),
            ModelResponse(parts=[ToolCallPart("take_seat", {"name": signer})]),
            ModelResponse(parts=look()),
            ModelResponse(parts=[ToolCallPart("take_seat", {"name": other})]),
            json.dumps({**verdict, "signer": other}),
            json.dumps(verdict),
        ][sum(isinstance(m, ModelResponse) for m in messages)]

    steps["deliberation"] = replaying(review)
    assert player.press()["failure"] is None
    # Everything the model was sent, its own input and every lookup.
    material = json.dumps([p.content for m in sent for p in m.parts if p.part_kind in ("user-prompt", "tool-return")], ensure_ascii=False)
    assert not [hidden for hidden in ("hidden_land", "1234.56", "C_中饱", "3.2178", "actual_manpower", ": 61237") if hidden in material]
    region, army, vault, colleague = before = returns(sent)[:4]
    seat, *after, refusal = returns(sent)[4:]
    assert region == army == {"status": "not_found"}
    assert after[:2] == before[:2]
    assert vault["entities"][0]["data"] == {"name": "国库"}
    assert after[2]["entities"][0]["data"].get("taels") == (7_654_321 if signer == "郭允厚" else None)
    assert after[3] == colleague and "dossier" not in colleague["entities"][0]["data"]
    assert [(s["key"], "dossier" in s["data"]) for s in seat["speakers"]] == [(signer, True)]
    assert [(row["key"], "faction" in row["data"]) for row in seat["context"]["linked"]["state"]] == [("郭允厚", signer == "郭允厚")]
    assert list(refusal) == ["refused"]
    verdict, = court.read.facts("audit", kind="deliberation")
    assert verdict.detail["signer"] == signer


def test_empty_outer_court_leaves_open_order_to_work(player, steps):
    court = player.client.app.state.web.game.court
    player.night(decree("核饷。"))
    player.settle()
    for seat in court.read.entities("audit", kind="incumbency"):
        court.record(seat.id, [("changed", {})], {"holders": [], "acting": []})
    steps["deliberation"] = replaying([])
    assert player.press()["failure"] is None
    assert not court.read.facts("audit", kind="deliberation")
    assert court.read.facts("audit", kind="worked")
