"""The next desk distinguishes an actual admission from merely opening court."""

import asyncio
import json
import sqlite3
from contextlib import closing
from uuid import uuid4

import pytest
from pydantic_ai.messages import ModelResponse, ToolCallPart

from ming.middle.night import NightSetting, NightView, TurnView
from ming.middle.view import Officials
from ming.month_steps.deliberation import origin_turn
from ming.month_steps.desk import Desk
from tests.desk_models import decree, echoed, matter, matters, pin, pin_store, request, returns, works, worlds
from tests.recorded import RECORDED_REPLIES
from tests.test_court import fact, replaying
from tests.test_desk import ACCEPTED, kinds, player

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


def test_public_headlines_and_real_visitors(player, steps):
    court = player.client.app.state.web.game.court
    for name in ("田尔耕", "许显纯"):
        court.record(("person", name), [("changed", {})], {"status": "jailed", "waiting_audience": True})
    brief = {
        "echoes": [],
        "waiting": "郭允厚候见，禀田尔耕、许显纯狱事。",
        "waiting_people": ["郭允厚", "田尔耕", "许显纯"],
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


def test_whisper_goes_by_the_books_and_stays_between_the_two(player, steps):
    court = player.client.app.state.web.game.court
    pin_store(court, "陕西", C_中饱=731.17)
    pin(court, "region", 陕西={"hidden_land": 1877.3})
    pin(court, "army", 陕西边军={"actual_manpower": 31_719, "arrears": 60})
    pin(court, "fiscal", 延绥年例_base={"payment_policy": {"defer": 0.5}}, 官俸_base={"payment_policy": {"defer": 0.5}})
    world, heard, line = worlds(("延绥点卯缺员。", {})), [], "皇爷，可问郭允厚，边军实领了多少。"
    steps["work"] = works(({"kind": "夜旨"}, {"facts": [
        fact("region", "陕西", "驿路报通。", unrest=41), fact("army", "陕西边军", "点卯已毕。", morale=49)]})).model()
    asks = {"region": "陕西", "army": "陕西边军", "person": "郭允厚"}

    def murmur(messages):
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart("read_records", {"kind": kind, "key": key}) for kind, key in asks.items()])
        heard.append((request(messages), returns(messages)))
        return [json.dumps({"whisper": f" {line} "}), '{"whisper": ""}'][len(heard) - 1]

    steps["world"], steps["whisper"] = world.model(), replaying(murmur)
    player.night(decree("着延绥点卯。"))
    opened = player.press()
    # The world goes by the true ledger: what was embezzled, the land off the books, the men really there.
    seen = {row["key"]: row["data"] for row in world.inputs[0]["linked"]["state"]}
    pressure = world.inputs[0]["fiscal_pressure"]
    hidden = {"embezzled_wan": {r["region"]: r["embezzled_wan"] for r in pressure["provincial_fiscal"]}["陕西"], "hidden_land": seen["陕西"]["hidden_land"],
              "actual_manpower": seen["陕西边军"]["actual_manpower"]}
    assert all(hidden.values())
    given, looked = heard[0]
    told = json.dumps([given, looked], ensure_ascii=False)
    assert not [name for name, figure in hidden.items() if name in told or str(figure) in told] and "中饱" not in told
    # He reads the emperor's treasury page, the month's news and what the whole court knows of a man.
    assert (given["context"]["books"], given["context"]["treasury"]) == (opened["treasury_detail"], opened["treasury"])
    # And what each garrison was short, what each army and the officials are owed and what was cut, as the ministry has it.
    short = {k: row for k, row in pressure["last_month_payments_wan"].items() if k != "军饷"}
    assert (given["context"]["short_last_month"], given["context"]["army_arrears"]) == (short, pressure["army_arrears"])
    assert all(pressure[k] and given["context"][k] == pressure[k] for k in ("official_salary_arrears", "fiscal_cuts"))
    assert "延绥年例_base" in short and "陕西边军" in {row["army"] for row in pressure["army_arrears"]}
    assert "延绥点卯缺员。" in given["context"]["papers"]
    assert [r.get("status") for r in looked] == ["not_found", "not_found", None]
    man = looked[2]["entities"][0]["data"]
    assert {type(man[trait]) for trait in ("faction", "style", "loyalty", "ability", "integrity")} == {str}
    assert not {"taels", "seed_guilt", "dossier"} & man.keys()
    assert (opened["desk"]["whisper"], opened["desk"]["filled"]) == (line, True)
    for identity in ("open", "public", Officials(people=["毕自严"]), "emperor", "audit"):
        whispers = court.read.facts(identity, kind="desk", detail={"section": "whisper"})
        assert [(f.detail["line"], f.detail.get("audience")) for f in whispers] == (
            [(line, "personal")] if identity in ("emperor", "audit") else []), identity
    assert player.reopen()["desk"] == opened["desk"]
    player.answer()
    assert player.press()["desk"]["whisper"] is None
    assert [h["context"]["previous_whispers"] for h, _ in heard] == [[], [line]]


def test_whisper_knows_what_a_secret_errand_draws_and_not_what_it_found(player, steps):
    court, murmured, looked = player.client.app.state.web.game.court, [], []

    def murmur(messages):
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart("read_records", {"kind": kind, "key": key}) for kind, key in (
                ("affair", "暗查魏宅"), ("person", "魏忠贤"), ("account", "内库"))])
        murmured.append(request(messages))
        looked.extend(returns(messages))
        return RECORDED_REPLIES["whisper"]

    async def world(messages):
        # Written only once the handler's petition is in, so that the whisper comes after it.
        while any(m.missing for m in Desk.current(court.read).matters.values()):
            await asyncio.sleep(0)
        return echoed(request(messages))

    steps["whisper"], steps["world"] = replaying(murmur), replaying(world)
    steps["petition"] = replaying(lambda _: json.dumps({"text": "臣密陈：请即锁拿。", "options": [{"title": "准行", "note": "照办。"}]}))
    steps["work"] = works(({"secret": True, "kind": "夜旨"}, {"ask": "请旨拿问魏良卿", "facts": [
        fact("affair", "暗查魏宅", "田宅寄名三处。", True, monthly_funding={"amount": 10_000, "account": "内库"}),
        fact("person", "魏忠贤", "", style="暗结外镇")]})).model()
    player.night(decree("暗查魏忠贤产业。", handler="李若琏"))
    asked, = [m for m in player.press()["desk"]["matters"] if m["secret"]]
    assert (asked["title"], asked["petitions"][0]["text"]) == ("请旨拿问魏良卿", "臣密陈：请即锁拿。")
    # The close after the order's own month is the first to pay it by name.
    player.answer()
    player.press()
    player.answer()
    state = player.press()
    assert state["treasury_detail"]["内库"]["expense"]["暗查魏宅"] == 1
    context = murmured[-1]["context"]
    assert (context["books"], context["treasury"]) == (state["treasury_detail"], state["treasury"])
    assert looked[-1]["entities"][0]["data"]["taels"] == state["treasury"]["内库"]
    told = json.dumps([murmured, looked], ensure_ascii=False)
    assert len(murmured) == 3 and not [word for word in ("田宅寄名三处", "请旨拿问魏良卿", "请即锁拿", "暗结外镇") if word in told]


@pytest.mark.parametrize("case", [
    (RuntimeError("host lost"), "unhandled"), ('{"whisper": "皇爷早歇。"}', "desk"), ('{"whisper": ""}', None),
], ids=["failed", "written", "silent"])
def test_a_month_taken_up_again_does_not_ask_for_the_whisper_twice(player, steps, game_db, audit, case):
    murmur, kept = case
    steps["matters"] = matters(matter("关宁欠饷", ["毕自严"], ("army", "陕西边军")), months=1)
    petitions, asked = iter([RuntimeError("host lost"), RECORDED_REPLIES["petition"]]), []
    steps["petition"] = replaying(lambda _: next(petitions))
    steps["whisper"] = replaying(lambda m: asked.append(request(m)["today"]) or murmur)
    # The petition alone stops the month.
    assert player.press()["failure"] is not None
    player.reopen()
    assert player.act("retry") == 204
    state = player.settle()
    assert (state["failure"], state["desk"]["filled"], len(asked)) == (None, True, 1)
    about = [(f["kind"], f["detail"]["date"]) for f in kinds(audit(game_db), "desk", "unhandled") if f["detail"].get("section") == "whisper"]
    assert about == ([(kept, state["date"])] if kept else [])
    assert [f["detail"]["result"]["failure_point"] for f in kinds(audit(game_db), "refused")] == (
        ["RuntimeError('host lost')"] if kept == "unhandled" else [])
    assert state["desk"]["whisper"] == ("皇爷早歇。" if kept == "desk" else None)


def test_nobody_waits_for_the_whisper(player, steps, game_db, audit):
    game, asked = player.client.app.state.web.game, []
    closing_again, released = asyncio.Event(), asyncio.Event()

    async def murmur(messages):
        asked.append(request(messages)["today"])
        line, wait = f"皇爷，第{len(asked)}句。", (closing_again, released)[len(asked) - 1]
        await wait.wait()
        return json.dumps({"whisper": line})

    async def work(messages):
        # The first month's word lands while the second month's orders are being carried out.
        closing_again.set()
        while not game.court.read.facts("audit", kind="desk", date=first["date"], detail={"section": "whisper"}):
            await asyncio.sleep(0)
        return done.reply(messages, None)

    async def month_done():
        while game.busy():
            await asyncio.sleep(0)

    steps["whisper"] = replaying(murmur)
    try:
        assert player.act("month") == 204
        player.client.portal.call(month_done)
        first = player.state
        assert (first["running"], first["desk"]["filled"], first["desk"]["whisper"]) == (False, True, None)
        # The save as it stands if the program dies here.
        cut = game_db.with_name("cut.sqlite")
        with closing(sqlite3.connect(game_db)) as source, closing(sqlite3.connect(cut)) as target:
            source.backup(target)
        # An audience and the next month open all the same; the late word keeps its own month, off the new desk.
        player.night(decree("着延绥点卯。"))
        player.answer()
        done, steps["work"] = works(({"kind": "夜旨"}, {"facts": [fact("army", "陕西边军", "点卯已毕。", morale=49)]})), replaying(work)
        player.client.app.state.web.listeners.add(shown := asyncio.Queue())
        assert player.act("month") == 204
        player.client.portal.call(month_done)
    finally:
        for late in (closing_again, released):
            player.client.portal.call(late.set)
    second = player.settle()
    assert (second["failure"], second["desk"]["whisper"], len(asked)) == (None, "皇爷，第2句。", 2)
    frames = [shown.get_nowait() for _ in range(shown.qsize())]
    # The word reaches the page as it is written.
    assert [f["data"]["whisper"] for f in frames if f["event"] == "desk"][-1] == second["desk"]["whisper"]
    assert {json.dumps(f["data"]["date"]) for f in frames if f["event"] == "desk"} == {json.dumps(second["date"])}
    assert [f.detail["text"] for f in game.court.read.facts("audit", kind="changed", date=second["date"]) if f.detail["text"]] == ["点卯已毕。"]
    assert {f["detail"]["line"]: f["detail"]["date"] for f in kinds(audit(game_db), "desk") if f["detail"]["section"] == "whisper"} == {
        "皇爷，第1句。": first["date"], "皇爷，第2句。": second["date"]}
    assert player.act("load", save=cut.name) == 200
    reopened = player.settle()
    assert (reopened["desk"], reopened["failure"], reopened["running"], len(asked)) == (first["desk"], None, False, 2)


def test_origin_turn_only_shares_public_scene_with_outer_court():
    turn = TurnView(
        id="1", emperor_words="就这样颁。", hall=("郭允厚",),
        scene="【旁白】夜深。\n【王承恩·低语】爷，且慢。\n\n账有疑处。\n【大臣】臣遵旨。",
        context_label="密奏", context_excerpt="另有私账。",
    )
    night = NightView(id=uuid4(), closed=True, hall=turn.hall, date={}, turns=(turn,),
                      setting=NightSetting(time_of_day="戌时", location="乾清宫"))
    assert origin_turn(night, 1) == {
        "emperor_words": turn.emperor_words, "hall": turn.hall, "scene": "【旁白】夜深。\n【大臣】臣遵旨。",
    }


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
    assert calls[0]["origin_turn"]["emperor_words"] == "就这样颁。"
    bench = calls[0]["bench"]
    assert bench["holders"]["户部尚书"] == ["郭允厚"] and "四川巡按御史" not in bench["holders"]
    assert all("黄立极" not in names for role in bench.values() for names in role.values())
    verdict, = court.read.facts("audit", kind="deliberation")
    assert verdict.detail["signer"] == "郭允厚"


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
