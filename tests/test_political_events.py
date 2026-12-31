import json
from contextlib import closing

from pydantic_ai.messages import SystemPromptPart

from ming.middle.court import Court
from tests.desk_models import ToolScript, matters, works, worlds
from tests.test_court import fact, replaying
from tests.test_desk import player

__all__ = ["player"]

NOVEMBER = {"year": 1627, "month": 11}
JANUARY = {"year": 1628, "month": 1}


def due(court, date):
    return {event["data"]["id"] for event in court.read.political_events_due(date)}


def test_impeachment_and_return_follow_current_office(game_db):
    with closing(Court(game_db)) as court:
        assert {p.key for p in court.read.entities("audit", kind="person", key=["钱嘉征", "杨维垣"])} == {"钱嘉征", "杨维垣"}
        assert not due(court, court.read.calendar().data)
        assert due(court, NOVEMBER) == {"wei_impeachment_1627"}
        court.record(("person", "魏忠贤"), [("changed", {})], {"status": "dead"})
        assert due(court, JANUARY) == {"new_era_1628"}
        court.record(("person", "魏忠贤"), [("changed", {})], {"status": "active"})
        seats = [s for s in court.read.entities("audit", kind="incumbency") if "魏忠贤" in s.data["holders"]]
        first, second = seats
        court.record(first.id, [("changed", {})], {"holders": []})
        assert due(court, NOVEMBER) == {"wei_impeachment_1627"}
        court.record(second.id, [("changed", {})], {"holders": []})
        assert not due(court, NOVEMBER)
        assert due(court, JANUARY) == {"new_era_1628", "donglin_return_1628"}
        court.record(first.id, [("changed", {})], {"acting": ["魏忠贤"]})
        assert due(court, JANUARY) == {"new_era_1628", "wei_impeachment_1627", "eunuch_obstruction_1627"}


def test_stipend_protest_threshold(game_db):
    with closing(Court(game_db)) as court:
        rate, = court.read.entities("audit", kind="fiscal", key="宗室禄米_rate")
        assert rate.data["value"] == 55
        protest = "princes_stipend_protest_1628"
        assert protest not in due(court, JANUARY)
        court.record(rate.id, [("changed", {})], {"value": 50})
        assert protest not in due(court, JANUARY)
        court.record(rate.id, [("changed", {})], {"value": 49})
        assert protest in due(court, JANUARY)


def test_stipend_protest_uses_payment_policy_until_expiry(game_db):
    with closing(Court(game_db)) as court:
        rate, = court.read.entities("audit", kind="fiscal", key="宗室禄米_rate")
        assert rate.data["value"] == 55
        court.record(("fiscal", "宗室禄米_base"), [("changed", {})], {
            "payment_policy": {"factor": 0.5, "until": JANUARY},
        })
        protest = "princes_stipend_protest_1628"
        assert protest in due(court, JANUARY)
        assert protest not in due(court, {"year": 1628, "month": 2})


def test_world_front_receives_and_closes_impeachment(player, steps):
    event = fact("historical_event", "钱嘉征疏劾魏忠贤十大罪", terminal_reason="奉诏撤疏，另交廷议")
    work = works(({"kind": "天下事"}, {"facts": [event]}))
    steps["work"] = work.model()
    assert player.press()["failure"] is None
    node, = work.inputs[0]["due_events"]
    assert node["data"]["id"] == "wei_impeachment_1627"
    assert due(player.client.app.state.web.game.court, JANUARY) == {"new_era_1628", "eunuch_obstruction_1627"}


def test_reign_name_changes_only_when_a_decree_proclaims_it(player, steps):
    def shown(state):
        return {k: state["date"][k] for k in ("year", "month")}, state["eras"]

    def pass_month():
        state = player.press()
        assert state["failure"] is None
        return shown(state)

    proclaimed = {"name": "永昌", "first_year": 1628}
    old = [{"name": "天启", "first_year": 1621}]
    new = [*old, proclaimed]
    steps["matters"] = matters()
    assert shown(player.state) == ({"year": 1627, "month": 10}, old)
    assert pass_month() == (NOVEMBER, old)
    assert pass_month() == ({"year": 1627, "month": 12}, old)
    assert pass_month() == (JANUARY, old)

    steps["work"] = works(({"kind": "天下事"}, {"facts": [fact("world", "天下", era=proclaimed)]})).model()
    assert pass_month() == ({"year": 1628, "month": 2}, new)

    work, news = works(), worlds()
    steps["work"], steps["world"] = work.model(), news.model()
    for month in range(3, 13):
        assert pass_month() == ({"year": 1628, "month": month}, new)
    assert pass_month() == ({"year": 1629, "month": 1}, new)
    # Those who write the month are told the same reign name the emperor sees.
    assert [given["era"] for given in work.inputs + news.inputs] == [proclaimed] * len(work.inputs + news.inputs)
    assert work.inputs and news.inputs
    scene = {}

    def spoken(messages):
        _, material = (p.content for p in messages[0].parts if isinstance(p, SystemPromptPart))
        scene.update(json.loads(material))
        return "【王承恩】奴婢在。"

    steps["scene"] = replaying(spoken)
    assert player.act("open") == 204
    assert player.act("say", words="今是何年？") == 204
    assert player.settle()["failure"] is None
    assert scene["era"] == proclaimed
    player.reopen()
    assert shown(player.state) == ({"year": 1629, "month": 1}, new)


def test_malformed_era_is_refused_and_the_corrected_one_lands(player, steps):
    def declared(era):
        return {"facts": [fact("world", "天下", era=era)], "reports": [], "decree_events": []}

    good = {"name": "弘光", "first_year": 1627}

    def rounds(given):
        item, = given["items"]
        return [[("declare", {"items": [{"id": item["id"], "declaration": declared(era)}]})]
                for era in ({"name": "", "first_year": "1627"}, good)]

    script = ToolScript(rounds)
    steps["work"] = script.model()
    state = player.press()
    assert (state["failure"], state["eras"][1:]) == (None, [good])
    assert len(script.results[0]) == 2
