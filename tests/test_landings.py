"""Medium: what a month's declarations do to the ledger, month after month, through HTTP actions."""

import json

import pytest
from pydantic_ai.messages import ModelResponse, ToolCallPart, ToolReturnPart

from ming.middle.fields import FIELDS_BY_KIND
from ming.middle.view import Officials
from tests.desk_models import decree, ordered, request, submit, works
from tests.recorded import ENGINEERING, GARRISON_LOSS, GUOKU_ORDER, RECORDED, RECORDED_REPLIES, REPLAY_TREASURY
from tests.test_court import record_results, replaying
from tests.test_desk import player

__all__ = ["player"]
FUNDED_AFFAIRS = (
    ("陕西专款", "国库", "funded_affair"), ("军饷", "国库", "funded_army"),
    ("官俸_base", "国库", "funded_salary"), ("官俸_base", "内库", "funded_private_salary"),
)


@pytest.mark.parametrize("game_db", ["funded_affair"], indirect=True)
def test_affair_status_decides_what_the_emperor_reads(player, game_db, audit):
    """ADR 0154, 0159 2026-12-09: the model records 往事; the emperor reads the other affairs by name and status, in birth order."""
    def affair(name, create=False, status=None):
        changes = [] if status is None else [{"field": "status", "value": status}]
        return {"entity_type": "affair", "entity": name, "create": create, "changes": changes, "text": name}

    def shown():
        return [(e["key"], e["data"]) for e in player.client.get("/records").json()["entities"] if e["kind"] == "affair"]

    months = [[affair("辽东募兵", create=True), affair("陕西专款", status="往事")], [affair("陕西专款", status="在办")]]
    views = [shown()]
    for facts in months:
        player.submit_facts(facts)
        assert player.press()["failure"] is None
        views.append(shown())
    assert views == [
        [("陕西专款", {})],
        [("辽东募兵", {})],
        [("陕西专款", {"status": "在办"}), ("辽东募兵", {})],
    ]


def assert_commissioner(ledgers):
    """Only the commissioner's seat ever changes hands: neighbours and each commissioner's own post stay."""
    posts = [("督师", "蓟辽"), ("兵部尚书", ""), ("南京兵部尚书", ""), ("经略", "蓟辽"), ("总督", "蓟辽")]
    seats = [{(e["data"]["office"], e["data"]["territory"]): e["data"]["holders"]
              for e in ledger["entities"] if e["kind"] == "incumbency"} for ledger in ledgers]
    assert [[month.get(post) for post in posts] for month in seats] == [
        [commissioner, ["孙承宗"], ["王在晋"], ["王之臣"], ["刘诏"]] for commissioner in (None, ["孙承宗"], ["王在晋"], [])
    ]


def assert_relief(ledgers):
    """An affair pays people and places in full up to its own balance; armies and fiscal items keep the purpose caps.

    Arrears fall only as each payment is distributed, and a payment belongs to the affair that pays it.
    """
    ledger = ledgers[-1]
    names = {e["id"]: e["key"] for e in ledger["entities"]}
    relief, supply, follow_up, garrison = "陕西赈务", "关宁补饷", "续解关宁", "关宁军 / 宁锦防线"
    assert [next(e["data"]["arrears"] for e in month["entities"] if e["key"] == garrison) for month in ledgers] == pytest.approx(
        [60 + GARRISON_LOSS, 60 + 2 * GARRISON_LOSS, 40 + 3 * GARRISON_LOSS, 0])
    receipts = [(names[f["entity_id"]], f["detail"]) for f in ledger["facts"] if f["kind"] == "received"]
    payoff = next(d["actual"] for name, d in receipts if name == garrison and d["source"] == follow_up and d["nominal"] == 300000)
    assert payoff == pytest.approx((10 + 3 * GARRISON_LOSS) * 10_000, abs=1e-8)
    assert [(d["source"], d["purpose"], d["nominal"], d["actual"], d["limit_reason"]) for name, d in receipts if name == garrison] == [
        (supply, "补欠", 200000, 200000, None), (supply, "补欠", 400000, 300000, "balance"),
        (follow_up, "补欠", 300000, payoff, "obligation"), (follow_up, "补欠", 1000, 0, "obligation"),
        (follow_up, "当月饷", 900000, 144000, "obligation"),
    ]
    assert sorted((d["source"], name, d["purpose"] or "", d["nominal"], d["actual"], d["limit_reason"] or "")
                  for name, d in receipts if name != garrison) == sorted([
        ("内库", relief, "专项", 300000, 300000, ""),
        (relief, "陕西延安府", "", 90000, 90000, ""), (relief, "陕西", "", 60000, 60000, ""),
        (relief, "陕西·流民", "", 50000, 50000, ""), (relief, "陕西庆阳府", "", 150000, 100000, "balance"),
        ("国库", supply, "", 550000, 550000, ""), ("国库", follow_up, "专项", 2000000, 2000000, ""),
        (supply, "蓟镇兵", "犒赏", 20000, 20000, ""), (supply, "工程_base", "专项", 30000, 30000, ""),
        (supply, "工程_base", "补欠", 1000, 0, "obligation"), (follow_up, "工程_base", "当月饷", 900000, ENGINEERING * 10000, "obligation"),
    ])
    assert all(names[d["affair_id"]] == d["source"] for _, d in receipts if d["source"] in {relief, supply, follow_up})
    assert sorted((names[f["entity_id"]], f["detail"]["actual"]["taels"]) for f in ledger["facts"]
                  if f["kind"] == "changed" and "taels" in f["detail"]["actual"]) == sorted([
        ("内库", -300000), ("国库", -550000), ("国库", -2000000),
        (relief, -90000), (relief, -60000), (relief, -50000), (relief, -100000),
        (supply, -20000), (supply, -30000), (supply, -200000), (supply, 0), (supply, -300000),
        (follow_up, -payoff), (follow_up, 0), (follow_up, -144000), (follow_up, -ENGINEERING * 10000)])


def assert_whereabouts(ledgers):
    """A person may be in a prefecture or county; mileage stays between great regions and only 京师 awaits audience."""
    people = [{e["key"]: e["data"] for e in ledger["entities"] if e["kind"] == "person"} for ledger in ledgers]
    assert [(month["杨嗣昌"]["location"], month["杨嗣昌"]["waiting_audience"]) for month in people] == [
        ("蓟州遵化县", False), ("京师", True), *[("京师", False)] * 4]
    names = {e["id"]: e["key"] for e in ledgers[-1]["entities"]}
    assert sorted((names[f["entity_id"]], f["detail"]["destination"], f["detail"]["distance"], tuple(f["detail"]["arrival_date"].values()))
                  for f in ledgers[-1]["facts"] if f["kind"] == "departed") == sorted([
        ("袁崇焕", "辽东宁远", 7435, (1627, 12, 29)), ("杨嗣昌", "蓟州遵化县", 0, (1627, 10, 20)),
        ("来宗道", "蓟州遵化县", 0, (1627, 10, 20)), ("张瑞图", "朝鲜", 3500, (1627, 12, 19)),
        ("王之臣", "京师", 930, (1627, 12, 5)), ("杨嗣昌", "京师", 0, (1627, 11, 3)), ("王绍徽", "北直隶", 0, (1627, 11, 3)),
        ("来宗道", "陕西西安府", 2650, (1628, 2, 4)), ("施凤来", "陕西西安府", 2650, (1628, 2, 4)),
        ("李国普", "沈阳 / 辽阳", 1700, (1628, 2, 10)),
    ])
    assert [e["data"]["territory"] for e in ledgers[0]["entities"]
            if e["kind"] == "incumbency" and e["data"]["holders"] == ["郭允厚"] and e["data"]["office"] == "巡抚"] == ["北直隶"]


def summon(player, steps, people):
    """Call everyone to the hall, each with the whereabouts that keep them out, or None when in the capital."""
    admitted = [name for name, away in people.items() if away is None]
    received = []
    steps["scene"] = replaying([
        ModelResponse(parts=[ToolCallPart("set_hall", {"add": names, "remove": []}, tool_call_id=call)])
        for call, names in (("all", list(people)), ("present", admitted))
    ] + ["done"], received)
    assert (player.act("open"), player.act("say", words="宣诸臣入殿。")) == (204, 204)
    results = {p.tool_call_id: p.model_response_object() for m in received for p in m.parts if isinstance(p, ToolReturnPart)}
    assert {f["name"]: f["location"] for f in results["all"]["failures"]} == {name: away for name, away in people.items() if away}
    assert results["present"]["ok"] is True
    assert set(admitted) <= set(player.state["night"]["hall"])
    steps["NightDeclaration"] = replaying([(RECORDED / "night_empty.txt").read_text()])
    assert player.act("dismiss") == 204
    player.settle()


MONTH_LANDINGS = {
    "whereabouts": (assert_whereabouts, [
        ("facts[0].changes[0].value", {"territory": {"临安府宁远州": ["宁远州", "宁远", "云南临安府宁远州"], "辽东宁远": ["宁远"]}}),
        ("facts[0].changes[0].value", {"territory": ["京师", "北直隶"]}),
        ("facts[0].changes[0].value", {"catalogue": ["region", "territory"]}),
        ("facts[0].changes[0].value", {"catalogue": ["region", "territory"], "region": {"沈阳 / 辽阳": []}, "territory": {"辽东都司沈阳中卫": ["沈阳中卫"]}}),
        ("facts[0].changes[0].value", {"catalogue": ["region", "territory"]}),
        ("facts[0].changes[0].value", {"catalogue": ["region", "territory"], "region": {"南直隶 / 南京": []},
                                       "territory": {"京师": ["北京"], "南京": ["南直隶"], "承天府京山县": ["京山县", "京山", "湖广承天府京山县"]}}),
    ]),
    "relief": (assert_relief, [
        ("facts[2].changes[0].counterpart.entity", {"status": "not_found", "tool": "read_records"}),
        ("facts[1].changes[0].counterpart", {"entity_type": [kind for kind in FIELDS_BY_KIND if kind != "affair"], "entity": "收方正名"}),
        ("facts[0].changes[0].purpose", ["补欠", "当月饷", "犒赏", "专项"]),
        ("facts[0].changes[0].purpose", ["补欠", "当月饷", "犒赏", "专项"]),
    ]),
    "commissioner": (assert_commissioner, [
        ("facts[0].entity", {"status": "office_not_found", "territories": [], "pairs": []}),
        ("facts[0].entity", {"status": "territory_required", "territories": [], "pairs": []}),
    ]),
}


@pytest.mark.parametrize("game_db", ["opening_db"], indirect=True)
@pytest.mark.parametrize("case", MONTH_LANDINGS)
def test_corrected_month_declarations_land(player, game_db, steps, audit, case):
    """#2102: each month, on a reopened save, hands in one refused declaration, reads why, and lands the corrected one."""
    check, refusals = MONTH_LANDINGS[case]
    feedback, ledgers = [], []
    for month in json.loads((RECORDED / "month_landings.json").read_text())[case]:
        player.reopen()
        feedback.extend(submit(player.client, *({"facts": month[key]} for key in ("refused", "landed") if key in month)))
        assert player.press()["failure"] is None
        ledgers.append(audit(game_db))
        if "summon" in month:
            summon(player, steps, month["summon"])
    assert [(f["field"], f["expected"]) for f in feedback] == refusals
    assert all("current" in f and f["action"] for f in feedback)
    assert not [f for f in ledgers[-1]["facts"] if f["kind"] == "unhandled"]
    check(ledgers)


def test_landing_army_pay_survives_previous_month_close(player, steps):
    read = player.client.app.state.web.game.court.read
    army = "关宁军 / 宁锦防线"
    october = read.calendar().data
    steps["work"] = ordered({"facts": [{
        "entity_type": "account", "entity": "内库", "create": False, "text": "拨关宁军当月饷十四万四千两",
        "changes": [{"field": "taels", "value": -144000, "purpose": "当月饷",
                     "counterpart": {"entity_type": "army", "entity": army}}],
    }]}).model()
    player.night(decree("内库发关宁军当月饷。"))
    state = player.press()
    assert state["failure"] is None
    november = state["date"]
    assert (october["month"], november["month"]) == (10, 11)
    target, = read.entities("audit", kind="army", key=army)
    payment, = read.facts("audit", entity_id=target.id, kind="monthly_payment", date=october)
    assert payment.detail["prior_paid"] == 0
    assert payment.detail["paid"] == 14.4
    assert target.data["arrears"] == pytest.approx(60 + GARRISON_LOSS)
    assert target.data["month_paid"] == {"date": november, "amount": 14.4}

    player.night()
    assert player.press()["failure"] is None
    payment, = read.facts("audit", entity_id=target.id, kind="monthly_payment", date=november)
    assert payment.detail["prior_paid"] == 14.4
    assert payment.detail["paid"] == payment.detail["unpaid"] == 0


def press_and_reconcile(player, account, resume):
    before = player.state["treasury"][account]
    state = player.press()
    if resume:
        assert state["failure"] is not None and state["date"]["month"] == 11
        player.reopen()
        assert player.act("retry") == 204
    else:
        assert state["failure"] is None
        detail = state["treasury_detail"][account]
        assert detail["net"] == round((state["treasury"][account] - before) / 10000, 2)


@pytest.mark.parametrize("case,game_db", [
    pytest.param((case, *FUNDED_AFFAIRS[0][:2]), FUNDED_AFFAIRS[0][2] if case in {"regular", "reduce", "stop", "reorder"} else "opening_db", id=case)
    for case in ("regular", "until", "factor", "defer", "reduce", "stop", "reorder", "shortage", "resume")
] + [pytest.param(("reorder", *source[:2]), source[2], id=f"reorder-{source[0]}-{source[1]}") for source in FUNDED_AFFAIRS[1:]]
  + [pytest.param(("switch", *FUNDED_AFFAIRS[2][:2]), FUNDED_AFFAIRS[2][2], id="switch-官俸_base")], indirect=["game_db"])
def test_month_pays_affair_from_declaration_month(player, game_db, steps, audit, case):
    case, name, account = case
    # The until case names the treasury by its opening alias; it lands on the ledger key.
    funding = {"amount": 500000, "account": "太仓" if case == "until" else account, **({"until": {"year": 1628, "month": 1}} if case == "until" else {})}
    shared = case in {"regular", "reduce", "stop", "reorder", "switch"}
    declaration = {"facts": [] if shared else [{"entity_type": "affair", "entity": name, "create": True, "changes": [{"field": "monthly_funding", "value": funding}], "text": "每月拨五十万两"}]}
    if case in {"factor", "defer"}:
        declaration["facts"][0]["changes"].append({"field": "payment_policy", "value": {case: 0.5, "until": {"year": 1627, "month": 11}}})
    if case == "shortage":
        funding["amount"] = 100000000
        # Set up after the one that takes all there is, and put before it in the order.
        declaration["facts"].append({"entity_type": "affair", "entity": "先付专款", "create": True, "changes": [{"field": "monthly_funding", "value": {"amount": 10000, "account": "国库"}}], "text": "每月拨一万两"})
        declaration["facts"].extend({"entity_type": "account", "entity": source, "create": False, "changes": [{"field": "taels", "value": -taels, "counterpart": {"entity_type": "account", "entity": into}}], "text": "移库"}
                                    for source, taels, into in (("国库", 3100000, "内库"), ("内库", 30, "国库")))
        declaration["facts"].append({"entity_type": "account", "entity": "国库", "create": False, "changes": [{"field": "payment_order", "value": [
            *reversed(GUOKU_ORDER), *({"entity_type": "affair", "entity": fund} for fund in ("先付专款", name))]}], "text": "改序"})
    if case == "resume":
        steps["matters"] = replaying([TimeoutError(), *[RECORDED_REPLIES["matters"]] * 3])
    # What each press pays, and for which month: the first as it lands, so the next press, closing that month, pays nothing.
    # A restarted fund lands before settlement. No payment is backdated to the lapsed month.
    expected = {"factor": [[(11, 25)], [], [(12, 50)]], "defer": [[(11, 25)], [], [(12, 50)]], "reduce": [[(11, 50)], [], [(12, 20)]],
                "until": [[(11, 50)], [], [(12, 50)], [(1, 50)], [(3, 50)]],
                "stop": [[(11, 50)], [], [(1, 50)]]}.get(case, [[(11, 50)], [], [(12, 50)]])
    for index in range(len(expected)):
        # Session nodes run the first month from the opening through HTTP;
        # every branch asserts that same immutable result.
        if index != 0 or not shared:
            work = ordered({**declaration, "proposal": name if case == "resume" else ""})
            steps["work"] = work.model()
            player.night(*([decree("专款着照办。")] if declaration["facts"] else []))
            press_and_reconcile(player, account, case == "resume" and index == 0)
            # A fund just set up, or set up again after it lapsed, is paid at once, and those who write of it are told so; one the month already owed for is not.
            reported = [r for results in work.results for batch in results for result in batch.values() for r in result.get("result", ())]
            payments = [r for r in reported if r["event"] == "monthly_payment" and r["key"] == name]
            assert [r["date"]["month"] for r in payments] == [month for month, _ in expected[index] if month == player.state["date"]["month"]]
            assert all(r["received"] == r["paid"] and r["limit_reason"] == {"shortage": "balance", "defer": "policy"}.get(case)
                       for r in payments)
            assert [abs(r["paid"]) for r in reported if r["key"] == "内库" and "paid" in r] == ([30] if case == "shortage" and index == 0 else [])
        assert player.settle()["failure"] is None
        ledger = audit(game_db)
        rows = {(e["kind"], e["key"]): e["data"] for e in ledger["entities"]}
        assert {f["entity_id"] for f in ledger["facts"] if f["kind"] == "monthly_payment"} >= {
            e["id"] for e in ledger["entities"] if e["kind"] == "fiscal" and e["data"].get("direction") == "expense" and e["data"].get("account")
        }
        payments = [f["detail"] for f in ledger["facts"] if f["kind"] == "monthly_payment" and f["detail"]["recipient"] == name and f["entity_id"] == next(e["id"] for e in ledger["entities"] if (e["kind"], e["key"]) == ("affair", name))]
        assert [p["date"]["month"] for p in payments] == [month for month, _ in sum(expected[:index + 1], [])]
        if case == "shortage":
            assert payments[-1]["paid"] < payments[-1]["due"]
            # What the first payment fell short of stays in arrears; the press that closes its month does not make it up.
            # Only the later routine grant can drain the treasury after monthly income lands.
            assert payments[0]["paid"] == pytest.approx((3200000 - 3100000 + 30 - 10000) / 10000)
            assert (rows[("account", "国库")]["taels"] == pytest.approx(0, abs=1e-6)) == (index == 2)
            assert all(f["detail"]["unpaid"] == f["detail"].get("loss", 0) for f in ledger["facts"] if f["kind"] == "monthly_payment" and f["detail"]["account"] == "国库" and f["detail"]["recipient"] != name)
        else:
            assert [p["paid"] for p in payments] == [paid for _, paid in sum(expected[:index + 1], [])]
            assert rows[("affair", name)]["arrears"] == (25 if case == "defer" else 0)
            # Only the prior 25万 payment is available, not arrears or this month's settlement.
            assert [(f["detail"]["actual"], rows["army", "关宁军 / 宁锦防线"]["arrears"])
                    for f in ledger["facts"] if f["kind"] == "received"] == ([(250000, pytest.approx(35 + 3 * GARRISON_LOSS))] if case == "defer" and index == 2 else [])
            if index == 0 and account == "国库":
                assert rows[("account", "国库")]["taels"] == pytest.approx(REPLAY_TREASURY - expected[0][0][1] * 10_000)
        assert rows[("affair", name)]["month_paid"]["amount"] == payments[-1]["paid"]
        assert rows[("affair", name)]["arrears"] == pytest.approx(sum(p["unpaid"] for p in payments))
        recipient = {"entity_type": "affair", "entity": name}
        original = [*reversed(GUOKU_ORDER), {**recipient, "entity": "先付专款"}] if case == "shortage" else GUOKU_ORDER if account == "国库" else ["内廷俸_base", "妃嫔_base", "宫廷_base", "军饷"]
        assert rows[("account", account)]["payment_order"] == ([recipient, *original] if case == "reorder" and index else [*original, recipient])
        assert account != "内库" or rows[("account", "国库")]["payment_order"] == GUOKU_ORDER
        declaration = {"facts": []}
        if index == 1 and case == "defer":
            player.submit_facts([{**recipient, "create": False, "text": "专款给散", "changes": [{
                "field": "taels", "value": -600000, "purpose": "补欠",
                "counterpart": {"entity_type": "army", "entity": "关宁军 / 宁锦防线"},
            }]}])
        elif index == 0 and case in {"stop", "reduce", "switch"}:
            account = "内库" if case == "switch" else account
            declaration["facts"].append({
                "entity_type": "affair", "entity": name, "create": False,
                "changes": [{"field": "monthly_funding", "value": {**funding, "account": account, "amount": 0 if case == "stop" else 200000 if case == "reduce" else funding["amount"]}}],
                "text": "改拨",
            })
        elif index == len(expected) - 2 and case in {"stop", "until"}:
            declaration["facts"].append({
                "entity_type": "affair", "entity": name, "create": False,
                "changes": [{"field": "monthly_funding", "value": {"amount": 500000, "account": account}}], "text": "复拨",
            })
        elif index == 0 and case == "reorder":
            declaration["facts"].append({
                "entity_type": "account", "entity": account, "create": False,
                "changes": [{"field": "payment_order", "value": [recipient, *original]}],
                "text": "改序",
            })


def transfer(source, target, purpose, amount):
    return {"entity_type": "account", "entity": source, "create": False, "text": purpose,
            "changes": [{"field": "taels", "value": -amount, "purpose": purpose,
                         "counterpart": {"entity_type": "account", "entity": target}}]}


def test_alias_loans(player):
    player.submit_facts([transfer(source, "太仓", "借支", 1_000_000) for source in ("内库", "节慎库")])
    player.settle()
    read = player.client.app.state.web.game.court.read
    assert read.arrears_summary(read.calendar().data)["debt_taels"] == {"国库": {"内库": 1_000_000, "节慎库": 600_000}}


def test_waiver_and_repayment(player):
    read = player.client.app.state.web.game.court.read
    before = read.entities("audit", kind="account", key="内库")[0].data["taels"]
    repay = transfer("国库", "内库", "归还", 800_000)
    repay["changes"].append({"field": "forgiven_taels", "value": 100_000, "counterpart": repay["changes"][0]["counterpart"]})
    player.submit_facts([transfer("内库", "国库", "借支", 600_000), repay])
    player.settle()
    assert read.entities("audit", kind="account", key="内库")[0].data["taels"] == before - 100_000
    assert read.arrears_summary(read.calendar().data)["debt_taels"] == {}


@pytest.mark.parametrize("secret_first", [True, False])
def test_loan_visibility_by_creditor(player, steps, secret_first):
    public = [transfer(source, "国库", "借支", 20_000) for source in ("节慎库", "内库")]
    if not secret_first:
        player.submit_facts(public)
    player.night(decree("密借帑银。", handler="李若琏"))
    steps["work"] = works(({"secret": True}, {"facts": [transfer("内库", "国库", "借支", 10_000)]})).model()
    assert player.press()["failure"] is None
    read = player.client.app.state.web.game.court.read
    date = read.calendar().data
    if secret_first:
        assert read.arrears_summary(date, "open")["debt_taels"] == {}
    receipt = "户部核销。" * 1600
    player.submit_facts([*(public if secret_first else []), dict(transfer("国库", "内库", "归还", 5_000), text=receipt)])
    player.settle()
    assert read.arrears_summary(date)["debt_taels"] == {"国库": {"内库": 25_000, "节慎库": 20_000}}
    assert read.query(Officials(people=["李若琏"]), "account", "国库")["entities"][0]["data"]["debt_taels"] == {"内库": 25_000}
    # 王承恩 sees the treasury page whole, and no secret loan goes into a paper he signs for all to read.
    for secrets, owed in ((False, 25_000), (True, 15_000)):
        treasury, = read.query(Officials(people=["王承恩"], exclude_secrets=secrets), "account", "国库")["entities"]
        assert treasury["data"]["debt_taels"] == {"内库": owed, "节慎库": 20_000}
    for reader in ("open", Officials(people=["郭允厚"], exclude_secrets=True)):
        assert read.arrears_summary(date, reader)["debt_taels"] == {"国库": {"内库": 15_000, "节慎库": 20_000}}
    calls, continuations = [], {}
    ask = ToolCallPart("read_records", {"kind": "account", "key": "国库"}, tool_call_id="loan")
    steps["world"] = replaying([ModelResponse(parts=[ask]), RECORDED_REPLIES["world"]], calls, continuations=continuations)
    whispered: list[dict] = []
    steps["whisper"] = replaying(lambda m: whispered.append(request(m)["context"]["debt_taels"]) or RECORDED_REPLIES["whisper"])
    assert player.press()["failure"] is None
    player.settle()
    assert whispered == [{"国库": {"内库": 25_000, "节慎库": 20_000}}]
    queries = {p.tool_call_id: p.args_as_dict() for m in calls for p in m.parts if isinstance(p, ToolCallPart)}
    returns = {p.tool_call_id: p.model_response_object() for m in calls for p in m.parts if isinstance(p, ToolReturnPart)}
    facts = record_results(queries, returns, continuations)["loan"]["facts"]
    assert [f["detail"]["changes"]["debt_taels:内库"] for f in facts if f["detail"].get("text") == receipt] == [15_000]


def test_treasury_loan_survives_closed_affair(player, steps):
    affair = {"entity_type": "affair", "entity": "太仓借支", "text": "银已收讫", "create": True, "changes": []}

    refusal, = submit(player.client, *(
        {"facts": [affair, dict(transfer("内库", target, "借支", 1_000_000), affair=affair["entity"])]}
        for target in ("无此库", "太仓")
    ))
    assert refusal["field"] == "facts[1].changes[0].counterpart.entity"
    assert refusal["current"] == "无此库"
    player.submit_facts([dict(affair, create=False, changes=[{"field": "status", "value": "往事"}])])
    assert player.press()["failure"] is None
    player.reopen()
    work = works()
    steps["work"] = work.model()
    state = player.press()
    assert state["failure"] is None
    assert not any(item["kind"] == "事务" for call in work.inputs for item in call["items"])
    assert next(call["fiscal_pressure"] for call in work.inputs if "fiscal_pressure" in call)["debt_taels"] == {"国库": {"内库": 1_000_000}}
    assert "debt_taels" not in json.dumps([state, player.client.get("/records").json()])

    read = player.client.app.state.web.game.court.read

    def settle(*facts):
        player.submit_facts(facts)
        player.settle()
        return {a.key: a.data for a in read.entities("audit", kind="account")}

    accounts = settle(transfer("国库", "内库", "归还", 400_000))
    assert accounts["国库"]["debt_taels"] == {"内库": 600_000}
    waived = {"field": "forgiven_taels", "value": 100_000, "counterpart": {"entity_type": "account", "entity": "内库"}}
    repay = transfer("国库", "内库", "归还", 800_000)
    cleared = settle(dict(repay, changes=[waived, *repay["changes"]]))
    assert cleared["国库"]["debt_taels"] == {}
    for key, delta in (("国库", -500_000), ("内库", 500_000)):
        assert cleared[key]["taels"] == accounts[key]["taels"] + delta
    borrowed = settle(transfer("节慎库", "太仓", "借支", 1_000_000))
    lent = cleared["节慎库"]["taels"]
    assert 0 < lent < 800_000
    assert borrowed["节慎库"]["taels"] == 0
    assert borrowed["国库"]["debt_taels"] == {"节慎库": lent}
    surplus = settle(dict(transfer("国库", "节慎库", "归还", 800_000), affair=affair["entity"]))
    assert surplus["国库"]["taels"] == borrowed["国库"]["taels"] - 800_000
    assert surplus["节慎库"]["taels"] == lent
    assert surplus["国库"]["debt_taels"] == {}
    case, = read.entities("audit", kind="affair")
    assert read.affair_material([case], read.calendar().data)[case.id]["remaining_taels"] == 800_000 - lent
