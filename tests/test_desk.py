"""Medium: what one month puts on the emperor's desk, from a press to the next, through HTTP actions."""

import asyncio
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.function import FunctionModel

from ming.middle.opening import CONTENT
from ming.middle.petitions import PetitionOption
from ming.middle.view import Officials
from ming.middle.watch import touch
from ming.month_steps.petitions import DELIBERATION_OPTIONS, HELD, RETURNED
from tests.desk_models import WORLD_PROPOSAL, ToolScript, choose_all, decree, echoed, matter, matters, pin, request, returns, submit, works, worlds
from tests.recorded import RECORDED, RECORDED_REPLIES, REPLAY_INNER_TREASURY
from tests.test_court import fact, reopening, replaying

ACCEPTED = RECORDED_REPLIES["deliberation"]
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

    def submit_facts(self, facts) -> None:
        assert not submit(self.client, {"facts": facts})

    def night(self, *decrees: dict) -> None:
        self.steps["NightDeclaration"] = replaying([
            json.dumps({"decrees": list(decrees)}, ensure_ascii=False)])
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
    """What each non-world call began with: its kind and, for a ruling, whose petition was answered."""
    return [(given["items"][0]["kind"], next((p["signer"] for p in given["items"][0].get("petitions", ())), None))
            for given in script.inputs if given["items"][0]["kind"] != "天下事"]


def answering(seen: list[dict], tools: list | None = None) -> FunctionModel:
    """The calls that write the answers, each keeping what it was given."""
    def reply(messages):
        given = request(messages)
        if len(messages) == 1:
            seen.append(given)
        return echoed(given)
    return replaying(reply, toolsets=tools)


def kinds(ledger: dict, *wanted: str) -> list[dict]:
    return [f for f in ledger["facts"] if f["kind"] in wanted]


def stock(ledger: dict, key: str = "内库") -> float:
    return next(e["data"]["taels"] for e in ledger["entities"] if (e["kind"], e["key"]) == ("account", key))


def test_a_ruling_waits_for_every_petition_then_comes_back_as_an_answer(player, steps, game_db, audit):
    steps["matters"] = matters(matter("关宁欠饷", ["毕自严", "崔呈秀"], ("army", ARMY), ("person", "黄立极")), months=1)
    voices = []
    steps["petition"] = replaying(lambda messages: voices.append(request(messages)) or json.dumps(
        {"text": "臣谨奏。", "options": [{"title": RETURNED.title, "note": "由户部办。"}, {"title": "缓议", "note": "下月再议。"}]}))
    work = works(WORLD_PROPOSAL, ({"kind": "御批"}, pay(300000)))
    steps["work"] = work.model()
    world = worlds(("沈阳有调马的动静。", {}))
    steps["world"] = world.model()
    report_count = len(kinds(player.client.get("/records").json(), "reported"))
    opened = player.press()
    assert (opened["face"], opened["failure"], opened["date"]["month"]) == ("desk", None, 11)
    desk = opened["desk"]
    assert desk["rumour"] and [len(desk[k]) for k in ("echoes", "world", "waiting", "matters")] == [0, 1, 1, 1]
    # Each petitioner speaks for himself alone, the second having read what the first handed in.
    assert [given["speakers"][0]["key"] for given in voices] == ["毕自严", "崔呈秀"]
    assert [given["era"]["name"] for given in (*voices, *world.inputs)] == ["天启"] * 3
    assert "submitted" not in voices[0]["context"]
    assert voices[1]["context"]["submitted"] == [
        {k: desk["matters"][0]["petitions"][0][k] for k in ("signer", "text", "options")}]
    assert all(len(given["speakers"]) == 1 for given in voices)
    # The person is visible to both signers. The army record requires an explicit catalogue lookup.
    for given in voices:
        linked, = given["context"]["linked"]["state"]
        assert linked["key"] == "黄立极" and "dossier" not in linked["data"]
    assert player.reopen()["desk"] == desk
    records = player.client.get("/records").json()
    replay = audit(game_db, identity="emperor", replay=True)
    assert records["entities"] == replay["entities"]
    assert records["facts"] == replay["facts"]
    assert [e["data"]["month"] for e in records["entities"] if e["kind"] == "calendar"] == [11]
    assert desk["rumour"] in [f["detail"]["text"] for f in kinds(records, "reported")[report_count:]]
    first, second = desk["matters"][0]["petitions"]
    assert first["dispositions"] == [None, None, "returned", "held"]
    assert player.act("choose", petition=first["id"], option=0, note="无关附言") == 204
    assert not player.desk["matters"][0]["ruled"]
    assert not kinds(audit(game_db), "ruled")
    # A petition is answered once.
    assert [player.act("choose", petition=first["id"], option=option) for option in (1, 0)] == [409, 409]
    assert player.act("choose", petition=second["id"], option=2, note="  改拟银源。  ") == 204
    prepared = player.settle()
    assert (prepared["face"], prepared["petitions"]) == ("desk", [])
    assert [e["data"]["month"] for e in player.client.get("/records").json()["entities"] if e["kind"] == "calendar"] == [11]
    assert not [g for g in work.inputs if any(i["kind"] != "天下事" for i in g["items"])] and stock(audit(game_db)) == pytest.approx(REPLAY_INNER_TREASURY, abs=1e-7) and prepared["desk"]["echoes"] == []
    answered = player.press()
    assert voices[-1]["context"]["original"][0]["note"] == "改拟银源。"
    assert {p["id"]: (p["answer"]["disposition"], p["answer"]["note"]) for p in next(
        i for g in work.inputs for i in g["items"] if i["kind"] == "御批"
    )["petitions"]} == {
        first["id"]: (None, "由户部办。"), second["id"]: ("returned", "改拟银源。")}
    ledger = audit(game_db)
    assert [e["decree_id"] for e in answered["desk"]["echoes"]] == [kinds(ledger, "ruled")[0]["entity_id"]]
    assert worked(work) == [("御批", "毕自严")]
    assert [f["detail"]["actual"] for f in kinds(ledger, "received")] == [300000]
    assert [m["id"] for m in world.inputs[-1]["on_desk"]] == [m["id"] for m in answered["desk"]["matters"]]
    # The returned one is redrafted by the same man, told which paper of his came back.
    assert [(m["signers"], [p["revision_of"] for p in m["petitions"]]) for m in answered["desk"]["matters"]] == [
        ([second["signer"]], [second["id"]])]
    assert audit(game_db, replay=True) == ledger


@pytest.mark.parametrize("other", ["毕自严", "崔呈秀"])
def test_ruling_waits_only_for_its_own_petition(player, steps, other):
    ready, release = asyncio.Event(), asyncio.Event()
    steps["matters"] = matters(matter("延安赈银", ["毕自严"]), matter("延安军粮", [other]))
    calls = iter((False, True))
    seen = []

    async def petition(messages):
        if len(messages) > 1:
            seen.extend(returns(messages))
        elif next(calls):
            await release.wait()
            return ModelResponse(parts=[ToolCallPart("read_records", {"kind": "person", "key": "毕自严"}),
                                        ToolCallPart("read_records", {"kind": "decree"})])
        return RECORDED_REPLIES["petition"]

    steps["petition"] = replaying(petition)
    with events(player, lambda e: ready.set() if e["event"] == "desk" and any(m["petitions"] for m in e["data"]["matters"]) else None):
        press = player.client.portal.start_task_soon(asyncio.to_thread, player.act, "month")
        try:
            player.client.portal.call(asyncio.wait_for, ready.wait(), 3)
            first, second = sorted(player.desk["matters"], key=lambda m: not m["petitions"])
            assert not second["petitions"] and not player.desk["filled"]
            assert [e["data"]["month"] for e in player.client.get("/records").json()["entities"] if e["kind"] == "calendar"] == [10]
            assert player.act("choose", petition=first["petitions"][0]["id"], option=0) == 204
            assert [m["id"] for m in player.desk["matters"] if m["ruled"]] == [first["id"]]
            assert [player.act("open"), player.act("month")] == [409, 409]
        finally:
            player.client.portal.call(release.set)
        assert press.result() == 204
    assert player.settle()["desk"]["filled"]
    assert not kinds(seen[0], "petition", "choice", "decreed") and seen[1] == {"status": "not_found"}
    player.answer()
    assert player.desk["closed"] and player.act("open") == 204


@pytest.mark.parametrize("game_db", ["opening_desk"], indirect=True)
def test_the_opening_desk_is_ruled_and_worked_like_any_other(player, steps, game_db, audit):
    # The second cannot be done, nor any past the third; the third fills more than an answer is ever given.
    long = [{"entity_type": "person", "entity": "郭允厚", "create": False, "text": "再奏。" * 3000, "changes": []}] * 8
    fund = {"entity_type": "affair", "entity": "新饷专款", "create": True, "text": "按月支给。",
            "changes": [{"field": "monthly_funding", "value": {"amount": 1000, "account": "国库"}}]}
    pin(player.client.app.state.web.game.court, "account", 国库={"taels": 3_200_000})
    desk = player.desk
    ids = [m["id"] for m in desk["matters"]]
    undoable = (NOT_ALLOWED, [])
    plans = dict(zip(ids, [({"facts": [*pay(300000)["facts"], fund]}, [300000]), undoable, (
        {"facts": [*pay(200000)["facts"], *long], "decree_events": [{"kind": "completed", "text": "银已起解。"}]}, [200000]), *[undoable] * len(ids)]))
    work, answers = works(*(({"matter_id": key}, declared) for key, (declared, _) in plans.items())), []
    work.rounds = lambda given, once=work.rounds: once(given) * 2
    steps["work"], steps["world"] = work.model(), answering(answers, tools := [])
    assert [{"title": m["title"], "petitions": [
        {"signer": p["signer"], "text": p["text"], "options": p["options"]} for p in m["petitions"]]} for m in desk["matters"]] == [
        {"title": m["title"], "petitions": [
            {**p, "options": [*({"cost_wan": {}, **o} for o in p["options"]), RETURNED.model_dump(), HELD.model_dump()]}
            for p in m["petitions"]]} for m in json.loads((CONTENT / "opening.json").read_text())["matters"]]
    # Nothing was pressed, so the month is not settling, though the desk is still to be ruled.
    assert (player.state["face"], desk["closed"]) == ("desk", False)
    # Even a fully ruled matter does not start a month.
    for petition in desk["matters"][0]["petitions"]:
        assert player.act("choose", petition=petition["id"], option=0) == 204
    player.settle()
    assert work.inputs == []
    half = player.desk
    assert (player.reopen()["face"], player.desk) == ("desk", half)
    assert [m["ruled"] for m in half["matters"]] == [key == ids[0] for key in ids]
    assert (work.inputs, answers) == ([], [])
    player.answer()
    assert player.settle()["face"] == "desk"
    assert (work.inputs, answers) == ([], [])
    pressed = player.press()
    assert (pressed["night"], pressed["failure"]) == (None, None)
    assert {i["matter_id"]: {p["id"] for p in i["petitions"]} for g in work.inputs for i in g["items"] if "matter_id" in i} == {
        m["id"]: {p["id"] for p in m["petitions"]} for m in desk["matters"]}
    assert all(t == ["read_records"] for t in tools)
    came = {item["id"]: item for given in answers for item in given["items"]}
    rulings = {i["matter_id"]: i["id"] for g in work.inputs for i in g["items"] if "matter_id" in i}
    landed = {key: came[rulings[key]]["landed"] for key in ids}
    assert [(r["paid"], r["received"], r["limit_reason"], r["unit"]) for r in landed[ids[0]] if r["event"] == "monthly_payment"] == [
        (0.1, 0.1, None, "万两")]
    sent = {key: taels for key, (_, taels) in plans.items()}
    assert {key: [r["received"] for r in rows if r["event"] == "received"] for key, rows in landed.items()} == sent
    assert {e["decree_id"] for e in pressed["desk"]["echoes"]} == set(came)
    assert [f["detail"]["actual"] for f in kinds(audit(game_db), "received")] == sum(sent.values(), [])


@pytest.mark.parametrize("dead", [False, True])
def test_only_the_original_signer_can_redraft_a_returned_petition(player, steps, game_db, audit, dead):
    steps["matters"] = matters(matter("边饷", ["黄立极", "毕自严"] if dead else ["黄立极"]), months=1)
    written = []
    steps["petition"] = replaying([RECORDED_REPLIES["petition"]] * 4, written)
    player.night(decree("王绍徽着即罢归。", ["王绍徽"]), decree("暗查魏忠贤产业。", handler="李若琏"))
    player.press()
    dismissal = next(e["id"] for e in audit(game_db)["entities"] if e["kind"] == "decree" and not e["data"]["secret"])
    # He was not in the hall and it does not touch him, yet he knows what was decreed; the secret one he does not.
    assert [(d["id"], d["verdict"]) for d in request(written)["context"]["public_decrees"]] == [(dismissal, "准")]
    originals = player.state["petitions"]
    player.answer(len(originals[0]["options"]) - 2)
    player.settle()
    if dead:
        # Filling a vacant office does not pass the late signers’ petitions to the new holder.
        player.submit_facts([fact("incumbency", "内阁首辅", holders=[]), fact("incumbency", "司礼监掌印太监", holders=[]),
                            fact("person", "黄立极", status="身故"), fact("person", "毕自严", status="身故")])
        assert player.press()["petitions"] == []
        player.submit_facts([fact("incumbency", "司礼监掌印太监", holders=["曹化淳"])])
        assert player.press()["petitions"] == []
        assert len(written) == len(originals)
        return
    player.press()
    assert sorted((p["revision_of"], p["signer"]) for p in player.state["petitions"]) == sorted(
        (p["id"], p["signer"]) for p in originals)
    assert {request([m])["context"]["original"][0]["signer"] for m in written[len(originals):]} == {p["signer"] for p in originals}
    context = request(written[-1:])["context"]
    assert context["original"][0]["note"] == ""
    # Last month's decrees only: the ruling that sent it back never went to the outer court.
    assert [d.get("verdict") for d in context["public_decrees"]] == [None]


@pytest.mark.parametrize("disposition,second", [("forced", None), ("withdrawn", None), ("held", None),
                                                 ("endorsed", "驳"), ("endorsed", "准")])
def test_a_refused_decree_comes_back_as_a_matter(player, steps, audit, disposition, second):
    game_db = player.save
    identities = []
    steps["deliberation"] = replaying([json.dumps({**json.loads(REJECTED), "title": "题\n由"}), REJECTED,
                                      ACCEPTED if second == "准" else REJECTED], identities=identities)
    order = decree("着户部拨银，黄立极议处。", ["黄立极"])
    work = works(WORLD_PROPOSAL)
    steps["work"], steps["world"], steps["matters"] = work.model(), answering(answers := []), matters(matter("边饷", ["毕自严"]))
    player.night(order, decree("暗查黄立极。", ["黄立极"], handler="李若琏"))
    player.settle()
    assert not identities
    desk = player.press()["desk"]
    # It is told as refused, is not in force, and stands as something to rule on.
    ledger = audit(game_db)
    refused = next(e for e in ledger["entities"] if e["kind"] == "decree")
    assert [e["decree_id"] for e in desk["echoes"]] == [refused["id"]]
    assert next(i for g in work.inputs for i in g["items"] if not i["secret"])["verdict"]["verdict"] == "驳"
    assert [(f["entity_id"], f["kind"]) for f in kinds(ledger, "landed", "interim")] == [
        (desk["reports"][0]["decree_id"], "landed")]
    standing, other = sorted(desk["matters"], key=lambda m: m["signers"] != ["黄立极"])
    assert [(f["detail"]["id"], f["detail"]["decree_id"]) for f in kinds(ledger, "matter")
            if f["detail"]["source"] == "deliberation"] == [(standing["id"], refused["id"])]
    options = standing["petitions"][0]["options"]
    assert options == [DELIBERATION_OPTIONS[key].model_dump() for key in ("forced", "withdrawn", "held", "endorsed")]
    assert identities == ["open"] * 2
    for asked, option in ((standing, list(DELIBERATION_OPTIONS).index(disposition)), (other, 0)):
        assert player.act("choose", petition=asked["petitions"][0]["id"], option=option) == 204
    player.settle()
    assert len(identities) == 2
    player.reopen()
    assert [f["kind"] for f in kinds(audit(game_db), "interim", "landed", "worked") if f["entity_id"] == refused["id"]] == (
        ["worked", "interim", "landed"] if disposition == "forced" else ["worked"])
    assert {d["id"] for d in audit(game_db, identity="public")["entities"] if d["kind"] == "decree"} & {
        refused["id"], desk["reports"][0]["decree_id"]} == ({refused["id"]} if disposition == "forced" else set())
    written = []
    steps["petition"] = replaying([RECORDED_REPLIES["petition"]], written)
    if disposition == "forced":
        overwrite = {"facts": [fact("decree", refused["key"], text="另旨")]}
        work.rounds = lambda given: works(WORLD_PROPOSAL, ({}, overwrite)).rounds(given) + works(WORLD_PROPOSAL).rounds(given)
    desk = player.press()["desk"]
    # Whoever writes next knows how the emperor disposed of it, and what a second review said.
    assert [(row["ruling"], row.get("verdict")) for row in request(written)["context"]["public_decrees"]
            if row["id"] == refused["id"]] == [(DELIBERATION_OPTIONS[disposition].model_dump(), second)]
    assert identities == ["open"] * (3 if second else 2)
    ledger = audit(game_db)
    assert {e["decree_id"] for e in desk["echoes"]} == {f["entity_id"] for f in kinds(ledger, "ruled")}
    assert len(kinds(ledger, "deliberation")) == (2 if disposition == "endorsed" else 1)
    assert [f["kind"] for f in kinds(ledger, "interim", "landed") if f["entity_id"] == refused["id"]] == (
        ["interim", "landed"] if disposition == "forced" else ["landed"] if second == "准" else [])
    assert next(e for e in ledger["entities"] if e["id"] == refused["id"]) == refused
    if second == "驳":
        again = next(m for m in desk["matters"] if m["signers"] == ["黄立极"])
        assert again["petitions"][0]["options"] == options[:3]
        assert player.act("choose", petition=again["petitions"][0]["id"], option=0) == 204
        player.settle()
        assert any(f["entity_id"] == refused["id"] for f in kinds(audit(game_db), "landed"))
    else:
        assert [m["signers"] for m in desk["matters"]] == [["毕自严"]]


def test_redraft_is_a_new_ruling_and_only_the_chosen_version_reaches_work(player, steps, audit):
    drafts = [
        PetitionOption(title="户部核清库银再议", note="先呈四柱清册。").model_dump(),
        PetitionOption(title="国库、新饷库各拨银一万两入内库", note="分两次起解。", cost_wan={"国库": 1, "新饷库": 1}).model_dump(),
    ]
    steps["deliberation"] = replaying([json.dumps({**json.loads(REJECTED), "options": drafts})])
    work = works()
    steps["work"] = work.model()
    player.night(decree("太仓三百二十万两悉入内库。"))
    paper, = player.press()["petitions"]
    assert paper["options"] == drafts + [o.model_dump() for o in DELIBERATION_OPTIONS.values()]
    original = player.desk["echoes"][0]["decree_id"]
    assert all(d[field] not in str(work.inputs) for d in drafts for field in ("title", "note"))
    assert player.act("choose", petition=paper["id"], option=1) == 204
    player.reopen()
    ledger = audit(player.save)
    ruling, = kinds(ledger, "landed")
    assert ruling["entity_id"] != original
    assert [f["kind"] for f in kinds(ledger, "decreed", "deliberation", "ruled") if f["entity_id"] == original] == [
        "decreed", "deliberation"]
    key = next(e["key"] for e in ledger["entities"] if e["id"] == original)
    seen, items = [], []

    def consult(messages):
        if len(messages) == 1 and request(messages)["items"][0]["kind"] != "天下事":
            items.extend(request(messages)["items"])
            return ModelResponse(parts=[ToolCallPart("read_records", {"kind": "decree", "key": key})])
        return work.reply(messages, None)

    steps["work"] = replaying(consult, seen)
    for _ in range(2):
        state = player.press()
        assert state["failure"] is None
        assert not state["petitions"]
        assert player.act("choose", petition=paper["id"], option=len(drafts)) == 400
    item, = items
    assert (item["kind"], item["id"]) == ("御批", ruling["entity_id"])
    assert drafts[1]["title"] in item["text"]
    assert item["petitions"][0]["answer"]["note"] == drafts[1]["note"]
    records = kinds(returns(seen)[0], "petition", "deliberation")
    assert {f["kind"] for f in records} == {"petition", "deliberation"}
    assert all("options" not in f["detail"] for f in records)
    assert all(drafts[0][field] not in str(seen) for field in ("title", "note"))
    ledger = audit(player.save)
    assert [f["detail"]["verdict"] for f in kinds(ledger, "deliberation")] == ["驳"]
    assert [f["entity_id"] for f in kinds(ledger, "landed")] == [ruling["entity_id"]]
    assert [f["entity_id"] for f in kinds(ledger, "decreed")] == [original, ruling["entity_id"]]
    assert [f["entity_id"] for f in kinds(ledger, "worked")].count(ruling["entity_id"]) == 1


@pytest.mark.parametrize("verdict", ["准", "驳"])
def test_a_direct_edict_is_attempted_once_whatever_the_court_says(player, steps, game_db, audit, verdict):
    steps["deliberation"] = replaying([ACCEPTED if verdict == "准" else REJECTED])
    player.night(decree("着即中旨颁行。", interim=True))
    assert bool(player.press()["petitions"]) == (verdict == "驳")
    marks = [f["kind"] for f in kinds(audit(game_db), "interim", "landed", "attempted")]
    assert marks == ["interim", "landed" if verdict == "准" else "attempted"]


NOT_ALLOWED = {"facts": [{"entity_type": "office", "entity": "三边总制", "create": True, "text": "", "changes": []}]}
MALFORMED = {"facts": [{"entity_type": "person", "entity": "黄立极", "create": False, "text": "奉旨。"}]}


@pytest.mark.parametrize("bad", [(NOT_ALLOWED, NOT_ALLOWED), (MALFORMED, MALFORMED), (MALFORMED, NOT_ALLOWED)],
                         ids=["not allowed", "malformed", "one of each"])
def test_a_refused_declaration_is_handed_in_twice_and_the_decree_told_as_undone(player, steps, game_db, audit, bad):
    def rounds(given):
        items = given["items"]
        return [[("declare", {"items": [{"id": i["id"], "declaration": pay(100) if turn and i["text"] == "着户部拨银。" else declaration}
                                       for i in items]})] for turn, declaration in enumerate(bad)]

    script = ToolScript(rounds)
    brief = worlds(("沈阳无事。", {}), ("王嘉胤聚众。", {}))
    steps["work"], steps["world"] = script.model(), brief.model()
    player.night(decree("着设三边总制。"), decree("暗查三边。", handler="李若琏"), decree("着户部拨银。"))
    state = player.press()
    desk = state["desk"]
    # It is told as undone, by the emperor's answer, the errand's report or the news; everything beside it goes on.
    assert (state["failure"], [len(desk[section]) for section in ("echoes", "reports", "world", "waiting")]) == (None, [2, 1, 2, 1])
    assert [i["landed"] for given in brief.inputs for i in given["items"] if i["unhandled"]] == [[]]
    ledger = audit(game_db)
    assert [f["detail"]["actual"] for f in kinds(ledger, "received")] == [100]
    first = {k: v for r in script.results for k, v in r[0].items()}
    second = {k: v for r in script.results if len(r) > 1 for k, v in r[1].items()}
    undone = [(first[key], result) for key, result in second.items() if isinstance(result, dict) and result.get("unhandled")]
    assert [["next" in result for result in results] for results in undone] == [[True, False]] * 3
    assert {refused[0]["field"] if isinstance(refused, list) else refused["field"] for refused in (results[0]["refused"] for results in undone)} == {
        "declaration.facts[0].changes" if bad[0] is MALFORMED else "facts[0].create"}
    assert not [e for e in ledger["entities"] if e["key"] == "三边总制"]
    # What was last handed in, and why it was turned down, stays in the ledger beside the item, for the audit alone.
    kept = {f["entity_id"]: f["detail"]["result"] for f in kinds(ledger, "refused")}
    assert sorted(e["kind"] for e in ledger["entities"] if e["id"] in kept) == ["calendar", "decree", "decree"]
    assert [(json.loads(one["model_text"])["declaration"], json.loads(one["failure_point"])) for one in kept.values()] == [
        (bad[-1], undone[0][1]["refused"])] * 3
    assert {f["entity_id"] for f in kinds(ledger, "unhandled")} == set(kept)


@pytest.mark.parametrize("repair", [True, False, None], ids=["corrected", "wrong again", "left"])
def test_partial_batch_declare_leaves_unmentioned_items_unharmed(player, steps, game_db, audit, repair):
    draw = stock(audit(game_db), "节慎库") - 10

    def rounds(given):
        if given["items"][0]["kind"] == "天下事":
            return [[("declare", {"items": [{"id": given["items"][0]["id"], "declaration": {"facts": []}}]})]]
        opening, first, second, other = (i["id"] for i in given["items"])
        grant = pay(10)
        grant["facts"][0]["entity"] = "节慎库"
        start = pay(draw)
        start["facts"][0]["entity"] = "节慎库"
        # First call omits `second` and submits an invalid `first`; `second` stays cleanly in remaining.
        return [[("declare", {"items": [{"id": key, "declaration": d} for key, d in batch.items()]})] for batch in (
            {opening: start, other: pay(7), first: NOT_ALLOWED},
            {**({} if repair is None else {first: grant if repair else NOT_ALLOWED}), second: grant})]

    script = ToolScript(rounds)
    steps["work"] = script.model()
    player.night(*(decree(text) for text in ("先付旧欠。", "甲先取十两。", "乙后取十两。", "丙用另库。")))
    assert player.press()["failure"] is None
    court_front = next(g for g in script.inputs if len(g["items"]) == 4)
    opening, first, second, other = (i["id"] for i in court_front["items"])
    initial, final = next(r for r in script.results if opening in r[0])
    assert initial[opening]["recorded"] and initial[other]["recorded"] and "next" in initial[first]
    assert second not in initial
    assert final.get(first, {}).get("recorded", False) is bool(repair)
    assert final[second]["recorded"]
    assert [(r["paid"], r["limit_reason"]) for r in final[second]["result"] if "paid" in r] == [
        (0, "balance") if repair else (10, None)]
    ledger = audit(game_db)
    with sqlite3.connect(game_db) as connection:
        assert [row[0] for row in connection.execute("SELECT entity_id FROM facts WHERE kind='worked' ORDER BY position")] == [
            key.replace("-", "") for key in (opening, other, *((second, first) if repair is None else (first, second)))]
    assert [json.loads(f["detail"]["result"]["model_text"])["declaration"] for f in kinds(ledger, "refused")] == ([] if repair else [NOT_ALLOWED])
    assert [(f["detail"]["item_id"], f["detail"]["actual"]) for f in kinds(ledger, "received")] == [
        (opening, draw), (other, 7), *([(first, 10), (second, 0)] if repair else [(second, 10)])]


def briefed_cases(briefed):
    for message in briefed:
        context = request([message])["context"]
        yield from context.get("errands", [context.get("errand", context)])


@pytest.mark.parametrize("ask", ["", "魏忠贤产业如何处置"])
def test_a_secret_errand_reports_or_asks(player, steps, game_db, audit, ask):
    def standing(rows):
        return {row["key"]: {f: row["data"][f] for f in ("text", "status", "status_reason", "morale", "payment_order") if f in row["data"]}
                for row in rows}
    paid = ["宫廷_base", "内廷俸_base", "妃嫔_base", "军饷", {"entity_type": "affair", "entity": "暗查魏宅"}]
    # An errand's finds go on the case it opens and pays for, and on what open decrees deal with too.
    player.submit_facts([fact("affair", "魏宅积欠", "户部追欠。", True, text="户部追欠。", status="在办")])
    player.night(*[decree("着魏忠贤谢恩。", ["魏忠贤"]), decree("暗查魏忠贤产业。", ["魏忠贤"], handler="李若琏")][::-1 if ask else 1],
                 decree("再访南城。", handler="李若琏"))
    player.settle()
    secrets = [e["id"] for e in audit(game_db)["entities"] if e["kind"] == "decree" and e["data"]["secret"]]
    done = works(
        ({"id": secrets[0]}, {"ask": ask, "facts": [fact("affair", "暗查魏宅", "田宅寄名三处。", True,
                                  monthly_funding={"amount": 1, "account": "内库"}),
                                  fact("affair", "核田", "田册存案。", create=True) | {"discovered": True},
                                  fact("person", "魏忠贤", "产业在侄辈名下。", status="retired", status_reason="产业寄名侄辈"),
                                  fact("army", "京营", "京营有人代管田宅。", status="将官代管魏宅"),
                                  fact("affair", "魏宅积欠", "欠银另有去处。", text="欠银藏在侄辈宅中。")]}),
        ({"kind": "夜旨", "secret": False}, {"proposal": "内库支应", "facts": [fact("person", "魏忠贤", "入宫谢恩。"),
                          fact("person", "魏忠贤", "独闻追欠。") | {"affair": "魏宅积欠", "audience": "personal"},
                          fact("army", "京营", "京营陈列迎驾。", morale=50),
                          fact("account", "内库", "先付宫廷。", payment_order=paid)]}))
    later = works(({"secret": True}, {"ask": ask, "facts": [fact("person", "田尔耕", "名下另有银窖。")]}),
                  ({"secret": False, "kind": "夜旨"}, {"facts": [fact("army", "京营", "再次迎驾。", morale=51)]}))

    def rounds(given):
        if given["items"][0]["kind"] == "天下事":
            return works().rounds(given)
        # The errand looks a man up in the same call that works the open decrees beside it; an open one, what it owes and the errand's case.
        secret_ids = {i["id"] for i in given["items"] if i["secret"]}
        first, *rest = (done if given["items"][0]["kind"] == "夜旨" else later).rounds(given)
        first = [(name, {"items": sorted(args["items"], key=lambda row: row["id"] not in secret_ids)})
                 if name == "declare" else (name, args) for name, args in first]
        look = ("person", "田尔耕") if secret_ids else ("affair", ["魏宅积欠", "暗查魏宅"])
        return [[("read_records", dict(zip(("kind", "key"), look))), *first], *rest]

    work = ToolScript(rounds)
    chosen, briefed = [], []
    steps["work"] = work.model()
    steps["matters"] = replaying([
        ModelResponse(parts=[ToolCallPart("read_records", {"kind": kind, "key": key})
                             for kind, key in (("affair", "暗查魏宅"), ("person", "魏忠贤"), ("affair", "魏宅积欠"), ("account", "内库"), ("army", "京营"))]),
        json.dumps({"matters": [matter("内库支应", ["毕自严"], ("account", "内库"))]}), '{"matters": []}'], chosen)
    world = worlds()
    steps["world"] = world.model()
    steps["secret_report"] = replaying(lambda _: RECORDED_REPLIES["secret_report"], briefed)
    steps["petition"] = replaying(lambda _: RECORDED_REPLIES["petition"], briefed)
    desk = player.press()["desk"]
    assert len(desk["echoes"]) == 2 and not set(secrets).intersection(e["decree_id"] for e in desk["echoes"])
    # Titles are chosen without the errand's finds, given or looked up, but for what anyone sees of a man; the world still goes by them.
    given, looked = request(chosen), returns(chosen)
    assert [row["id"] for row in given["proposals"]] == [i["id"] for i in work.inputs[0]["items"] if i["kind"] == "夜旨" and not i["secret"]]
    assert looked[0]["status"] == "not_found"
    assert standing(row for found in looked[1:] for row in found["entities"]) == {
        "魏忠贤": {"status": "retired"}, "魏宅积欠": {"status": "在办"}, "京营": {"morale": 50}, "内库": {}}
    assert [f["detail"]["item_id"] for f in looked[1]["facts"] if f["kind"] == "changed"] == [given["proposals"][0]["id"]]
    assert [r["event"] for g in world.inputs for i in g["items"] for r in i["landed"] if r["key"] == "魏忠贤"] == ["changed"]
    # Nor does the account say, by its paying order or its payments, what the errand draws on it.
    assert not [f for f in looked[3]["facts"] if f["kind"] in ("changed", "payment_order") or f["detail"].get("recipient") == "暗查魏宅"]
    assert [m["id"] for m in world.inputs[0]["on_desk"]] == [m["id"] for m in desk["matters"] if not m["secret"]]
    assert "魏忠贤" not in world.inputs[0]["in_capital"]
    assert "world_activity" not in world.inputs[0]
    results = [*world.inputs[0]["landed"], *(r for i in world.inputs[0]["items"] for r in i["landed"])]
    assert [(r["kind"], r["key"]) for r in results if r.get("text") == "入宫谢恩。"] == [("person", "魏忠贤")]
    assert not {"产业在侄辈名下。", "独闻追欠。"} & {row.get("text") for row in results}
    assert standing(player.client.app.state.web.game.court.read.query("world", "account", "内库")["entities"]) == {"内库": {"payment_order": paid}}
    asked = [m["signers"] for m in desk["matters"] if m["secret"]]

    def check_cases():
        cases = {}
        for case in briefed_cases(briefed):
            if case.get("decree", {}).get("id") == secrets[0] and case["item_id"] != secrets[0]:
                cases[case["item_id"]] = case["affair"]["key"]
                previous = [f["entity_id"] for f in case["facts"] if f["detail"].get("date", {}).get("month") == 11]
                assert previous == ([case["item_id"]] if case["affair"]["key"] == "核田" else [])
        assert cases == {i["id"]: i["key"] for g in work.inputs if g["today"] == work.inputs[-1]["today"] for i in g["items"] if i["kind"] == "事务" and i["secret"]}
        if not ask:
            contexts = [request([m])["context"] for m in briefed]
            assert [c.get("last_month_report") for c in contexts if "errands" in c or "item_id" in c] == [
                None, RECORDED_REPLIES["secret_report"]]
            assert desk["reports"][0]["item_id"] in cases
            assert {case["item_id"] for case in briefed_cases(briefed) if "item_id" in case} == {*secrets, *cases}

    if not ask:
        assert len(desk["reports"]) == 1 and desk["reports"][0]["decree_id"] in secrets and not asked
        assert {case["item_id"] for case in briefed_cases(briefed) if "item_id" in case} == set(secrets)
        # No old decree is automatically worked again.
        player.answer()
        player.settle()
        player.night(decree("着魏忠贤守陵。", ["魏忠贤"]))
        desk = player.press()["desk"]
        assert [r["decree_id"] for r in desk["reports"]] == [secrets[0]]
        check_cases()
        assert_open(world.inputs, work, player)
        return
    # Its petition is the report; it is ruled apart from the open matter beside it.
    assert ([r["decree_id"] for r in desk["reports"]], asked) == ([secrets[-1]], [["李若琏"]])
    assert len(desk["matters"]) == 2
    # Neither the request nor who waits outside is anyone else's to know.
    told = player.client.app.state.web.game.court.read.facts(Officials(people=["黄立极"]), kind=("desk", "matter", "worked", "petition"))
    assert told and not [f for f in told if f.detail.get("section") == "waiting" or f.detail.get("secret")
                         or str(f.entity_id) in secrets]
    player.answer()
    player.settle()
    ruled = kinds(audit(game_db), "ruled")
    assert [f["detail"]["origin_ref"] for f in ruled if f["detail"]["secret"]] == [secrets[0]]
    assert {f["detail"]["matter_id"] for f in ruled} == {m["id"] for m in desk["matters"]}
    desk = player.press()["desk"]
    assert {i["kind"] for g in work.inputs for i in g["items"] if i["secret"]} == {"夜旨", "御批", "事务"}
    # Both affairs of the same order ask independently. Reopening must preserve both answers.
    check_cases()
    player.answer()
    player.reopen()
    ruled = {f["detail"]["source_item"]: f["detail"]["matter_id"] for f in kinds(audit(game_db), "ruled")
             if f["detail"].get("origin_ref") == secrets[0] and f["detail"]["source_item"] != secrets[0]}
    assert len(ruled) == 2
    work.rounds = works().rounds
    steps["matters"] = matters()
    assert player.press()["failure"] is None
    assert_open(world.inputs, work, player)
    assert {i["source_item"]: (i["matter_id"], i["handler"]) for g in work.inputs if g["today"] == work.inputs[-1]["today"]
            for i in g["items"] if i.get("decree_id") == secrets[0]} == {
        item: (matter_id, "李若琏") for item, matter_id in ruled.items()}
    assert {p["id"] for g in work.inputs if g["today"] == work.inputs[-1]["today"] for i in g["items"] for p in i.get("petitions", [])} == {
        p["id"] for m in desk["matters"] for p in m["petitions"]}


def assert_open(answers: list[dict], work: ToolScript, player: Player) -> None:
    """Answers receive only their own open business, not the world reader's lookups."""
    read = player.client.app.state.web.game.court.read
    secret = {i["id"] for g in work.inputs for i in g["items"] if i["secret"]}
    for identity in ("open", Officials(people=["黄立极"])):
        assert secret.isdisjoint(str(e.id) for e in read.entities(identity, kind="decree"))
    assert {item["id"] for given in answers for item in given["items"]} == {
        i["id"] for g in work.inputs for i in g["items"] if not i["secret"] and i["kind"] != "天下事"}
    for given in answers:
        rows = [*given["linked"]["state"], *(row for item in given["items"] for row in item["landed"])]
        assert {row["key"] for row in rows if row["kind"] != "decree"} <= {"京营", "魏忠贤", "魏宅积欠", "内库", "毕自严"}
        assert not [row for row in given["linked"]["state"] if {"status_reason", "payment_order"} & row["data"].keys()
                    or (row["key"], *(row["data"].get(f) for f in ("status", "text"))) not in {
                        ("京营", None, None), ("魏忠贤", "retired", None), ("魏宅积欠", "在办", None), ("内库", None, None), ("毕自严", "offstage", None)}]


def test_the_writer_chooses_what_to_report_from_the_items_given(player, steps):
    player.night(decree("陕西赈灾。"), decree("乙旨。"))
    asked = []

    def brief(messages):
        asked.append([i["id"] for i in request(messages)["items"]])
        cited = [str(uuid4()), asked[0][0]] if len(asked) == 1 else asked[0][:1]
        return echoed({"items": [{"id": id} for id in cited]}, together=True)

    steps["world"] = replaying(brief)
    desk = player.press()["desk"]
    # An item nobody gave him is sent back; one he leaves out is not.
    assert (len(asked), len(asked[0])) == (2, 2)
    assert desk["filled"] and [e["decree_id"] for e in desk["echoes"]] == asked[0][:1]


def test_a_closed_affair_comes_back_only_while_it_holds_silver(player, steps):
    def grant(name):
        remit = pay(3)["facts"][0]
        remit["changes"][0]["counterpart"] = {"entity_type": "affair", "entity": name}
        return remit

    places = {"京案": {}, "远案": {"region": "云南"}, "空案": {}}
    player.submit_facts([*(fact("affair", name, create=True, **place) for name, place in places.items()), grant("京案"), grant("远案")])
    player.night(decree("核员"))
    work = works(({"kind": "夜旨"}, {"facts": [fact("affair", name, create=name == "新案", status="往事") for name in (*places, "新案")]}),
                 ({"key": "京案", "months_open": 2}, {"facts": [pay(3)["facts"][0] | {"entity_type": "affair", "entity": "京案"}]}))
    steps["work"] = work.model()
    steps["world"] = replaying(lambda m: echoed({"items": []}))
    read = player.client.app.state.web.game.court.read
    given = []
    for _ in range(3):
        on_the_road = [t.data["taels"] for t in read.entities("audit", kind="transfer") if t.data["transit_to"]]
        start = len(work.inputs)
        desk = player.press()["desk"]
        # Nothing was reported of any of it, and the desk is complete all the same.
        assert desk["filled"] and not desk["echoes"]
        given.append(({i["key"] for group in work.inputs[start:] for i in group["items"] if i["kind"] == "事务"}, on_the_road))
    assert given == [(set(places), [3]), ({"京案", "远案"}, [3]), ({"远案"}, [3])]


def test_what_the_work_leaves_out_is_not_asked_for_again(player, steps, game_db, audit):
    player.submit_facts([fact("affair", "北案", create=True)])
    player.night(decree("甲旨。"), decree("乙旨。"))
    stray = str(uuid4())
    work = ToolScript(lambda given: [[("declare", {"items": [{"id": id, "declaration": {"facts": []}} for id in (i["id"], stray)]})]
                                     for i in given["items"] if i.get("text") == "甲旨。"])
    brief = worlds()
    steps["work"], steps["world"] = work.model(), brief.model()
    state = player.press()
    assert state["failure"] is None and state["desk"]["filled"]
    ledger = audit(game_db)
    done, left = (next(e["id"] for e in ledger["entities"] if e["data"].get("text") == text) for text in ("甲旨。", "乙旨。"))
    # An item the front was not given is refused.
    assert [(r[done].get("recorded"), "refused" in r[stray]) for round_ in work.results for r in round_] == [(True, True)]
    # A decree passed over is told as undone; an affair with nothing to tell is simply not mentioned.
    assert {f["entity_id"] for f in kinds(ledger, "unhandled")} == {left}
    assert {i["id"]: i["unhandled"] for given in brief.inputs for i in given["items"]} == {done: False, left: True}
    player.press()
    assert [i["key"] for given in work.inputs for i in given["items"] if i["kind"] == "事务"] == ["北案"] * 2


def test_one_writer_answers_the_items_and_tells_the_rest_of_the_world(player, steps):
    player.night(decree("拨银入内库。"))
    steps["work"] = works(({"kind": "夜旨"}, pay(3)), ({"kind": "天下事"}, pay(7) | {"proposal": "边饷请裁。"})).model()
    steps["matters"] = matters(matter("边饷", ["毕自严"]))
    brief = worlds(("沈阳有调马的动静。", {}))
    steps["world"] = brief.model()
    desk = player.press()["desk"]
    given, = brief.inputs
    # What came of an item stands with it; the rest of the month's news stands apart.
    assert [r["received"] for r in given["landed"] if r["event"] == "received"] == [7]
    assert [m["title"] for m in given["on_desk"]] == ["边饷"]
    assert [e["decree_id"] for e in desk["echoes"]] == [i["id"] for i in given["items"]]
    assert ([n["line"] for n in desk["world"]], len(desk["waiting"])) == (["沈阳有调马的动静。"], 1)
    receipt, = [r for item in given["items"] for r in item["landed"] if r["event"] == "received"]
    assert receipt["received"] == 3 and not receipt.get("text")
    purse = next(row for row in given["linked"]["state"] if row["key"] == "内库")
    assert [r["text"] for r in purse["recent"] if r["kind"] == "收款"] == ["7两"]


def test_affair_keeps_the_balance_not_the_old_decree(player, steps, game_db, audit):
    remit = pay(3)["facts"][0]
    remit["changes"][0]["counterpart"] = {"entity_type": "affair", "entity": "赈银"}
    spend = pay(10)["facts"][0] | {"entity_type": "affair", "entity": "赈银"}
    player.night(decree("开案"), decree("另旨"))
    player.settle()
    issued = next(e["id"] for e in audit(game_db)["entities"] if e["kind"] == "decree")
    work = works(({"id": issued}, {"facts": [fact("affair", "赈银", create=True, theater="西北"), remit, fact("affair", "核员", create=True)],
                          "decree_events": [{"kind": "completed", "text": "款到。"}]}),
                 ({"key": "赈银"}, {"facts": [spend, fact("affair", "赈银", "分领。" * 16000, status="往事")]}))
    steps["work"] = work.model()
    assert len(player.press()["desk"]["echoes"]) == 2
    player.reopen()
    world = worlds()
    steps["world"] = world.model()
    assert len(player.press()["desk"]["echoes"]) == 2
    results = [r for given in world.inputs for item in given["items"] for r in item["landed"]]
    assert [(r["asked"], r["paid"], r["limit_reason"]) for r in results if "asked" in r] == [(10, 3, "balance")]
    assert [r["received"] for r in results if "received" in r] == [3]
    # The writer is told of each payment once, with the item it belongs to.
    assert not [r for r in world.inputs[0]["landed"] if "paid" in r or "received" in r]
    assert len(player.press()["desk"]["echoes"]) == 1
    items = [i for g in work.inputs for i in g["items"] if i["kind"] == "事务"]
    assert [(i["key"], i["remaining_taels"], i["months_open"]) for i in items] == [("赈银", 3, 1), ("核员", 0, 1), ("核员", 0, 2)]
    assert [i["started"] for i in items] == [{"year": 1627, "month": 11}] * 3
    ledger = audit(game_db)
    assert [f["detail"]["actual"] for f in kinds(ledger, "received")] == [3, 3]
    assert all("remaining_taels" not in e["data"] for e in ledger["entities"] if e["kind"] == "affair")


class Silent(Exception):
    pass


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


STAGES = ["settlement", "item", "activity", "matters", "petition", "world", "report"]


@pytest.mark.parametrize("stage", STAGES)
def test_a_month_broken_anywhere_goes_on_from_there(player, steps, game_db, audit, stage):
    steps["matters"] = matters(
        matter("内库支应", ["毕自严"], ("account", "内库")), matter("安抚朝臣", ["黄立极"], ("person", "黄立极")))
    work = works(({"secret": False, "kind": "夜旨"}, pay(300000)), ({"kind": "天下事"}, {
        **pay(3), "proposal": "内库支应与安抚朝臣请裁。",
        "reports": [{"entity_type": "person", "entity": "黄立极", "text": "朝廷议饷。", "audience": "public"}],
    }))
    steps["work"] = work.model()
    steps["world"] = worlds(("沈阳有调马的动静。", {}), ("王嘉胤聚众。", {})).model()
    if stage == "item":
        def disconnect(messages):
            items = request(messages)["items"]
            assert items[0]["kind"] == "夜旨"
            if response := returns(messages):
                first, second = items[0]["id"], items[1]["id"]
                assert response[0][first]["recorded"] and "next" in response[0][second]
                return Silent("host lost")
            return ModelResponse(parts=[ToolCallPart("declare", {"items": [
                {"id": items[0]["id"], "declaration": pay(300000)},
                {"id": items[1]["id"], "declaration": MALFORMED}]})])
        steps["work"] = replaying(disconnect)
    if stage in ("matters", "petition", "report", "world"):
        name = {"report": "secret_report"}.get(stage, stage)
        steps[name] = lost_once(steps[name])
    player.night(decree("着户部拨银。"), decree("暗查魏忠贤产业。", handler="李若琏"))
    player.settle()
    triggers = {"settlement": "NEW.kind='month_accounts'",
                "activity": "NEW.kind='world_activity'"}
    if stage in triggers:
        with sqlite3.connect(game_db) as connection:
            connection.execute(f"CREATE TRIGGER broken BEFORE INSERT ON facts WHEN {triggers[stage]} "
                               "BEGIN SELECT RAISE(ABORT, 'injected'); END")
    stopped = player.press()
    assert stopped["failure"] is not None and stopped["face"] == "month"
    assert stopped["date"]["month"] == 11
    if stage == "settlement":
        assert [f["detail"]["actual"] for f in kinds(audit(game_db), "received")] == [300000]
    shown = stopped["desk"]
    assert not shown["filled"]
    if stage not in triggers:
        assert stopped["failure"]["payload"]["type"] == "Silent"
    with sqlite3.connect(game_db) as connection:
        connection.execute("DROP TRIGGER IF EXISTS broken")
    if stage == "item":
        steps["work"] = work.model()
    # Rebuild the batch, verdict and missing authors from disk. The other failures use in-place retry.
    if stage in ("item", "activity", "petition", "report"):
        assert player.reopen()["desk"] == shown
    assert player.act("retry") == 204
    done = player.settle()
    assert (done["failure"], done["date"]["month"], done["desk"]["filled"]) == (None, 11, True)
    # Whatever was on the desk stays word for word; the money moved once.
    for section in ("echoes", "world", "waiting", "reports"):
        assert done["desk"][section][:len(shown[section])] == shown[section]
    assert done["desk"]["rumour"]
    assert shown["rumour"] == (None if stage in ("item", "settlement", "activity") else done["desk"]["rumour"])
    assert [len(done["desk"][k]) for k in ("echoes", "reports", "matters", "world", "waiting")] == [1, 1, 2, 2, 1]
    assert [p["signer"] for m in done["desk"]["matters"] for p in m["petitions"]] == ["毕自严", "黄立极"]
    ledger = audit(game_db)
    assert [f["detail"]["actual"] for f in kinds(ledger, "received")] == [300000, 3]
    assert [len(kinds(ledger, k)) for k in ("month_accounts", "advanced", "deliberation", "world_activity", "matters_set")] == [1] * 5
    if stage == "item":
        assert [[i["kind"] for i in batch["items"]] for batch in work.inputs] == [["夜旨"], ["天下事"]]
    elif stage == "activity":
        assert [i["kind"] for i in work.inputs[-1]["items"]] == ["天下事"]
    else:
        assert len(work.inputs) == 2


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


@pytest.mark.parametrize("silences", [1, 3])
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
    assert (asked.count("毕自严"), asked.count("黄立极")) == (min(silences + 1, 3), int(silences < 3))
    assert [len(state["desk"][k]) for k in ("world", "waiting")] == [0, 1]
    if silences == 3:
        assert state["failure"]["payload"]["type"] == "TimeoutError"
        player.act("retry")
        state = player.settle()
    assert (state["failure"], state["desk"]["delayed"]) == (None, [])
    assert {p["signer"] for p in state["desk"]["matters"][0]["petitions"]} == {"毕自严", "黄立极"}


def test_delayed_brief_retries_together_while_the_desk_fills(player, steps, game_db, audit, monkeypatch):
    asked, delayed, told = [], asyncio.Event(), asyncio.Event()

    def written(event):
        return event["event"] == "desk" and any(m["petitions"] for m in event["data"]["matters"])

    async def review(messages):
        given = request(messages)
        asked.append([item["id"] for item in given["items"]])
        if len(asked) == 1:
            await silence(monkeypatch)
        if len(asked) == 2:
            delayed.set()
            await told.wait()
            raise Silent("host lost")
        return echoed(given, together=True)

    async def petition(_):
        await delayed.wait()
        return RECORDED_REPLIES["petition"]

    steps["world"], steps["petition"] = replaying(review), replaying(petition)
    steps["matters"] = matters(matter("边饷", ["毕自严"]))
    player.night(decree("陕西赈灾。"), decree("乙旨。"), decree("丙旨。"))
    with events(player, lambda e: told.set() if written(e) else None) as seen:
        stopped = player.press()
    first = next(e["data"] for e in seen if written(e))
    assert (first["delayed"], first["echoes"]) == (["echo"], [])
    assert not stopped["desk"]["filled"] and stopped["failure"]["payload"]["type"] == "Silent"
    assert player.reopen()["desk"] == stopped["desk"]
    assert player.act("retry") == 204
    finished = player.settle()["desk"]
    assert finished["filled"] and [e["decree_id"] for e in finished["echoes"]] == [asked[-1][0]]
    ledger = audit(game_db)
    assert [f["detail"]["folded"] for f in kinds(ledger, "desk") if f["detail"]["section"] == "echo"] == [asked[-1][1:]]
    assert list(map(set, asked)) == [{e["id"] for e in ledger["entities"] if e["kind"] == "decree"}] * 3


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
        return '{"decrees": []}'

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


@pytest.mark.parametrize("interim", [False, True])
def test_rejected_decree_still_costs_real_silver(player, steps, game_db, audit, interim):
    steps["deliberation"] = replaying([REJECTED])
    steps["work"] = works(({"kind": "夜旨"}, pay(100))).model()
    player.night(decree("着户部核实军饷。", ["黄立极"], interim=interim))
    assert player.press()["failure"] is None
    ledger = audit(game_db)
    assert not kinds(ledger, "landed")
    assert [r["detail"]["actual"] for r in kinds(ledger, "received")] == [100]


def test_matters_sees_only_open_state_for_proposals(player, steps, game_db, audit):
    def submission(item):
        if item["secret"]:
            refs = [("person", "田尔耕")]
            facts = [fact("affair", "暗查魏宅", "田宅寄名三处。", create=True)]
            proposal = ""
        elif item["kind"] == "天下事":
            refs = [("army", "京营"), ("office", "兵部尚书"), ("affair", "暗查魏宅"), ("person", "查无此人")]
            facts, proposal = [], "京营欠饷请裁。"
        else:
            refs = [("person", "魏忠贤")]
            facts, proposal = [fact("person", "魏忠贤", "入宫谢恩。")], "魏忠贤去留请裁。"
        return {"id": item["id"], "declaration": {"facts": facts}, "proposal": proposal,
                "proposal_about": [{"entity_type": kind, "entity": name} for kind, name in refs]}

    chosen = []
    steps["work"] = ToolScript(lambda given: [[("declare", {"items": [submission(i) for i in given["items"]]})]]).model()
    steps["matters"] = replaying(['{"matters": []}'], chosen)
    player.night(decree("着魏忠贤谢恩。", ["魏忠贤"]), decree("暗查魏宅。", handler="李若琏"))
    assert player.press()["failure"] is None
    ledger = audit(game_db)
    assert any(e["key"] == "暗查魏宅" for e in ledger["entities"])
    public, = [f["detail"] for f in kinds(ledger, "worked") if not f["detail"]["secret"]]
    secret, = [f["detail"] for f in kinds(ledger, "worked") if f["detail"]["secret"]]
    assert "proposal_about" not in secret
    assert public["proposal_about"] == [["person", "魏忠贤"]]
    assert kinds(ledger, "world_activity")[0]["detail"]["proposal_about"][0] == ["army", "京营"]
    given = request(chosen)
    state = {row["key"]: row for row in given["linked"]["state"]}
    seat = state.pop('["兵部尚书", ""]')
    assert seat["kind"] == "incumbency"
    assert seat["data"]["holders"] == ["崔呈秀"]
    assert set(state) == {"魏忠贤", "京营"}
    assert any(item["kind"] == "实况" and "入宫谢恩" in item["text"] for item in state["魏忠贤"]["recent"])
    assert "暗查魏宅" not in str(given)


def test_petition_option_disbursement():
    option = PetitionOption(title="两库合拨", note="补饷。")
    assert option.cost_wan == {}
    assert PetitionOption(title="两库合拨", note="补饷。", cost_wan={"国库": 10, "内库": 0.25}).cost_wan == {
        "国库": 10, "内库": 0.25}
    for invalid in (0, -1, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            PetitionOption(title="拨饷", note="补饷。", cost_wan={"国库": 1, "内库": invalid})
