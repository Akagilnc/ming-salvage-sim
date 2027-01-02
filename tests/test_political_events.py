import json
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.messages import ModelResponse, SystemPromptPart, ToolCallPart

from ming.middle.calendar import previous_month
from ming.middle.court import Court
from ming.month_steps.agenda import world_front
from tests.desk_models import ToolScript, matters, returns, works, worlds
from tests.test_court import fact, replaying
from tests.test_desk import Player, lost_once, player

__all__ = ["player"]

NOVEMBER = {"year": 1627, "month": 11}
JANUARY = {"year": 1628, "month": 1}


JISI = "己巳之变：皇太极绕道入喜峰口"
MAO = "袁崇焕斩毛文龙"
YUAN = "袁崇焕下狱"


def press(player: Player, *facts: dict[str, Any]) -> tuple[set[str], dict[str, dict[str, Any]]]:
    work = works(({"kind": "天下事"}, {"facts": list(facts)}))
    player.steps["work"] = work.model()
    player.steps["matters"] = matters()
    state: dict[str, Any] = player.press()
    assert state["failure"] is None and state["desk"]["filled"]
    assert not state["desk"]["matters"]
    given, = work.inputs
    return {e["entity"] for e in given.get("due_events", [])}, {e["key"]: e["data"] for e in given["linked"]["state"]}


@pytest.fixture
def court(player: Player) -> Court:
    return player.client.app.state.web.game.court


@pytest.mark.parametrize("game_db", ["opening_desk"], indirect=True)
def test_every_gate_resolves_on_opening(player, court: Court):
    """Whatever an event of the shipped game names is in its ledger; which events a gate then lets through is tested below."""
    events = court.read.entities("audit", kind="historical_event")
    # In the month each event opens its gate is read, even behind a failing prerequisite.
    for year, month in sorted({(e.data["trigger_year"], e.data["trigger_month"]) for e in events}):
        for engine in (False, True):
            court.read.events_due({"year": year, "month": month}, engine=engine)
    names = {(row.kind, row.key) for row in court.read.entities("audit")}
    for event in events:
        # Each stays open for good or names its last year.
        assert ("open_window" in event.data) != ("trigger_end_year" in event.data)
        for ref in [*event.data.get("related", []), *event.data.get("effect_on_trigger", {})]:
            assert tuple(ref.split(".")) in names
        for key, (_, target) in event.data["trigger_gate"].items():
            assert tuple(key.split(".")[:2]) in names
            if key.endswith((".power_id", ".controlled_by", ".location")):
                assert ("region" if key.endswith(".location") else "power", target) in names


def test_a_lookup_finds_only_events_whose_conditions_hold(player, court: Court):
    dated = {e.key: (e.data["trigger_year"], e.data["trigger_month"]) for e in court.read.entities("audit", kind="historical_event")}
    months = sorted(set(dated.values()))
    now = months[len(months) // 2]
    settled = min(dated, key=lambda event: dated[event])
    court.record(("historical_event", settled), [("changed", {})], {"terminal_state": "已发"})
    court.record(court.read.calendar().id, [("changed", {})], previous_month({"year": now[0], "month": now[1]}))
    work = works()
    script, known, read = work.reply, {settled}, []

    def reply(messages, info):
        scripted = script(messages, info)
        if len(messages) > 1:
            read[:] = returns(messages)[:3]
            return scripted
        known.update(e["entity"] for e in work.inputs[0]["due_events"])
        return ModelResponse(parts=[ToolCallPart("read_records", args) for args in (
            {"kind": "historical_event"}, {"key": sorted(known)}, {"key": sorted(dated.keys() - known)})])

    work.reply = reply
    player.steps["work"] = work.model()
    player.steps["matters"] = matters()
    assert player.press()["failure"] is None
    # Some of the others have reached their month and lack only the rest of their conditions.
    assert len(known) > 1 and {dated[event] <= now for event in dated.keys() - known} == {True, False}
    listed, read_in_full, unseen = read
    assert {e["key"] for e in listed["catalogue"]} == {e["key"] for e in read_in_full["entities"]} == known
    assert unseen == {"status": "not_found"}
    assert {e["key"] for e in court.read.query("open", "historical_event")["catalogue"]} == known


def authored(court: Court, key: str, **terms: Any) -> None:
    """An event of the test's own, open from the month the first press brings."""
    court.record(("historical_event", key), [("changed", {})], {
        "trigger_year": NOVEMBER["year"], "trigger_month": NOVEMBER["month"], "open_window": True, "trigger_gate": {}, "summary": key, **terms})


def test_the_engine_brings_about_its_own_events_once(player, court: Court):
    def books():
        rows = {(row.kind, row.key): row.data for row in player.client.app.state.web.game.court.read.entities("audit")}
        shanxi, garrison = rows["region", "山西"], rows["army", "京营"]
        return ({key: rows["historical_event", key].get("terminal_state") for key in plagues}, (shanxi["population"], shanxi["unrest"]),
                tuple(garrison[field] for field in ("manpower", "actual_manpower", "morale")))

    court.record(("region", "山西"), [("changed", {})], {"population": 900_000, "unrest": 50})
    court.record(("army", "京营"), [("changed", {})], {"manpower": 60_000, "actual_manpower": 40_000, "morale": 6})
    plagues = {"晋疫": {"trigger_gate": {"region.山西.unrest": [">=", 50]}}, "又疫": {},
               "未成之疫": {"trigger_gate": {"region.山西.unrest": ["<", 50]}},
               "来年之疫": {"trigger_year": NOVEMBER["year"] + 1}}
    for key, terms in plagues.items():
        authored(court, key, auto_trigger=True, effect_on_trigger={
            "region.山西": {"population": ["+", -70_000], "unrest": ["+", 3]},
            "army.京营": {"actual_manpower": ["*", .5], "morale": ["+", -4]}}, **terms)
    # Two in one month both strike. The dead stay on the pay roster, and nothing falls below nothing.
    struck = ({"晋疫": "已发", "又疫": "已发", "未成之疫": None, "来年之疫": None}, (760_000, 56), (60_000, 10_000, 0))
    # The month breaks off between the plague and the world's own call.
    player.steps["work"] = lost_once(works().model())
    assert player.press()["failure"] is not None
    assert books() == struck
    player.reopen()
    player.client.app.state.web.game.court.record(("army", "蓟镇兵"), [("changed", {"date": NOVEMBER})], {"supply": 33})
    work = works()
    player.steps["work"], player.steps["matters"] = work.model(), matters()
    assert player.act("retry") == 204 and player.settle()["failure"] is None
    given, = work.inputs
    linked = {e["key"]: e for e in given["linked"]["state"]}
    assert linked["晋疫"]["data"]["terminal_state"] == "已发"
    assert linked["山西"]["data"]["population"] == 760_000
    # Of all the month changed, only what was struck.
    assert {key for key, e in linked.items() if e["kind"] in ("region", "army", "account")} == {"山西", "京营"}
    assert "晋疫" in {told["text"] for told in linked["山西"]["recent"]}
    assert not plagues.keys() & {e["entity"] for e in given.get("due_events", [])}
    assert not plagues.keys() & press(player)[0]
    assert books() == struck


def test_an_event_past_its_last_year_no_longer_happens(player, court: Court):
    last = NOVEMBER["year"]
    lasting = {"open_window": None, "trigger_end_year": last}
    authored(court, "旧议", **lasting)
    authored(court, "常议")
    for key in ("迟疫", "常疫"):
        authored(court, key, auto_trigger=True, effect_on_trigger={}, trigger_year=last + 1, trigger_month=1,
                 **(lasting if key == "迟疫" else {}))
    for year, month, offered in ((last, 11, {"旧议", "常议"}), (last, 12, {"旧议", "常议"}), (last + 1, 1, {"常议"})):
        assert press(player)[0] & {"旧议", "常议"} == offered, (year, month)
    states = {row.key: row.data.get("terminal_state") for row in court.read.entities(
        "audit", kind="historical_event", key=["旧议", "常议", "迟疫", "常疫"])}
    # Nothing is written of what has lapsed.
    assert states == {"旧议": None, "常议": None, "迟疫": None, "常疫": "已发"}


@pytest.mark.parametrize("ending", ["已发", "避过"])
def test_a_rising_founds_its_own_force_and_opens_what_follows(player, court: Court, ending):
    """No force stands before its rising; the declaration that settles the rising founds it, or nothing does."""
    court.record(("person", "周阿大"), [("created", {})], {"name": "周阿大", "status": "active", "power_id": "大明"})
    authored(court, "阿大起事", trigger_gate={"person.周阿大.power_id": ["==", "大明"]})
    authored(court, "阿大出关", trigger_gate={"person.周阿大.power_id": ["!=", "大明"], "person.周阿大.status": ["==", "active"]})
    rises = ending == "已发"
    risen = [fact("power", "阿大股", create=True, leader="周阿大", military_strength=12),
             fact("person", "周阿大", power_id="阿大股")] if rises else []
    offered, _ = press(player, fact("historical_event", "阿大起事", terminal_state=ending), *risen)
    assert "阿大起事" in offered and "阿大出关" not in offered
    forces = [force.data for force in court.read.entities("audit", kind="power", key="阿大股")]
    assert [(force["leader"], force["military_strength"]) for force in forces] == [("周阿大", 12)] * rises
    person, = court.read.entities("audit", kind="person", key="周阿大")
    assert person.data["power_id"] == ("阿大股" if rises else "大明")
    offered, linked = press(player, *[fact("person", "周阿大", status="伏诛")] * rises)
    assert "阿大起事" not in offered and ("阿大出关" in offered) == ("周阿大" in linked) == rises
    # His force outlives him, but what turns on him does not.
    assert "阿大出关" not in press(player)[0]


@pytest.fixture
def commander(court: Court):
    court.record(court.read.calendar().id, [("changed", {})], {"year": 1629, "month": 10})
    seat = next(s for s in court.read.entities("audit", kind="incumbency") if s.data["office"] == "兵部尚书")
    court.record(seat.id, [("changed", {})], {"holders": ["袁崇焕"]})
    return court


@pytest.mark.parametrize("change", [{"loyalty": 70}, {"loyalty": 65}, {"location": "京师"},
                                    {"transit_to": "京师", "arrival_date": {"year": 1630, "month": 1, "day": 1}}])
def test_mao_gate(player, commander, change):
    commander.record(("person", "毛文龙"), [("changed", {})], change)
    assert MAO not in press(player)[0]


@pytest.mark.parametrize("first", [JISI, MAO])
def test_world_event_chain(player, commander, first, monkeypatch):
    def outcome(event):
        return fact("historical_event", event, terminal_state="已发", terminal_reason="援军夜至，退兵河西")

    def read(event):
        row, = commander.read.entities("audit", kind="historical_event", key=event)
        return row.data

    other = MAO if first == JISI else JISI
    offered, _ = press(player, outcome(first), fact("army", "蓟镇兵", morale=27))
    assert {MAO, JISI} <= offered and YUAN not in offered
    assert read(first)["terminal_state"] == "已发"
    assert "terminal_state" not in read(other) and "terminal_reason" not in read(other)
    army, = commander.read.entities("audit", kind="army", key="蓟镇兵")
    assert army.data["morale"] == 27
    offered, _ = press(player, outcome(other), fact("affair", "蓟镇查饷", create=True, status="在办"))
    assert other in offered and not {first, YUAN} & offered
    affair, = commander.read.entities("audit", kind="affair", key="蓟镇查饷")
    commander.record(army.id, [("changed", {"origin_ref": str(affair.id)})], {"morale": 30})

    # The scheduler normally separates world work. Move the open affair into that call.
    joint = {}

    def defer_affair(court, tasks):
        task, = tasks
        joint[task.entity.id] = task
        return [], []

    monkeypatch.setattr("ming.month.partition_fronts", defer_affair)
    monkeypatch.setattr("ming.month.world_front", lambda calendar: world_front(calendar) | joint)
    offered, linked = press(player)
    assert YUAN in offered and not {MAO, JISI} & offered
    assert {"蓟镇兵", "毛文龙"} <= linked.keys()
    assert linked[JISI]["terminal_reason"] == "援军夜至，退兵河西"
    assert linked["毛文龙"].get("status", "active") == "active"


def test_avoided_prerequisite(player, commander):
    press(player, fact("historical_event", JISI, terminal_state="避过"),
          fact("historical_event", MAO, terminal_state="已发"))
    assert not {MAO, JISI, YUAN} & press(player)[0]
    event, = commander.read.entities("audit", kind="historical_event", key=YUAN)
    assert "terminal_state" not in event.data


def test_impeachment_and_return_follow_current_office(player, court: Court):
    first, second = [s for s in court.read.entities("audit", kind="incumbency") if "魏忠贤" in s.data["holders"]]
    court.record(first.id, [("changed", {})], {"holders": []})
    assert press(player)[0] == {"钱嘉征疏劾魏忠贤十大罪"}
    court.record(second.id, [("changed", {})], {"holders": []})
    assert not press(player)[0]
    assert press(player)[0] == {"改元之诏", "抄没魏党家产与东林请复"}
    court.record(first.id, [("changed", {})], {"acting": ["魏忠贤"]})
    assert press(player)[0] == {"改元之诏", "钱嘉征疏劾魏忠贤十大罪", "阉党把持会推与厂卫掣肘"}
    court.record(("person", "魏忠贤"), [("changed", {})], {"status": "身故"})
    assert press(player)[0] == {"改元之诏"}


def test_stipend_protest_threshold_and_policy(player, court: Court):
    court.record(court.read.calendar().id, [("changed", {})], {"year": 1627, "month": 12})
    court.record(("fiscal", "宗室禄米_base"), [("changed", {})], {"payment_policy": {"factor": 0.5, "until": JANUARY}})
    protest = "削宗禄引藩王抗疏"
    assert protest in press(player)[0]
    assert protest not in press(player)[0]
    for rate in (50, 49):
        court.record(("fiscal", "宗室禄米_rate"), [("changed", {})], {"value": rate})
        assert (protest in press(player)[0]) == (rate == 49)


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


@pytest.mark.parametrize("opening_db", [1631], indirect=True)
def test_unproposed_levy_remains_an_offer(opening_db: Path, player: Player):
    for month in (1, 2):
        offered, linked = press(player)
        assert player.state["date"] == {"id": "world", "year": 1631, "month": month}
        assert "辽饷升至一分二厘" in offered
        assert linked["辽饷_rate"]["value"] == 100


def test_levies_follow_current_rates(player: Player, court: Court):
    court.record(court.read.calendar().id, [("changed", {})], {"year": 1639, "month": 12})
    offered, _ = press(player)
    assert {"剿饷开征", "练饷开征"} <= offered and "剿饷议停" not in offered
    for name, rate in [("辽饷", 133.33), ("剿饷", 0.5), ("练饷", 50)]:
        court.record(("fiscal", f"{name}_rate"), [("changed", {})], {"value": rate})
    offered, _ = press(player)
    assert "剿饷议停" in offered
    assert not {"辽饷升至一分二厘", "剿饷开征", "练饷开征"} & offered
