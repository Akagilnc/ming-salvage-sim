"""Medium: what one month puts on the emperor's desk, from a press to the next, through HTTP actions."""

import asyncio
import json
import sqlite3
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.function import DeltaToolCall, FunctionModel

from ming.middle.opening import CONTENT
from ming.middle.view import Officials
from ming.middle.watch import touch
from ming.month_steps.petitions import DELIBERATION_OPTIONS, RETURNED
from tests.desk_models import ToolScript, choose_all, decree, matter, matters, request, returns, works, worlds
from tests.recorded import RECORDED, RECORDED_REPLIES
from tests.test_court import fact, reopening, replaying

ACCEPTED = (RECORDED / "deliberation.txt").read_text()
REJECTED = (RECORDED / "deliberation_rejected.txt").read_text()
ARMY = "关宁军 / 宁锦防线"


def pay(taels: int, **decree) -> dict:
    """The treasury pays this much into the privy purse."""
    return {"facts": [{"entity_type": "account", "entity": "国库", "create": False, "text": "", **decree, "changes": [
        {"field": "taels", "value": -taels, "counterpart": {"entity_type": "account", "entity": "内库"}}]}]}


class Player:
    def __init__(self, open_client, save: Path, steps) -> None:
        self.open_client, self.save, self.steps = open_client, save, steps
        self.reopen()

    def reopen(self) -> dict:
        self.client = self.open_client()
        self.act("load", save=self.save.name)
        return self.settle()

    def act(self, action: str, **payload) -> int:
        return self.client.post("/actions", json={"action": action, **payload}).status_code

    def settle(self) -> dict:
        """Everything in flight, background included, has come to rest."""
        self.client.portal.call(self.client.app.state.web.game.drain)
        return self.state

    @property
    def state(self) -> dict:
        return self.client.get("/state").json()["game"]

    @property
    def desk(self) -> dict:
        return self.state["desk"]

    def press(self) -> dict:
        assert self.act("month") == 204
        return self.settle()

    def night(self, *decrees: dict, facts=()) -> None:
        self.steps["NightDeclaration"] = replaying([
            json.dumps({"facts": list(facts), "decrees": list(decrees)}, ensure_ascii=False)])
        assert self.act("open") == 204
        if decrees:
            assert self.act("say", words="就这样颁。") == 204
        assert self.act("dismiss") == 204

    def answer(self, option: int = 0) -> None:
        choose_all(self.client, option)


@pytest.fixture
def player(game_db, steps):
    with reopening(game_db.parent) as open_client:
        yield Player(open_client, game_db, steps)


def worked(script: ToolScript) -> list[tuple[str, str | None]]:
    """What each call began with: its kind and, for a ruling, whose petition was answered."""
    return [(given["items"][0]["kind"], next((p["signer"] for p in given["items"][0].get("petitions", ())), None))
            for given in script.inputs if given["items"][0]["kind"] != "旧旨"]


def pause_work(steps, script, call):
    """Let the player act between a work request and its first declaration."""
    started, resume = asyncio.Event(), asyncio.Event()

    async def reply(messages):
        response = script.reply(messages, None)
        if len(script.inputs) == call:
            started.set()
            await resume.wait()
        return response

    steps["work"] = replaying(reply) if call else script.model()
    return started, resume


def answering(seen: list[dict], tools: list | None = None) -> FunctionModel:
    """The calls that write the answers, each keeping what it was given."""
    return replaying(lambda messages: seen.append(request(messages)) or RECORDED_REPLIES["echo"], toolsets=tools)


def kinds(ledger: dict, *wanted: str) -> list[dict]:
    return [f for f in ledger["facts"] if f["kind"] in wanted]


def stock(ledger: dict, key: str = "内库") -> float:
    return next(e["data"]["taels"] for e in ledger["entities"] if (e["kind"], e["key"]) == ("account", key))


def test_a_ruling_waits_for_every_petition_then_comes_back_as_an_answer(player, steps, game_db, audit):
    steps["matters"] = matters(matter("关宁欠饷", ["毕自严", "崔呈秀"], ("army", ARMY)), months=1)
    voices = []
    steps["petition"] = replaying(lambda messages: voices.append(request(messages)) or json.dumps(
        {"text": "臣谨奏。", "options": [{"title": "拨银", "note": "由户部办。"}, {"title": "缓议", "note": "下月再议。"}]}))
    work = works(("御批", pay(300000)))
    steps["work"] = work.model()
    world = worlds(("沈阳有调马的动静。", {}))
    steps["world"] = world.model()
    opened = player.press()
    assert (opened["face"], opened["failure"], opened["date"]["month"]) == ("month", None, 11)
    desk = opened["desk"]
    assert desk["rumour"] and [len(desk[k]) for k in ("echoes", "world", "waiting", "matters")] == [0, 1, 1, 1]
    # Each petitioner speaks for himself alone.
    assert {given["speakers"][0]["key"] for given in voices} == {"毕自严", "崔呈秀"}
    assert all(len(given["speakers"]) == 1 for given in voices)
    # An unanswered petition keeps the emperor at his desk, after a restart as well.
    for _ in range(2):
        before = audit(game_db)
        assert [player.act("open"), player.act("month")] == [409, 409]
        assert audit(game_db) == before
        assert player.reopen()["desk"] == desk
    first, second = desk["matters"][0]["petitions"]
    assert player.act("choose", petition=first["id"], option=0) == 204
    assert not player.desk["matters"][0]["ruled"]
    assert not kinds(audit(game_db), "ruled")
    # A petition is answered once.
    assert [player.act("choose", petition=first["id"], option=option) for option in (1, 0)] == [409, 409]
    assert player.act("choose", petition=second["id"], option=2) == 204
    prepared = player.settle()
    assert (prepared["face"], prepared["petitions"]) == ("desk", [])
    assert work.inputs[-1]["items"][0]["petitions"] == [
        {"signer": "毕自严", "text": "臣谨奏。", "answer": {"title": "拨银", "note": "由户部办。"}},
        {"signer": "崔呈秀", "text": "臣谨奏。", "answer": RETURNED.model_dump()},
    ]
    # What is ready before the press is nowhere in the emperor's ledger.
    assert stock(audit(game_db)) == 7657600 and prepared["desk"]["echoes"] == []
    answered = player.press()
    ledger = audit(game_db)
    ruling = kinds(ledger, "ruled")[0]["entity_id"]
    assert [e["decree_id"] for e in answered["desk"]["echoes"]] == [ruling]
    assert answered["desk"]["echoes"][0]["title"] == "关宁欠饷"
    assert worked(work) == [("御批", "毕自严")]
    assert [f["detail"]["actual"] for f in kinds(ledger, "received")] == [300000]
    # The news starts from how the month's work left whatever it touched.
    assert {"国库", "内库"} <= {row["key"] for row in world.inputs[-1]["linked"]["state"]}
    # The returned one is redrafted by the same man, told which paper of his came back.
    assert [(m["title"], m["signers"], [p["revision_of"] for p in m["petitions"]]) for m in answered["desk"]["matters"]] == [
        ("关宁欠饷", [second["signer"]], [second["id"]])]
    assert audit(game_db, replay=True) == ledger


@pytest.fixture
def sides(tmp_path, monkeypatch):
    """Where the copies the month is worked on are kept."""
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    return lambda: len(list(tmp_path.glob("ming-side-*/*.sqlite")))


@pytest.mark.parametrize("game_db", ["opening_desk"], indirect=True)
def test_the_opening_desk_is_ruled_and_worked_like_any_other(player, steps, game_db, audit):
    authored = json.loads((CONTENT / "opening.json").read_text())["matters"]
    # The second cannot be done; the third fills more than an answer is ever given.
    long = [{"entity_type": "person", "entity": "郭允厚", "create": False, "text": "再奏。" * 3000, "changes": []}] * 8
    fund = {"entity_type": "affair", "entity": "新饷专款", "create": True, "text": "按月支给。",
            "changes": [{"field": "monthly_funding", "value": {"amount": 1000, "account": "国库"}}]}
    work, answers = works((authored[0]["title"], {"facts": [*pay(300000)["facts"], fund]}), (authored[1]["title"], {"facts": [{
        "entity_type": "office", "entity": "三边总制", "create": True, "text": "", "changes": []}]}),
        (authored[2]["title"], {"facts": [*pay(200000)["facts"], *long], "decree_events": [{"kind": "completed", "text": "银已起解。"}]})), []
    once = work.rounds
    work.rounds = lambda given: once(given) * 2
    steps["work"], steps["echo"] = work.model(), answering(answers, tools := [])
    desk = player.desk
    assert [{"title": m["title"], "petitions": [
        {"signer": p["signer"], "text": p["text"], "options": p["options"]} for p in m["petitions"]]} for m in desk["matters"]] == [
        {"title": m["title"], "petitions": [
            {**p, "options": [*p["options"], RETURNED.model_dump()]} for p in m["petitions"]]} for m in authored]
    before = audit(game_db)
    assert [player.act("open"), player.act("month")] == [409, 409]
    assert audit(game_db) == before
    # Nothing was pressed, so the month is not settling, though the desk is still to be ruled.
    assert (player.state["face"], desk["closed"]) == ("desk", False)
    # The first matter ruled is worked at once, though he has yet to hold an audience.
    for petition in desk["matters"][0]["petitions"]:
        assert player.act("choose", petition=petition["id"], option=0) == 204
    player.settle()
    (given,) = work.inputs
    assert [[(p["signer"], p["text"], p["answer"]) for p in i["petitions"]] for i in given["items"]] == [
        [(p["signer"], p["text"], p["options"][0]) for p in authored[0]["petitions"]]]
    half = player.desk
    reopened = player.reopen()
    assert (reopened["face"], reopened["desk"]) == ("desk", half)
    assert [m["ruled"] for m in half["matters"]] == [True, False, False]
    # Worked, it is not written of while anything is still to be ruled.
    assert (len(work.inputs), answers) == (2, [])
    player.answer()
    assert player.settle()["face"] == "desk"
    # Each answer then goes by what came of all three: the money sent after it, and the one that could not be done.
    assert [given["item"]["text"] for given in answers] == [i["items"][0]["text"] for i in work.inputs[1:]]
    assert tools == [[]] * 3
    came = [[row["landed"] for row in given["month"]] for given in answers]
    paid = [[row["received"] for row in rows if row["event"] == "received"] for rows in (*came[0], *came[2], answers[2]["item"]["landed"])]
    assert "completed" in {row["event"] for row in came[0][1]}
    # A new fund's first month is paid as it is set up.
    assert [(row["paid"], row["unit"]) for row in came[2][0] if row["event"] == "monthly_payment"] == [(1000 / 10000, "万两")]
    assert (paid, came[0][0], came[2][1]) == ([[], [200000], [300000], [], [200000]], [], [])
    assert max(len(json.dumps(given, ensure_ascii=False)) for given in answers) <= 40000 and answers[2]["item"]["omitted"]
    # Nobody has been received; the press finds every answer ready, and the money moved once.
    pressed = player.press()
    assert (pressed["night"], pressed["failure"]) == (None, None)
    assert [e["title"] for e in pressed["desk"]["echoes"]] == [m["title"] for m in authored]
    assert [f["detail"]["actual"] for f in kinds(audit(game_db), "received")] == [300000, 200000]


def two_nights_before_answers(player, work, answers, *, reopen):
    """Both nights are on the books before writing starts. The first names nobody."""
    started, resume = pause_work(player.steps, work, None if reopen else 1)
    player.answer()
    if not reopen:
        player.client.portal.call(started.wait)
    orders = [decree("首恶着即拿问。"), decree("着查边饷。")]
    for order in orders:
        reviewed = asyncio.Event()
        player.steps["deliberation"] = replaying(lambda _: reviewed.set() or ACCEPTED)
        player.night(order)
        player.client.portal.call(reviewed.wait)
    if reopen:
        player.settle()
        work.inputs.clear()
        answers.clear()
        player.reopen()
    else:
        player.client.portal.call(resume.set)
        player.settle()
    return orders


@pytest.mark.parametrize("night", ["decree", "scene", "both", "undone", "undone first", "jailed after", "jailed before",
                                   "jailed on reload", "jailed while busy"])
def test_a_night_takes_back_only_the_unshown_answers_it_reaches(player, steps, audit, sides, night):
    steps["matters"] = matters(matter("起用袁崇焕", ["黄立极"], ("person", "袁崇焕")), matter("内库支应", ["毕自严"], ("account", "内库")), months=1)
    # With him given his post, the first minister leaves the cabinet; that he is no longer first in it follows of itself.
    post, cabinet = (fact("incumbency", office, holders=holders) for office, holders in (
        ("辽东巡抚", ["袁崇焕"]), ("内阁大学士", ["施凤来", "张瑞图"])))
    # Or it is the first minister who is jailed in the hall after he lost his seat, or loses it there after he was jailed.
    man = "黄立极" if "jailed" in night else "袁崇焕"
    jail, dismissal, recall = (fact("person", man, f"{status}。", status=status) for status in ("下狱", "罢归", "起复"))
    work, answers = works(("起用袁崇焕", {"facts": [post, jail if night == "jailed before" else cabinet]}), ("内库支应", pay(100)),
                          ("着即罢归", {"facts": [dismissal]}), ("前旨", {"facts": [recall]}), ("首恶", {"facts": [jail]})), []
    # Large to small, so that what is looked up fills whatever room it is given.
    looks, once = [("read_records", {"kind": kind, "key": keys}) for kind, keys in (
        ("account", ["国库", "内库"]), ("region", ["陕西", "山西", "河南", "山东", "北直隶"]),
        ("person", ["毕自严", "郭允厚", "杨嗣昌", "洪承畴", "王之臣", "孙承宗", "黄立极", "来宗道"]),
        ("territory", ["陕西", "山西", "河南", "山东"]),
    )], work.rounds
    steps["echo"] = answering(answers)
    player.press()
    if night in ("jailed on reload", "jailed while busy"):
        orders = two_nights_before_answers(player, work, answers, reopen=night == "jailed on reload")
    else:
        work.rounds = lambda given: [looks + calls[0], *calls[1:]] if (calls := once(given)) else []
        steps["work"] = work.model()
        player.answer()
        player.settle()
        assert worked(work) == [("御批", "黄立极"), ("御批", "毕自严")] and len(answers) == 2
        # Decreed for the month to do, done to him in the hall, or both of the same man; or undone by the night's next decree, which names
        # nobody, whichever of the two the court passes first.
        orders = [decree("袁崇焕着即罢归，永不叙用。", ["袁崇焕"])] if night in ("decree", "both", "undone", "undone first") else []
        if night in ("undone", "undone first"):
            orders.append(decree("前旨不行。"))

            async def passed(messages):
                late = orders[0 if night == "undone first" else 1]
                while request(messages)["context"]["decree"]["data"]["text"] == late["text"] and len(worked(work)) == 2:
                    await asyncio.sleep(0.01)
                return ACCEPTED

            steps["deliberation"] = replaying(passed)
        player.night(*orders, facts=[] if night == "decree" else [cabinet if night == "jailed before" else jail])
        player.settle()
    last = {given["item"]["text"]: given for given in answers}
    again = last[answers[0]["item"]["text"]]
    if night not in ("jailed on reload", "jailed while busy"):
        # What was looked up to work it is given again, as far as there is room beside those it is about.
        assert again["looked_up"] and again["omitted"]
        # Each decree of the night is written of too, by what it and the other came to, whichever was done first.
        assert [[(row["verdict"], bool(row["landed"])) for row in last[order["text"]]["month"] if row["kind"] == "夜旨"] for order in orders] == [
            [("准", True)] * (len(orders) - 1)] * len(orders)
    assert [row["changes"] for row in answers[0]["item"]["landed"] if row["key"] == '["内阁首辅", ""]'] == [{"holders": []}] * (night != "jailed before")
    assert player.desk["echoes"] == []
    # Only the new decrees are worked; the answer the night reached is written again, from the ledger as the night left him.
    assert worked(work) == [("御批", "黄立极"), ("御批", "毕自严")] + [("夜旨", None)] * len(orders)
    assert [next(row["data"].get("status") for row in given["linked"] if row["key"] == man) for given in (answers[0], again)] == [
        "下狱" if night == "jailed before" else None if man == "黄立极" else "offstage",
        {"decree": "罢归", "both": "罢归", "undone first": "罢归", "undone": "起复"}.get(night, "下狱")]
    # Of the copies made and left on the way, only the one still in use is on disk.
    assert sides() == 1
    assert [e["title"] for e in player.press()["desk"]["echoes"]] == ["起用袁崇焕", "内库支应", *[""] * len(orders)]
    assert len(worked(work)) == 2 + len(orders)
    written = Counter(given["item"]["text"] for given in answers if given["item"]["kind"] == "御批")
    assert written[answers[1]["item"]["text"]] == 1 and (night in ("undone", "undone first") or written[answers[0]["item"]["text"]] == 2)
    # The office was given once, and he stands as the night left him.
    ledger = audit(player.save)
    assert len([f for f in kinds(ledger, "changed") if f["detail"]["changes"].get("holders") == ["袁崇焕"]]) == 1
    assert [e["data"]["holders"] for e in ledger["entities"] if e["key"] == '["内阁首辅", ""]'] == [[]]
    assert sides() <= 1


@pytest.mark.parametrize("dead", [False, True])
def test_a_returned_petition_is_redrafted_by_its_signer_or_the_drafting_offices(player, steps, game_db, audit, dead):
    steps["matters"] = matters(matter("边饷", ["黄立极"]), months=1)
    written = []
    steps["petition"] = replaying([RECORDED_REPLIES["petition"]] * 2, written)
    player.night(decree("王绍徽着即罢归。", ["王绍徽"]), decree("暗查魏忠贤产业。", handler="李若琏"))
    player.press()
    dismissal = next(e["id"] for e in audit(game_db)["entities"] if e["kind"] == "decree" and not e["data"]["secret"])
    # He was not in the hall and it does not touch him, yet he knows what was decreed; the secret one he does not.
    public = [{"id": dismissal, "text": "王绍徽着即罢归。", "verdict": "准"}]
    assert request(written)["context"]["public_decrees"] == public
    (original,) = player.state["petitions"]
    player.answer(len(original["options"]) - 1)
    player.settle()
    if dead:
        # Nobody can draft it while both offices stand empty; it waits for whoever takes one.
        player.night(facts=[fact("incumbency", "内阁首辅", holders=[]), fact("incumbency", "司礼监掌印太监", holders=[]),
                            fact("person", "黄立极", status="身故")])
        assert player.press()["petitions"] == []
        player.night(facts=[fact("incumbency", "司礼监掌印太监", holders=["曹化淳"])])
    player.press()
    (revised,) = player.state["petitions"]
    assert (revised["title"], revised["signer"]) == (original["title"], "曹化淳" if dead else "黄立极")
    assert [f["detail"]["revision_of"] for f in kinds(audit(game_db), "petition")] == [None, original["id"]]
    context = request(written[-1:])["context"]
    assert context["original"] == [{"signer": "黄立极", "text": original["text"], "options": original["options"]}]
    # Last month's decrees only: the ruling that sent it back never went to the outer court.
    assert [d.get("verdict") for d in context["public_decrees"]] == ([] if dead else [None])


@pytest.mark.parametrize("disposition", ["forced", "withdrawn", "held", "endorsed"])
def test_a_refused_decree_comes_back_as_a_matter(player, steps, game_db, audit, disposition):
    ruled = asyncio.Event()
    ruled.set()

    async def review(_):
        await ruled.wait()
        return REJECTED

    steps["deliberation"] = replaying(review)
    order = decree("着户部拨银，黄立极议处。", ["黄立极"])
    work = works(("着户部拨银", pay(200)))
    steps["work"], steps["echo"], steps["matters"] = work.model(), answering(answers := []), matters(matter("边饷", ["毕自严"]))
    player.night(order, decree("暗查黄立极。", ["黄立极"], handler="李若琏"))
    player.settle()
    desk = player.press()["desk"]
    # It is told as refused, is not in force, and stands as something to rule on.
    ledger = audit(game_db)
    refused = next(e for e in ledger["entities"] if e["kind"] == "decree")
    assert [e["decree_id"] for e in desk["echoes"]] == [refused["id"]]
    assert work.inputs[1]["items"][0]["verdict"]["verdict"] == "驳"
    assert not kinds(ledger, "landed", "interim")
    standing, other = sorted(desk["matters"], key=lambda m: m["title"] == "边饷")
    assert standing["signers"] == ["黄立极"]
    options = standing["petitions"][0]["options"]
    assert options == [DELIBERATION_OPTIONS[key].model_dump() for key in ("forced", "withdrawn", "held", "endorsed")]
    # However long the court takes over what is sent back to it, all is worked as it was ruled, the errand it touches after it.
    ruled.clear()
    for asked, option in ((standing, list(DELIBERATION_OPTIONS).index(disposition)), (other, 0)):
        assert player.act("choose", petition=asked["petitions"][0]["id"], option=option) == 204
    player.client.portal.call(ruled.set)
    player.settle()
    assert [[(i["kind"], "边饷" in i["text"]) for i in given["items"]] for given in work.inputs[2:]] == [
        [("御批", False), ("旧旨", False)], [("御批", True)]]
    written = []
    steps["petition"] = replaying([RECORDED_REPLIES["petition"]], written)
    desk = player.press()["desk"]
    # Whoever writes next knows how the emperor disposed of it, and what a second review said.
    disposed = DELIBERATION_OPTIONS[disposition].model_dump()
    assert [row for row in request(written)["context"]["public_decrees"] if row["id"] == refused["id"]] == [{
        "id": refused["id"], "text": refused["data"]["text"], **({"verdict": "驳"} if disposition == "endorsed" else {}),
        "ruling": disposed}]
    # So does whoever writes the month's other answer.
    assert [(row.get("ruling"), row.get("verdict")) for given in answers if "边饷" in given["item"]["text"] for row in given["month"]] == [
        (disposed, "驳" if disposition == "endorsed" else None)]
    ledger = audit(game_db)
    assert [e["decree_id"] == refused["id"] for e in desk["echoes"]] == [True, False]
    assert len(kinds(ledger, "deliberation")) == (2 if disposition == "endorsed" else 1)
    assert [f["kind"] for f in kinds(ledger, "interim", "landed") if f["entity_id"] == refused["id"]] == (["interim", "landed"] if disposition == "forced" else [])
    # Refused under the emperor's own hand, it is refused for good.
    assert [m["title"] for m in desk["matters"]] == ["边饷"]


@pytest.mark.parametrize("verdict", ["准", "驳"])
def test_a_direct_edict_is_attempted_once_whatever_the_court_says(player, steps, game_db, audit, verdict):
    steps["deliberation"] = replaying([ACCEPTED if verdict == "准" else REJECTED])
    player.night(decree("着即中旨颁行。", interim=True))
    player.press()
    marks = [f["kind"] for f in kinds(audit(game_db), "interim", "landed", "attempted")]
    assert marks == ["interim", "landed" if verdict == "准" else "attempted"]


@pytest.mark.parametrize("when", ["unchanged", "first", "second", "ready"])
def test_an_answer_whose_money_went_elsewhere_is_done_again_alone(player, steps, when, audit):
    petitions = [matter("内库支应", ["毕自严"], ("account", "国库"))]
    if when != "second":
        petitions.append(matter("安抚朝臣", ["黄立极"], ("person", "黄立极")))
    steps["matters"] = matters(*petitions, months=1)
    amount = 12000000 if when == "unchanged" else 9000000
    work, answers = works(("内库支应", pay(amount)), ("安抚朝臣", {} if when == "unchanged" else pay(1000000))), []
    steps["echo"] = answering(answers)
    started, resume = pause_work(steps, work, {"first": 1, "second": 2}.get(when))
    player.press()
    player.answer()
    if when != "first":
        player.settle()
    if when == "second":
        player.night(decree("安抚朝臣。"))
    if when in ("first", "second"):
        player.client.portal.call(started.wait)
    # The first call returns after translation; the second, if held, only after the press.
    with events(player, lambda e: resume.set() if e["event"] == "desk" or when == "first" and
                e["event"] == "state" and (e["data"]["night"] or {}).get("result") == "translated" else None):
        player.night(facts=pay(10000000 if when == "unchanged" else 11840269)["facts"])
        if when != "second":
            player.settle()
        echoes = player.press()["desk"]["echoes"]
    paid = [f["detail"] for f in kinds(audit(player.save), "received")]
    assert [e["title"] for e in echoes] == ["内库支应", "" if when == "second" else "安抚朝臣"]
    assert (paid[1]["nominal"], paid[1]["limit_reason"]) == (amount, "balance")
    # The first item is reconsidered with the entire remaining balance, never net of the second.
    balances = [r["data"]["taels"] for g in work.inputs if g["items"][0]["kind"] == "御批"
                for r in g["linked"]["state"] if r["key"] == "国库"]
    assert balances == pytest.approx([paid[0]["actual"] + paid[1]["actual"], paid[1]["actual"]], abs=1e-6)
    first, second = ("御批", "毕自严"), ("夜旨", None) if when == "second" else ("御批", "黄立极")
    if when != "unchanged":
        assert [p["actual"] for p in paid] == [11840269, balances[1], 0]
        assert worked(work) == ([first, first, second] if when == "first" else [first, second, first, second])
        return
    assert worked(work) == [first, second, first]
    # Told again from what was really paid; the other's words stand.
    assert [given["item"]["text"] for given in answers[:3]] == [answers[0]["item"]["text"], answers[1]["item"]["text"], answers[0]["item"]["text"]]
    assert [[row["received"] for row in given["item"]["landed"] if row["event"] == "received"] for given in answers[:3:2]] == [[12000000], [paid[-1]["actual"]]]


NOT_ALLOWED = {"facts": [{"entity_type": "office", "entity": "三边总制", "create": True, "text": "", "changes": []}]}
MALFORMED = {"facts": [{"entity_type": "person", "entity": "黄立极", "create": False, "text": "奉旨。"}]}


@pytest.mark.parametrize("bad", [(NOT_ALLOWED, NOT_ALLOWED), (MALFORMED, MALFORMED), (MALFORMED, NOT_ALLOWED)],
                         ids=["not allowed", "malformed", "one of each"])
def test_a_refused_declaration_is_handed_in_twice_and_the_decree_told_as_undone(player, steps, game_db, audit, bad):
    thrice = [[("declare", {"item": 0, "declaration": declaration})] for declaration in (*bad, bad[-1])]

    def rounds(given):
        item = given["items"][0]
        if item["kind"] != "夜旨":
            first, *rest = works().rounds(given)
            return [[("read_records", {"kind": "calendar", "key": "world"}), *first], *rest]
        good = works(("着户部拨银", pay(100))).rounds(given)
        # One is put right the second time, and nothing of it is kept.
        return [thrice[0], *good] if "拨银" in item["text"] else [*thrice, *(good if item["secret"] else [])]

    script, news = ToolScript(rounds), worlds(("沈阳无事。", {}), ("王嘉胤聚众。", pay(7)))
    told = news.rounds
    news.rounds = lambda given: [*thrice, *told(given)]
    steps["work"], steps["world"], steps["echo"] = script.model(), news.model(), answering(answers := [])
    player.night(decree("着设三边总制。"), decree("暗查三边。", handler="李若琏"), decree("着户部拨银。"))
    state = player.press()
    desk = state["desk"]
    # It is told as undone, by the emperor's answer, the errand's report or the news; everything beside it goes on.
    assert (state["failure"], [len(desk[section]) for section in ("echoes", "reports", "world", "waiting")]) == (None, [2, 1, 2, 1])
    assert sorted(len(given["item"]["landed"]) for given in answers if given["item"]["kind"] == "夜旨")[0] == 0
    ledger = audit(game_db)
    assert [f["detail"]["actual"] for f in kinds(ledger, "received")] == [100, 7]
    undone = [results for results in (*script.results[:3], *news.results) if all("refused" in result for result in results[:2])]
    assert [["next" in result for result in results[:3]] for results in undone] == [[True, True, False]] * 3
    assert {refused[0]["field"] if isinstance(refused, list) else refused["field"] for refused in (results[0]["refused"] for results in undone)} == {
        "facts[0].changes" if bad[0] is MALFORMED else "facts[0].create"}
    assert not [e for e in ledger["entities"] if e["key"] == "三边总制"]
    # What was last handed in, and why it was turned down, stays in the ledger beside the item, for the audit alone.
    kept = {f["entity_id"]: f["detail"]["result"] for f in kinds(ledger, "refused")}
    assert sorted(e["kind"] for e in ledger["entities"] if e["id"] in kept) == ["calendar", "decree", "decree"]
    assert [(json.loads(one["model_text"]), json.loads(one["failure_point"])) for one in kept.values()] == [
        (bad[-1], undone[0][1]["refused"])] * 3
    # Nothing ever came of it: next month that is owed an answer of its own.
    unhandled = {f["entity_id"] for f in kinds(ledger, "unhandled")}
    [refused] = [e["decree_id"] for e in desk["echoes"] if e["decree_id"] in unhandled]
    assert [e["decree_id"] for e in player.press()["desk"]["echoes"]] == [refused]
    looked = {fact["kind"] for fact in script.results[-1][0]["facts"]}
    assert "desk" in looked and "refused" not in looked


@pytest.mark.parametrize("ask", ["", "魏忠贤产业如何处置"])
def test_a_secret_errand_reports_or_asks(player, steps, game_db, audit, ask):
    def standing(rows):
        return {row["key"]: {f: row["data"][f] for f in ("text", "status", "status_reason", "morale", "payment_order") if f in row["data"]}
                for row in rows}
    paid = ["宫廷_base", "内廷俸_base", "妃嫔_base", {"entity_type": "affair", "entity": "暗查魏宅"}]
    # An errand's finds go on the case it opens and pays for, and on what open decrees deal with too.
    done = works(
        ("暗查", {"ask": ask, "facts": [fact("affair", "暗查魏宅", "田宅寄名三处。", True, monthly_funding={"amount": 1, "account": "内库"}),
                                  fact("person", "魏忠贤", "产业在侄辈名下。", status="retired", status_reason="产业寄名侄辈"),
                                  fact("army", "京营", "京营有人代管田宅。", status="将官代管魏宅"),
                                  fact("affair", "魏宅积欠", "欠银另有去处。", text="欠银藏在侄辈宅中。")]}),
        ("谢恩", {"facts": [fact("person", "魏忠贤", "入宫谢恩。"), fact("army", "京营", "京营陈列迎驾。", morale=50),
                          fact("account", "内库", "先付宫廷。", payment_order=paid)]}))
    later = works(("暗查", {"ask": ask, "facts": [fact("person", "田尔耕", "名下另有银窖。")]}),
                  ("谢恩", {"facts": [fact("army", "京营", "再次迎驾。", morale=51)]}))

    def rounds(given):
        # The errand looks a man up in the same call that works the open decrees beside it; an open one, what it owes and the errand's case.
        first, *rest = (done if given["items"][0]["kind"] == "夜旨" else later).rounds(given)
        look = ("person", "田尔耕") if any(i["secret"] for i in given["items"]) else ("affair", ["魏宅积欠", "暗查魏宅"])
        return [[("read_records", dict(zip(("kind", "key"), look))), *first], *rest]

    work = ToolScript(rounds)
    chosen, briefed, answers = [], [], []
    steps["work"], steps["echo"] = work.model(), answering(answers)
    steps["matters"] = replaying([
        ModelResponse(parts=[ToolCallPart("read_records", {"kind": kind, "key": key})
                             for kind, key in (("affair", "暗查魏宅"), ("person", "魏忠贤"), ("affair", "魏宅积欠"), ("account", "内库"), ("army", "京营"))]),
        json.dumps({"matters": [matter("内库支应", ["毕自严"], ("account", "内库"))]}), '{"matters": []}'], chosen)
    world = worlds()
    steps["world"] = world.model()
    steps["secret_report"] = replaying([RECORDED_REPLIES["secret_report"]] * 4, briefed)
    # The open decree and the errand are of the same man, whichever is given first.
    player.night(*[decree("着魏忠贤谢恩。", ["魏忠贤"]), decree("暗查魏忠贤产业。", ["魏忠贤"], handler="李若琏")][::-1 if ask else 1],
                 *([] if ask else [decree("再访南城。", handler="李若琏")]),
                 facts=[fact("affair", "魏宅积欠", "户部追欠。", True, text="户部追欠。", status="在办") | {"decree": 1 if ask else 0}])
    desk = player.press()["desk"]
    secrets = [e["id"] for e in audit(game_db)["entities"] if e["kind"] == "decree" and e["data"]["secret"]]
    assert len(desk["echoes"]) == 1 and desk["echoes"][0]["decree_id"] not in secrets
    # Titles are chosen without the errand's finds, given or looked up, but for what anyone sees of a man; the world still goes by them.
    given, looked = request(chosen), returns(chosen)
    assert {row["key"]: row["recent"] for row in given["linked"]["state"]} == {
        "魏忠贤": ["11月：入宫谢恩。"], "魏宅积欠": ["10月：户部追欠。"], "京营": ["11月：京营陈列迎驾。"], "内库": []}
    assert ([row["key"] for row in given["affairs"]["catalogue"]], looked[0]["status"]) == (["魏宅积欠"], "not_found")
    assert standing(given["linked"]["state"]) == standing(row for found in looked[1:] for row in found["entities"]) == {
        "魏忠贤": {"status": "retired"}, "魏宅积欠": {"status": "在办"}, "京营": {"morale": 50}, "内库": {}}
    assert [f["detail"]["text"] for f in looked[1]["facts"] if f["kind"] == "changed"] == ["入宫谢恩。"]
    # Nor does the account say, by its paying order or its payments, what the errand draws on it.
    assert not [f for f in looked[3]["facts"] if f["kind"] in ("changed", "payment_order") or f["detail"].get("recipient") == "暗查魏宅"]
    assert standing(world.inputs[0]["linked"]["state"]) == {
        "魏忠贤": {"status": "retired", "status_reason": "产业寄名侄辈"}, "暗查魏宅": {}, "魏宅积欠": {"text": "欠银藏在侄辈宅中。", "status": "在办"},
        "京营": {"status": "将官代管魏宅", "morale": 50}, "内库": {}, "李若琏": {}}
    assert standing(player.client.app.state.web.game.court.read.query("world", "account", "内库")["entities"]) == {"内库": {"payment_order": paid}}
    asked = [(m["title"], m["signers"]) for m in desk["matters"] if m["secret"]]
    if not ask:
        assert ({r["decree_id"] for r in desk["reports"]}, asked) == (set(secrets), [])
        # Nobody took the idle one up; its next report starts from that.
        player.answer()
        player.settle()
        player.night(decree("着魏忠贤守陵。", ["魏忠贤"]))
        player.press()
        assert Counter(request([message])["context"].get("unhandled") for message in briefed) == {None: 3, True: 1}
        assert_open(answers, "着魏忠贤谢恩。", "御批《内库支应》：毕自严疏，准行", "着魏忠贤守陵。")
        assert [given["item"]["kind"] for given in answers if not given["looked_up"]] == ["旧旨"] * 2
        return
    # Its petition is the report; it is ruled apart from the open matter beside it.
    assert (desk["reports"], asked) == ([], [(ask, ["李若琏"])])
    assert len(desk["matters"]) == 2
    # Neither the request nor who waits outside is anyone else's to know.
    told = player.client.app.state.web.game.court.read.facts(Officials(people=["黄立极"]), kind=("desk", "matter", "worked", "petition"))
    assert told and not [f for f in told if any(line in f.model_dump_json() for line in (ask, desk["waiting"][0]["line"]))]
    player.answer()
    player.settle()
    ruled = {f["entity_id"]: f["detail"]["secret"] for f in kinds(audit(game_db), "ruled")}
    assert [ruled.pop(secret) for secret in secrets] == [True] and list(ruled.values()) == [False]
    player.press()
    assert {i["items"][0]["kind"] for i in work.inputs if i["items"][0]["secret"]} == {"夜旨", "御批"}
    assert_open(answers, "着魏忠贤谢恩。", "御批《内库支应》：毕自严疏，准行")


def assert_open(answers: list[dict], *decrees: str) -> None:
    """Each open answer is written with the open decrees worked by then beside it, and without the errand, its finds or what it looked up."""
    assert {given["item"]["text"] for given in answers} == set(decrees)
    known = dict.fromkeys(frozenset({given["item"]["text"], *(row["text"] for row in given["month"])}) for given in answers)
    assert list(known) == [frozenset(decrees[:n + 1]) for n in range(len(decrees))]
    for given in answers:
        assert [(row["key"], e["key"], e["data"].get("text")) for row in given["looked_up"] for e in row["found"]["entities"]] in (
            [], [("魏宅积欠", "魏宅积欠", None)])
        rows = [*given["linked"], *given["item"]["landed"], *(row for other in given["month"] for row in other["landed"])]
        assert {row["key"] for row in rows if row["kind"] != "decree"} <= {"京营", "魏忠贤", "魏宅积欠", "内库", "毕自严"}
        assert not [row for row in given["linked"] if {"status_reason", "payment_order"} & row["data"].keys()
                    or (row["key"], *(row["data"].get(f) for f in ("status", "text"))) not in {
                        ("京营", None, None), ("魏忠贤", "retired", None), ("魏宅积欠", "在办", None), ("内库", None, None), ("毕自严", "offstage", None)}]


def test_old_decrees_go_in_one_call_and_wait_for_the_matter_they_touch(player, steps, game_db, audit):
    handled = {"facts": [], "decree_events": [{"kind": "handled", "text": "照办。"}]}
    began = pay(100, decree=5)
    work = works(("道旨", handled))
    one = work.rounds
    # Of the fifteen, one is paid for and one seen to; so is the one that waited. One more is handed in with nothing done.
    seen_to = {"facts": [], "decree_events": [{"decree": 7, "kind": "handled", "text": "点名过半。"}]}
    work.rounds = lambda given: one(given) if given["items"][0]["kind"] != "旧旨" else [
        [("declare", {"item": 5, "declaration": began}), ("declare", {"item": 7, "declaration": seen_to}),
         ("declare", {"item": 9, "declaration": {"facts": []}})],
    ]
    steps["work"] = work.model()
    steps["matters"] = matters(matter("孙承宗去留", ["黄立极"], ("person", "孙承宗")), months=1)
    player.night(*(decree(f"第{n}道旨。", ["孙承宗"] if n == 3 else []) for n in range(16)))
    # Carried on, not closed: every one of them is an old decree from the next month on.
    assert len(player.press()["desk"]["echoes"]) == 16
    steps["echo"] = answering(answers := [])
    player.answer()
    player.settle()
    assert [[i["kind"] for i in given["items"]] for given in work.inputs[16:]] == [["旧旨"] * 15, ["御批", "旧旨"]]
    # Each of the four is written of from all seventeen, the quiet ones among them.
    assert [(given["item"]["kind"], len(given["month"])) for given in answers] == [("旧旨", 16), ("旧旨", 16), ("御批", 16), ("旧旨", 16)]
    # An old decree nothing happened to is told from a ruling that came to nothing.
    ruling = answers[2]["month"]
    assert ({row["kind"] for row in ruling}, sum(not row["landed"] for row in ruling)) == ({"旧旨"}, 13)
    assert [row["kind"] for row in answers[0]["month"] if row["kind"] != "旧旨"] == ["御批"]
    # The quiet ones say nothing, and the page hears nothing of them; those something was done about, and the ruling, do.
    with events(player) as seen:
        echoes = player.press()["desk"]["echoes"]
    assert pushed(seen)
    assert [e["title"] for e in echoes] == ["", "", "孙承宗去留", ""]
    assert len({f["entity_id"] for f in kinds(audit(game_db), "worked") if f["detail"]["date"]["month"] == 12}) == 17


class Silent(Exception):
    pass


def failing(script: ToolScript, tool: str) -> FunctionModel:
    """The script, losing its host the first time it would call this tool."""
    left = [True]

    def reply(messages, info):
        out = script.reply(messages, info)
        if left[0] and any(isinstance(p, ToolCallPart) and p.tool_name == tool for p in out.parts):
            left[0] = False
            raise Silent("host lost")
        return out

    async def stream(messages, info):
        for index, part in enumerate(reply(messages, info).parts):
            yield part.content if isinstance(part, TextPart) else {
                index: DeltaToolCall(name=part.tool_name, json_args=part.args_as_json_str(), tool_call_id=part.tool_call_id)}

    return FunctionModel(reply, stream_function=stream)


def lost_once(model) -> FunctionModel:
    """The host goes away before the first reply; the next one is the fixture's own."""
    first = iter([True])

    async def stream(messages, info):
        if next(first, False):
            raise Silent("host lost")
        async with model.request_stream(messages, None, ModelRequestParameters()) as response:
            async for _ in response:
                pass
        yield response.get().text

    return FunctionModel(stream_function=stream)


STAGES = ["settlement", "item", "matters", "petition", "world", "waiting", "report"]


@pytest.mark.parametrize("broken", [(stage, close) for close in (False, True) for stage in STAGES],
                         ids=lambda broken: f"{'reopen' if broken[1] else 'retry'}-{broken[0]}")
def test_a_month_broken_anywhere_goes_on_from_there(player, steps, game_db, audit, broken):
    stage, close = broken
    steps["matters"] = matters(
        matter("内库支应", ["毕自严"], ("account", "内库")), matter("安抚朝臣", ["黄立极"], ("person", "黄立极")))
    steps["work"] = works(("着户部拨银", pay(300000))).model()
    lines = ["沈阳有调马的动静。", "王嘉胤聚众。"]
    # Two rounds of news, the second on its own; what is already up is not told again.
    news = ToolScript(lambda given: [
        *([("tell", {"item": i, "line": line, "known": "public"})] for i, line in enumerate(lines) if line not in given["already"]),
        [("waiting", {"line": "无人求见。"})]])
    steps["world"] = failing(news, {"world": "tell"}.get(stage, "waiting")) if stage in ("world", "waiting") else news.model()
    if stage in ("matters", "petition", "report"):
        name = {"report": "secret_report"}.get(stage, stage)
        steps[name] = lost_once(steps[name])
    player.night(decree("着户部拨银。"), decree("暗查魏忠贤产业。", handler="李若琏"))
    player.settle()
    triggers = {"settlement": "NEW.kind='month_accounts'",
                # The second item: the first is already before the emperor.
                "item": "NEW.kind='worked' AND (SELECT count(*) FROM facts WHERE kind='worked')=1"}
    if stage in triggers:
        with sqlite3.connect(game_db) as connection:
            connection.execute(f"CREATE TRIGGER broken BEFORE INSERT ON facts WHEN {triggers[stage]} "
                               "BEGIN SELECT RAISE(ABORT, 'injected'); END")
    stopped = player.press()
    assert stopped["failure"] is not None and stopped["face"] == "month"
    assert (stopped["date"]["month"] == 10) == (stage == "settlement")
    shown = stopped["desk"]
    with sqlite3.connect(game_db) as connection:
        connection.execute("DROP TRIGGER IF EXISTS broken")
    if close:
        assert player.reopen()["desk"] == shown
    assert player.act("retry") == 204
    done = player.settle()
    assert (done["failure"], done["date"]["month"], done["desk"]["filled"]) == (None, 11, True)
    # Whatever was on the desk stays word for word; the money moved once.
    for section in ("echoes", "world", "waiting", "reports"):
        assert done["desk"][section][:len(shown[section])] == shown[section]
    assert shown["rumour"] == done["desk"]["rumour"]
    assert [len(done["desk"][k]) for k in ("echoes", "reports", "matters", "world", "waiting")] == [1, 1, 2, 2, 1]
    assert [p["signer"] for m in done["desk"]["matters"] for p in m["petitions"]] == ["毕自严", "黄立极"]
    ledger = audit(game_db)
    assert [f["detail"]["actual"] for f in kinds(ledger, "received")] == [300000]
    assert len(kinds(ledger, "month_accounts")) == len(kinds(ledger, "advanced")) == 1


@pytest.mark.parametrize("closed", [True, False])
def test_work_ahead_of_the_press_may_fail_or_be_lost_unseen(player, steps, audit, monkeypatch, closed):
    steps["matters"] = matters(matter("内库支应", ["毕自严"], ("account", "内库")), matter("安抚朝臣", ["黄立极"], ("person", "黄立极")), months=1)
    player.night(decree("着黄立极调和百官。", ["黄立极"]))
    player.press()
    asked = []

    async def lost(messages):
        asked.append(messages)
        if len(asked) == 1:
            await silence(monkeypatch)
        raise Silent("host lost")

    steps["work"] = replaying(lost)
    with events(player) as seen:
        player.answer()
        assert player.settle()["failure"] is None
    # Late once, then lost: the page is told of neither.
    assert (len(asked) > 1, pushed(seen), player.desk["date"]["month"]) == (True, [], 11)
    # The ruling closes the old decree worked beside it; the one whose words fail is the first of all, or that old one.
    settled = {"facts": [], "decree_events": [{"decree": 1, "kind": "completed", "text": "百官已和。"}]}
    work, answers, blocked = works(("内库支应", pay(300000)), ("安抚朝臣", settled)), [], [True]
    steps["work"] = work.model()

    async def write(messages):
        answers.append(("内库支应" if closed else "调和百官") in request(messages)["item"]["text"])
        if blocked and answers[-1]:
            if answers.count(True) == 1:
                await silence(monkeypatch)
            raise Silent("host lost")
        return RECORDED_REPLIES["echo"]

    steps["echo"] = replaying(write)
    player.reopen()
    # A silent writer alone is started again, and holds up neither the work nor the other's words.
    assert worked(work) == [("御批", "毕自严"), ("御批", "黄立极")]
    assert Counter(answers) == {True: 2, False: 2}
    # Pressed before its words are there, it has not landed, and none after it is shown ahead of it.
    stuck = player.press()
    assert (stuck["failure"] is None, [e["title"] for e in stuck["desk"]["echoes"]], stuck["date"]["month"]) == (
        False, [] if closed else ["内库支应", "安抚朝臣"], 12)
    assert len(kinds(audit(player.save), "received")) == (0 if closed else 1)
    assert (len(worked(work)), answers.count(False)) == (2, 2)
    blocked.clear()
    # Lost with the game, all that never landed is worked again; tried again in it, nothing is.
    if closed:
        player.reopen()
    with events(player) as seen:
        assert player.act("retry") == 204
        done = player.settle()
    assert [e["title"] for e in done["desk"]["echoes"]] == ["内库支应", "安抚朝臣", ""]
    assert {desk["date"]["month"] for desk in pushed(seen)} == {12} and len(worked(work)) == (4 if closed else 2)
    assert [f["detail"]["actual"] for f in kinds(audit(player.save), "received")] == [300000]


@contextmanager
def events(player, heard=lambda event: None):
    """What the page is told while the player waits."""
    game = player.client.app.state.web.game
    emit, seen = game.emit, []

    def note(event):
        seen.append(json.loads(json.dumps(event, ensure_ascii=False)))
        heard(seen[-1])
        emit(event)

    game.emit = note
    yield seen
    game.emit = emit


def pushed(seen: list[dict]) -> list[dict]:
    """Every desk the page got: one month throughout, each showing something the last did not, and nothing taken off."""
    desks = [e["data"] for e in seen if e["event"] == "desk"]
    for shown, after in zip(desks, desks[1:]):
        assert after["date"]["month"] == shown["date"]["month"] and after != shown
        assert shown["rumour"] in (None, after["rumour"])
        for section in ("echoes", "world", "waiting", "reports"):
            assert after[section][:len(shown[section])] == shown[section]
        assert {m["id"] for m in shown["matters"]} <= {m["id"] for m in after["matters"]}
    return desks


async def silence(monkeypatch) -> None:
    """The clock has run out on a call that says nothing: only being cut ends it."""
    with monkeypatch.context() as clock:
        clock.setattr("ming.middle.watch.SILENCE", 0)
        touch()
    await asyncio.Event().wait()


@pytest.mark.parametrize("silences", [1, 4])
def test_a_silent_call_alone_is_started_again(player, steps, monkeypatch, silences):
    steps["matters"] = matters(matter("关宁欠饷", ["毕自严", "黄立极"], ("army", ARMY)), months=1)
    asked = []

    async def reply(messages):
        signer = request(messages)["speakers"][0]["key"]
        asked.append(signer)
        if signer == "毕自严" and asked.count(signer) <= silences:
            await silence(monkeypatch)
        return json.dumps({"text": f"{signer}奏。", "options": [{"title": "准", "note": "办。"}]})

    steps["petition"] = replaying(reply)
    game, running = player.client.app.state.web.game, []
    with events(player, lambda e: running.append(game.presentation()["running"]) if e["event"] == "desk" else None) as seen:
        state = player.press()
    slot = f"petition:{state['desk']['matters'][0]['id']}:毕自严"
    desks = pushed(seen)
    assert {slot} == {s for desk in desks for s in desk["delayed"]}
    assert (desks[-1]["date"]["month"], desks[-1]["delayed"]) == (11, [])
    # What is up is the whole desk, and until the step is over the page says no other can begin.
    assert {k: v for k, v in desks[-1].items() if k != "delayed"} == {k: v for k, v in state["desk"].items() if k != "delayed"}
    assert all(running) and not state["running"]
    assert (asked.count("毕自严"), asked.count("黄立极")) == (min(silences + 1, 4), 1)
    assert [len(state["desk"][k]) for k in ("world", "waiting")] == [0, 1]
    if silences == 4:
        assert state["failure"]["payload"]["type"] == "TimeoutError"
        player.act("retry")
        state = player.settle()
    assert (state["failure"], state["desk"]["delayed"]) == (None, [])
    assert {p["signer"] for p in state["desk"]["matters"][0]["petitions"]} == {"毕自严", "黄立极"}


def test_a_delayed_call_stays_marked_while_another_of_its_section_ends(player, steps, game_db, audit, monkeypatch):
    asked, told = [], asyncio.Event()

    async def review(messages):
        slow = "甲" in request(messages)["context"]["decree"]["data"]["text"]
        asked.append(slow)
        if slow and asked.count(True) == 1:
            await silence(monkeypatch)
        if slow:
            await told.wait()
        else:
            while asked.count(True) < 2:
                await asyncio.sleep(0)
        return ACCEPTED

    steps["deliberation"] = replaying(review)
    player.act("open")
    steps["NightDeclaration"] = replaying([json.dumps({"facts": [], "decrees": [decree("甲旨。"), decree("乙旨。")]}, ensure_ascii=False)])
    with events(player, lambda e: told.set() if e["event"] == "desk" and e["data"]["echoes"] else None) as seen:
        player.act("say", words="就这样颁。")
        player.act("dismiss")
        player.press()
    slow = next(e["id"] for e in audit(game_db)["entities"] if e["kind"] == "decree" and e["data"]["text"] == "甲旨。")
    first = next(e["data"] for e in seen if e["event"] == "desk" and e["data"]["echoes"])
    assert (first["delayed"], [e["decree_id"] == slow for e in first["echoes"]]) == ([f"echo:{slow}"], [False])


@pytest.mark.parametrize("pressed", [False, True])
def test_the_night_may_take_its_time_until_the_month_waits_for_it(player, steps, monkeypatch, pressed):
    calls, silent, over = [], asyncio.Event(), asyncio.Event()

    async def reply(_):
        calls.append(asyncio.current_task())
        if len(calls) == 1:
            # From here on no silence at all is allowed to a call the month waits for.
            with monkeypatch.context() as clock:
                clock.setattr("ming.middle.watch.SILENCE", 0)
                touch()
                silent.set()
                await over.wait()
        return '{"facts": [], "decrees": []}'

    steps["NightDeclaration"] = replaying(reply)
    player.act("open")
    player.act("dismiss")
    player.client.portal.call(silent.wait)
    if pressed:
        assert player.press()["failure"] is None
    else:
        player.client.portal.call(over.set)
    player.settle()
    assert len(calls) == (2 if pressed else 1)
