"""The next desk distinguishes an actual admission from merely opening court."""

import json

import pytest
from pydantic_ai.messages import ModelResponse, ToolCallPart

from tests.desk_models import decree, pin, pin_store, request, returns, works, worlds
from tests.test_court import fact, replaying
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


DUE, MENDING, LOSS = "官俸_base", "工程_base", "central_taicang_human_loss_rate"


def play_secret_order(player, steps):
    """A month of a secret order that touches an army, a province and an outlay, raises a corps of its own and gives away a seat."""
    pin(player.client.app.state.web.game.court, "person", 徐光启={"location": "京师", "status": "active"})
    words = {"暗中换将", "夜掘河堤", "密练新营", "3.1416", "刑部左侍郎"}
    player.night(decree("密遣人往关宁、陕西。", handler="王承恩"))
    steps["work"] = works(({"secret": True}, {"facts": [
        fact("army", ARMY, status="暗中换将"), fact("region", "陕西", human_disaster="夜掘河堤"), fact("fiscal", MENDING, value=3.1416),
        fact("army", "密练新营", create=True, name="密练新营", owner_power="大明", manpower=3000),
        fact("incumbency", "刑部左侍郎", holders=["徐光启"]),
    ]})).model()
    assert player.press()["failure"] is None
    ledger = json.dumps([e.data for kind in ("army", "region", "fiscal", "incumbency")
                         for e in player.client.app.state.web.game.court.read.entities("audit", kind=kind)], ensure_ascii=False)
    assert not [word for word in words if word not in ledger]
    return words


@pytest.mark.parametrize("signer, other, books", [
    ("郭允厚", "崔呈秀", ("region", "army", "fiscal", "account")), ("段国璋", "郭允厚", ("region", "army", "fiscal", "account")),
    ("崔呈秀", "郭允厚", ("army",)), ("许誉卿", "郭允厚", ("army",)),
    ("张文郁", "郭允厚", ("building",)), ("郭兴言", "郭允厚", ("building",)), ("来宗道", "郭允厚", ()),
])
def test_review_reads_as_its_signer_alone(player, steps, signer, other, books):
    """The ministries of revenue, war and works open their own books, and so does the 科 over each; rites has none of these.

    Of the armies it pays, revenue reads the pay alone. Nobody finds a seat given in secret, on the bench or elsewhere."""
    court = player.client.app.state.web.game.court
    done_in_secret = play_secret_order(player, steps)
    player.night(decree("清丈陕西，核关宁兵额。", people=["郭允厚"]))
    player.settle()
    figures = {"region": ("registered_land", 4321.25), "army": ("manpower", 70_123), "fiscal": ("value", 12.75),
               "building": ("maintenance", 2.25), "account": ("taels", 7_654_321)}
    pin(court, "region", 陕西={
        "registered_land": 4321.25, "hidden_land": 1234.56, "embezzlement_rate": 0.2718, "transit_loss_rate": 0.1414,
        "on_restore": {"fiscal": {"corruption": 30}},
    })
    pin_store(court, "陕西", C_中饱=3.2178)
    pin(court, "army", **{ARMY: {"manpower": 70_123, "actual_manpower": 61_237}})
    pin(court, "building", 崇文门钞关={"maintenance": 2.25, "risk": 77})
    pin(court, "fiscal", **{DUE: {"value": 12.75, "account": "国库"}, MENDING: {"account": "国库"}})
    pin(court, "account", 国库={"taels": 7_654_321, "known_to": []})
    pin(court, "person", **{other: {"taels": 876_543}})
    sent = []

    def look():
        return [ToolCallPart("read_records", {"kind": kind, "key": key}) for kind, key in (
            ("region", "陕西"), ("army", ARMY), ("fiscal", DUE), ("building", "崇文门钞关"), ("account", "国库"), ("person", other), ("army", None),
            ("fiscal", MENDING), ("fiscal", LOSS), ("army", "关宁军"))]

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
    assert not [hidden for hidden in (
        "hidden_land", "1234.56", "隐田", "C_中饱", "3.2178", "中饱率", "漂没率", "0.2718", "0.1414", "corruption",
        "actual_manpower", ": 61237", "876543", LOSS, '"risk"', *done_in_secret,
    ) if hidden in material]
    *shut, vault, colleague = returns(sent)[:6]
    seat, *after, refusal = returns(sent)[10:]
    assert [*shut, after[8]] == [{"status": "not_found"}] * 5
    assert ("entities" in after[7]) == ("fiscal" in books)
    # A name half right finds its proper one in the reader's own books.
    assert after[9].get("names_and_aliases", {}) == ({"army": {ARMY: []}} if "army" in books else {})
    assert ("station" in after[1].get("entities", [{"data": {}}])[0]["data"]) == (books == ("army",))
    assert {*books} <= {row["kind"] for row in seat["catalogue"]["catalogue"]}
    assert (ARMY in {row["key"] for row in after[6].get("catalogue", ())}) == ("army" in books)
    assert vault["entities"][0]["data"] == {"name": "国库"}
    seen = {kind: page["entities"][0]["data"].get(figures[kind][0]) if "entities" in page else None
            for kind, page in zip(figures, after[:5], strict=True)}
    assert seen == {kind: figure if kind in books else None for kind, (_, figure) in figures.items()}
    assert after[5] == colleague and "dossier" not in colleague["entities"][0]["data"]
    assert [(s["key"], "dossier" in s["data"]) for s in seat["speakers"]] == [(signer, True)]
    assert [(row["key"], "dossier" in row["data"]) for row in seat["context"]["linked"]["state"]] == [("郭允厚", signer == "郭允厚")]
    assert list(refusal) == ["refused"]
    verdict, = court.read.facts("audit", kind="deliberation")
    assert verdict.detail["signer"] == signer


def test_hall_reads_the_books_of_the_ministers_standing_in_it(player, steps):
    """王承恩 alone opens no books; each man brings in those of the seat he holds or acts in, and takes them out with him."""
    court, lost, serf = player.client.app.state.web.game.court, "山东", "东江镇"
    pin(court, "region", 陕西={"registered_land": 4321.25, "hidden_land": 1234.56}, **{lost: {"controlled_by": "后金"}})
    pin(court, "army", **{ARMY: {"manpower": 70_123, "actual_manpower": 61_237}, serf: {"owner_power": "后金"}})
    # Commanding in 浙江 and governing one corner of 陕西, he reads neither province's.
    pin(court, "incumbency", **{json.dumps(seat, ensure_ascii=False): roles for seat, roles in (
        (["兵部尚书", ""], {"holders": [], "acting": ["崔呈秀"]}), (["总兵官", "浙江"], {"holders": ["崔呈秀"]}), (["巡抚", "延绥"], {"holders": ["崔呈秀"]}))})
    pin(court, "person", 张延登={"location": "京师"})
    look = [ToolCallPart("read_records", {"kind": kind, "key": key}) for kind, key in (
        ("region", "陕西"), ("region", "浙江"), ("region", lost), ("army", ARMY), ("army", serf))]
    sent = []
    scene = [look, *(step for add, remove in (("郭允厚", []), ("崔呈秀", ["郭允厚"]), ("张延登", ["崔呈秀"])) for step in (
        [ToolCallPart("set_hall", {"add": [add], "remove": remove})], look))]

    def play(messages):
        sent[:] = messages
        played = sum(isinstance(m, ModelResponse) for m in messages)
        return ModelResponse(parts=scene[played]) if played < len(scene) else "【张延登】臣在。"

    steps["scene"] = replaying(play)
    assert player.act("open") == 204
    assert player.act("say", words="先宣户部，再宣兵部、浙抚。") == 204
    player.settle()
    pages = [page["entities"][0]["data"] if "entities" in page else None for page in returns(sent) if "ok" not in page]
    alone, revenue, war, governor = (pages[i:i + 5] for i in range(0, 20, 5))
    assert [[page is not None for page in seen] for seen in (alone, revenue, war, governor)] == [
        [False] * 5, [True, True, False, True, False], [False, False, False, True, False], [False, True, False, False, False]]
    assert revenue[0]["registered_land"] == 4321.25 and revenue[3]["manpower"] == war[3]["manpower"] == 70_123
    assert "hidden_land" not in revenue[0] and not {"actual_manpower", "loyalty"} & war[3].keys()
    assert "station" in war[3] and "station" not in revenue[3]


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
