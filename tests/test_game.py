import json

from pydantic_ai.exceptions import ModelHTTPError

from ming.audience import speech
from tests.desk_models import matter, matters
from tests.test_court import replaying
from tests.test_desk import player

__all__ = ["player"]


def test_ask_about_document_retries_and_replays_in_its_own_turn(player, steps):
    label, excerpt = "疏" * 120, "银" * 2500
    context = {"label": f" {label}余 ", "excerpt": f" {excerpt}余 "}
    assert player.act("open") == 204
    steps["scene"] = replaying([ModelHTTPError(429, "recording")])
    player.act("say", words="何意？", context=context, public_decree=True)
    assert player.settle()["failure"]["payload"]["context"] == {"label": label, "excerpt": excerpt}
    player.reopen()
    messages = []
    steps["scene"] = replaying(["回万岁。"], messages)
    assert player.act("retry") == 204
    turn, = player.settle()["night"]["turns"]
    assert turn["emperor_words"] == "何意？" and turn["context_label"] == label
    assert turn["public_decree"] is True
    assert "context_excerpt" not in turn
    records = player.client.get("/records").json()
    recorded, = (e["data"] for e in records["entities"] if e["kind"] == "night")
    assert recorded["turns"] == [turn]
    first = f"[皇帝指着案头「{label}」问道]\n{excerpt}\n\n[明发圣旨]\n{speech('何意？')}"
    assert messages[-1].parts[-1].content == first
    player.reopen()
    messages.clear()
    steps["scene"] = replaying(["是。", "遵旨。"], messages)
    assert player.act("say", words="再说。", context={"label": " 另一疏 ", "excerpt": " "}) == 204
    second = f"[皇帝指着案头「另一疏」问道]\n\n{speech('再说。')}"
    messages.clear()
    assert player.act("say", words="好。", context={"label": " ", "excerpt": ""}) == 204
    player.settle()
    night, = player.client.app.state.web.game.court.nights()
    attached, blank, plain = json.loads(night.model_dump_json())["turns"]
    assert attached["context_excerpt"] == excerpt
    assert "context_excerpt" not in blank and "context_excerpt" not in plain
    parts = [part for m in messages for part in m.parts]
    assert [p.content for p in parts if p.part_kind == "user-prompt"] == [first, second, speech("好。")]
    assert all(label not in p.content and excerpt not in p.content for p in parts if p.part_kind == "system-prompt")


def test_waiting_line_and_button_follow_admission_and_renewal(player):
    court = player.client.app.state.web.game.court
    calendar = court.read.calendar()
    lines = ["黄立极候见。", "郭允厚候见。"]
    court.record(calendar.id, [("desk", {"section": "waiting", "line": line, "waiting_people": [name], "date": calendar.data})
                                for line, name in zip(lines, ["黄立极", "郭允厚"], strict=True)])
    assert player.act("open") == 204
    court.set_hall(court.latest_night().id, ["黄立极"], [])
    assert player.act("dismiss") == 204
    state = player.settle()
    assert state["waiting_people"] == ["郭允厚"]
    assert state["desk"]["waiting"] == [{"line": lines[1]}]
    court.record(("person", "黄立极"), [("changed", {})], {"waiting_audience": True})
    state = player.state
    assert set(state["waiting_people"]) == {"黄立极", "郭允厚"}
    assert state["desk"]["waiting"] == [{"line": line} for line in lines]


def test_shared_waiting_line_remains_until_last_admission(player):
    court = player.client.app.state.web.game.court
    calendar = court.read.calendar()
    line = "黄立极、郭允厚候驾午门。"
    court.record(calendar.id, [("desk", {"section": "waiting", "line": line, "waiting_people": ["黄立极", "郭允厚"], "date": calendar.data})])
    assert player.act("open") == 204
    night_id = court.latest_night().id
    court.set_hall(night_id, ["黄立极"], [])
    assert player.state["desk"]["waiting"] == [{"line": line}]
    court.set_hall(night_id, ["郭允厚"], [])
    assert player.state["desk"]["waiting"] == []


def test_unruled_desk_shows_closed_night_failures(player, steps):
    steps["matters"] = matters(matter("关宁欠饷", ["毕自严"]), months=1)
    desk = player.press()["desk"]
    assert desk["filled"] and desk["matters"][0]["petitions"][0]["choice"] is None
    steps["scene"] = replaying([ModelHTTPError(429, "recording")])
    steps["NightDeclaration"] = replaying([ModelHTTPError(429, "recording")])
    assert player.act("open") == 204
    player.act("say", words="还欠多少？")
    assert player.act("dismiss") == 204
    game = player.settle()
    assert game["night"]["closed"]
    assert game["failure"]["action"] == "translation"
    assert game["reported"]["action"] == "say"
    assert game["face"] == "desk"
