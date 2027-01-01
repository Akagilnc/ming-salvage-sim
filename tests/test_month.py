"""Medium: a month's accounts, levies and declarations through HTTP, read through the CLI."""

import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic_ai import ModelRetry
from starlette.testclient import TestClient

from ming.middle.calendar import next_month
from ming.middle.court import Court
from ming.middle.outcome import figures
from ming.middle.records import Materials
from ming.middle.rules import CAPITAL_REGION
from ming.middle.view import Officials
from ming.month_steps.agenda import world_front
from ming.month_steps.bench import Bench
from ming.month_steps.materials import linked_state
from ming.month_steps.matters import NewMatters, references
from ming.web import create_app
from tests.desk_models import decree, echoed, matter, ordered, recorded_declarations, request, submit, works, worlds
from tests.recorded import ENGINEERING, REPAIRS, GRANTS, GARRISON_LOSS, RECORDED, RECORDED_REPLIES, REPLAY_INNER_TREASURY, REPLAY_INNER_INCOME, SHORTAGE_AVAILABLE, SHORTAGE_DUE, GUOKU_ORDER
from tests.test_court import fact, reopening, replaying
from tests.test_desk import ACCEPTED, REJECTED, answering, pay, player, stock

__all__ = ["player"]

ARMY_ORDER = [
    "京营", "关宁军 / 宁锦防线", "山海关守军", "宣大边军", "蓟镇兵", "登莱兵与水师",
    "东江镇", "陕西边军", "南京守备军", "福建水师", "广东水师", "西南土司兵",
]
BORDER_ORDER = ["军饷", "官俸_base", "赈灾_base", "建筑维护_base", "工程_base"]
BORDER_ARMIES = [
    "关宁军 / 宁锦防线", "宣大边军", "蓟镇兵", "山海关守军", "陕西边军", "登莱兵与水师",
    "东江镇", "京营", "南京守备军", "福建水师", "广东水师", "西南土司兵",
]


@pytest.mark.parametrize("game_db", ["opening_shortage"], indirect=True)
def test_settled_deficit_reaches_world_work_and_brief(player, steps):
    court = player.client.app.state.web.game.court
    for army in ("关宁军 / 宁锦防线", "山海关守军"):
        court.record(("army", army), [("changed", {})], {"payment_policy": {"defer": 1}})
    work, world = works(), worlds()
    steps["work"], steps["world"] = work.model(), world.model()
    assert player.press()["failure"] is None
    pressure = world.inputs[0]["fiscal_pressure"]
    assert pressure["treasury_wan"] == {"国库": 0, "内库": 0}
    unpaid = pressure["unpaid_last_month_wan"]
    # World sees deferred pay and provincial shortfalls. Works also sees direct transport losses.
    assert unpaid["军饷"] == 19.8
    payments = pressure["last_month_payments_wan"]
    assert payments["军饷"] == {"due_wan": 66.53, "paid_wan": 46.73, "unpaid_wan": unpaid["军饷"]}
    physical = work.inputs[0]["fiscal_pressure"]
    assert "living" not in pressure
    assert any("关宁军 / 宁锦防线 0 55800 144000 744000 1 1 1" in row for row in physical.pop("living"))
    assert physical == {
        **{k: v for k, v in pressure.items() if k not in ("army_arrears", "provincial_fiscal")}, "unpaid_last_month_wan": {**unpaid, "军饷": 20.13},
        "last_month_payments_wan": {**payments, "军饷": {**payments["军饷"], "paid_wan": 46.4, "unpaid_wan": 20.13}},
    }
    assert unpaid["官俸_base"] == round(2000 * (1 - (SHORTAGE_AVAILABLE + 14.4) / SHORTAGE_DUE), 2)
    assert "宫廷_base" not in unpaid
    armies = pressure["army_arrears"]
    assert armies[0] == {"army": "关宁军 / 宁锦防线", "arrears_wan": 74.4, "arrears_months": 5.2}
    assert {"army": "山海关守军", "arrears_wan": 9.08, "arrears_months": 2.9} in armies


@pytest.mark.parametrize("game_db", ["approved_night"], indirect=True)
def test_terminal_front_stops_later_work_and_reaches_command(player, steps):
    ending = {"ending": "宫变反噬", "title": "宫闱生变", "epitaph": "禁卫倒戈，帝殒于宫中。"}
    work = works(({"kind": "夜旨"}, {"facts": [fact("world", "天下", game_over=ending)]}))
    steps["work"] = work.model()
    game = player.client.app.state.web.game
    state = player.client.portal.call(game.command, "month", {})
    assert state["game_over"] == ending
    assert len(work.inputs) == 1
    read = game.court.read
    assert not read.facts("audit", kind="month_accounts", date=None)
    calendar = read.calendar()
    assert not read.facts("audit", kind="desk", detail={"section": "echo"}, date=calendar.data)
    before = read.entities("audit", kind="army", key="京营")
    bench = Bench(game.court, "world", calendar.id, world_front(calendar))
    row = {"id": str(calendar.id), "declaration": {"facts": [fact("army", "京营", morale=1)]}}
    assert bench.propose(bench.pending[calendar.id], [row]) == {"recorded": False, "game_over": True}
    assert not bench.pending
    assert read.entities("audit", kind="army", key="京营") == before


@pytest.mark.parametrize("game_db", ["opening_shortage"], indirect=True)
def test_open_arrears_exclude_secret_grants(player, steps):
    player.night(decree("暗查魏宅。", handler="李若琏"))
    grant = fact("affair", "暗查魏宅", "按月支给。", True, monthly_funding={"amount": 500000, "account": "国库"})
    steps["work"] = works(({"secret": True}, {"facts": [grant]})).model()
    assert player.press()["failure"] is None
    read = player.client.app.state.web.game.court.read
    date = next_month(read.calendar().data)
    assert read.arrears_summary(date, "audit")["unpaid_last_month_wan"]["暗查魏宅"] == 50
    assert "暗查魏宅" not in read.arrears_summary(date, "open")["unpaid_last_month_wan"]


@pytest.mark.parametrize(("birth", "secret_grant"), [(None, True), ("public", True), ("secret", False)])
def test_secret_monthly_parcels(player, steps, birth, secret_grant):
    if birth is not None:
        player.night(decree("查核魏宅。", handler="李若琏" if birth == "secret" else None))
        steps["work"] = ordered({"facts": [fact("affair", "查核魏宅", "立案。", True)]}).model()
        assert player.press()["failure"] is None
    player.night(decree("按月支给。", handler="郭允厚" if secret_grant else None))
    grant = fact("affair", "查核魏宅", "按月支给。", birth is None, monthly_funding={"amount": 5000, "account": "国库"})
    steps["work"] = ordered({"facts": [grant]}).model()
    assert player.press()["failure"] is None
    court = player.client.app.state.web.game.court
    calendar = court.read.calendar()
    court.settle(calendar, next_month(calendar.data))
    court.settle_accounts(court.read.calendar())
    read = court.read
    actual = read.treasury(live=True)["国库"]
    handler = Officials(people=["郭允厚"])
    assert read.entities("open", kind="account", key="国库")[0].data["taels"] == actual + (10000 if secret_grant else 0)
    assert read.entities(handler, kind="account", key="国库")[0].data["taels"] == actual
    parcels = read.read_records("audit", "transfer")
    assert [p["data"]["taels"] for p in parcels["entities"]] == [5000, 5000]
    assert read.read_records("open", "transfer") == ({"entities": [], "facts": []} if secret_grant else parcels)
    payments = read.read_records(handler if secret_grant else "open", "account", "国库")["facts"]
    assert [f["detail"]["paid"] for f in payments if f["kind"] == "monthly_payment" and f["detail"]["recipient"] == "查核魏宅"] == [0.5, 0.5]


BUILDING_REPLY = (RECORDED / "month_fiscal_building.txt").read_text()
SHORT_SHARE = 1 - SHORTAGE_AVAILABLE / SHORTAGE_DUE
def assert_jiangxi_stipends(ledger, rows, case, index):
    stipend_paid = case["stipend_paid"][index]
    repaid = case["stipend_repaid"][index] if "stipend_repaid" in case else 0
    repayments = [
        f["detail"]["paid"] for f in ledger["facts"]
        if f["kind"] == "monthly_payment" and f["detail"]["recipient"] == "江西"
        and f["detail"]["category"] == "补发宗室禄米"
    ]
    assert repayments == pytest.approx([repaid] if repaid else [])
    assert rows["region", "江西"]["fiscal"]["settle"]["st"]["宗禄欠"] == pytest.approx(
        sum(.79 - paid for paid in case["stipend_paid"][:index + 1]) - repaid
    )
    stipends = [
        f["detail"]
        for f in ledger["facts"]
        if f["kind"] == "monthly_payment"
        and f["detail"]["recipient"] == "江西" and f["detail"]["category"] == "宗室禄米"
    ]
    assert (stipends[-1]["due"], stipends[-1]["paid"]) == pytest.approx((.79, stipend_paid))


DEBT = {
    "recording": (RECORDED / "month_fiscal_payments.txt").read_text(),
    "army_arrears": 60,
    "salary_arrears": (0,),
    "stipend_paid": (.79,),
    "receipts": [],
    "quota": 2.1969011325,
    "prior_paid": 0,
    "court_arrears": 0,
    "payment_order": GUOKU_ORDER,
    "army_order": ARMY_ORDER,
}


def test_matter_references_resolve_visible_seats_and_places_in_order(game_db):
    output = NewMatters.model_validate({"matters": [{
        "title": "请补陕西巡抚", "signers": ["毕自严"], "about": [
            {"entity_type": "office", "entity": "陕西巡抚"},
            {"entity_type": "office", "entity": "北直隶保定六府巡抚"},
            {"entity_type": "office", "entity": "巡抚"},
            {"entity_type": "region", "entity": "北直隶保定六府"},
            {"entity_type": "territory", "entity": "朝鲜"},
            {"entity_type": "incumbency", "entity": "北直隶保定六府巡抚"},
        ],
    }]})
    with closing(Court(game_db)) as court:
        result = references(SimpleNamespace(deps=Materials(court, "open")), output)
    assert [(a.entity_type, a.entity) for a in result.matters[0].about] == [
        ("office", "巡抚"),
        ("territory", "陕西"),
        ("incumbency", '["巡抚", "北直隶保定六府"]'),
        ("territory", "北直隶保定六府"),
        ("region", "朝鲜"),
    ]


def test_resolve_office_does_not_substitute_a_hidden_seat(game_db, monkeypatch):
    with closing(Court(game_db)) as court:
        named = court.read.named

        def hide_seats(identity, kind, values):
            return () if kind == "incumbency" else named(identity, kind, values)

        monkeypatch.setattr(court.read, "named", hide_seats)
        assert court.read.resolve_office("open", "北直隶保定六府巡抚") == ()


@pytest.mark.parametrize("multiple", [False, True])
def test_matter_references_retry_unresolved_about(game_db, multiple):
    person = {"entity_type": "person", "entity": "查无此人"}
    place = {"entity_type": "region", "entity": "查无此地"}
    matters = [{"title": "议人", "signers": ["毕自严"], "about": [person]}]
    if multiple:
        matters.append({"title": "议地", "signers": ["毕自严"], "about": [
            {"entity_type": "office", "entity": "巡抚"}, place]})
    output = NewMatters.model_validate({"matters": matters})
    with closing(Court(game_db)) as court, pytest.raises(ModelRetry) as error:
        references(SimpleNamespace(deps=Materials(court, "open")), output)
    retry = json.loads(str(error.value))
    if multiple:
        assert retry["field"] == "matters.about"
        assert retry["current"] == [
            {"field": "matters[0].about[0]", "current": person},
            {"field": "matters[1].about[1]", "current": place},
        ]
    else:
        assert retry["field"] == "matters[0].about[0]"
        assert retry["current"] == person


def test_matter_references_retry_unknown_signer(game_db):
    output = NewMatters.model_validate({"matters": [{"title": "议饷", "signers": ["查无此人"], "about": []}]})
    with closing(Court(game_db)) as court, pytest.raises(ModelRetry) as error:
        references(SimpleNamespace(deps=Materials(court, "open")), output)
    assert json.loads(str(error.value))["field"] == "matters[0].signers[0]"


@pytest.mark.parametrize(
    ("opening_db", "case"),
    [
        (
            None,
            {
                "recording": (RECORDED / "month_fiscal_policy.txt").read_text(),
                "army_arrears": 41.2,
                "salary_arrears": (6, 6, 6, 6),
                "stipend_paid": (.395, .395, .395, .79),
                "stipend_repaid": (0, 0, 0, 1.185),
                "receipts": [("补欠", 200000, 188000, None)],
                "quota": 5.1969011325,
            },
        ),
        (
            None,
            {
                "army_arrears": 0,
                "salary_arrears": (0, 0),
                "stipend_paid": (.79, .79),
                "receipts": [
                    ("补欠", 5000000, 600000, "obligation"),
                    ("当月饷", 5000000, 144000, "obligation"),
                    ("犒赏", 50000, 47000, None),
                    ("专项", 60000, 56400, None),
                ],
                "prior_paid": 14.4, "interrupt": True,
            },
        ),
        (
            "shortage",
            {
                "salary_arrears": (2000 * SHORT_SHARE, 4000 * SHORT_SHARE),
                "stipend_paid": (.79, .79),
                "receipts": [
                    ("补欠", 5000000, 0, "balance"),
                    ("当月饷", 5000000, 0, "balance"),
                    ("犒赏", 50000, 0, "balance"),
                    ("专项", 60000, 0, "balance"),
                ],
                "court_arrears": 1000 - (REPLAY_INNER_INCOME - 8),
            },
        ),
        pytest.param(None, {
            "recording": "shared_obligation", "army_arrears": 0,
            "receipts": [("补欠", 500000, 470000, None), ("补欠", 500000, 130000, "obligation")],
        }, id="shared_obligation"),
        pytest.param(
            None,
            {
                "recording": (RECORDED / "month_fiscal_reorder.txt").read_text(),
                "payment_order": BORDER_ORDER,
                "army_order": BORDER_ARMIES,
            },
            id="reorder",
        ),
        pytest.param(
            None,
            {
                "recording": BUILDING_REPLY,
                "building": "钦定银矿",
            },
            id="building",
        ),
        pytest.param(None, {
            "recording": BUILDING_REPLY, "building": "钦定银矿", "maintenance": 2,
        }, id="building-maintenance"),
        pytest.param(None, {
            # Synthetic #1999 example: 200k cash, 100k monthly due, payment before rate 100 → 50.
            "recording": None,
            "reply": {"facts": [
                {"entity_type": "fiscal", "entity": "工程_base", "create": False, "text": "",
                 "changes": [{"field": "value", "value": 10}]},
                {"entity_type": "fiscal", "entity": "工程_rate", "create": False, "text": "",
                 "changes": [{"field": "value", "value": 100}]},
                {"entity_type": "account", "entity": "国库", "create": False, "text": "",
                 "changes": [{"field": "taels", "value": -3000000, "counterpart": {"entity_type": "account", "entity": "内库"}},
                             {"field": "taels", "value": -100000, "counterpart": {"entity_type": "fiscal", "entity": "工程_base"}, "purpose": "当月饷"}]},
                {"entity_type": "fiscal", "entity": "工程_rate", "create": False, "text": "",
                 "changes": [{"field": "value", "value": 50}]},
            ]},
            "receipts": [(None, 3000000, 3000000, None), ("当月饷", 100000, 50000, "obligation")],
        }, id="post-policy"),
        pytest.param(
            "prestige",
            {
                "recording": '{"facts": []}',
                "prestige": 100,
                "interrupt": True,
            },
            id="prestige",
        ),
    ],
    indirect=["opening_db"],
)
def test_month_keeps_debt_separate_from_reduction_and_temporary_deferral(
    opening_db, game_db: Path, steps, audit, case
) -> None:
    case = {**DEBT, **case}
    recording = json.dumps(case["reply"]) if "reply" in case else (
        case["recording"] if case["recording"] != "shared_obligation" else None
    )
    if "maintenance" in case:
        recording = json.loads(recording)
        next(f for f in recording["facts"] if f["entity_type"] == "building")["changes"].append({"field": "maintenance", "value": case["maintenance"]})
        recording = json.dumps(recording)
    replies = recorded_declarations("shared_obligation") if case["recording"] == "shared_obligation" else [recording]
    with reopening(game_db.parent) as reopen:
        client = reopen()
        client.post("/actions", json={"action": "load", "save": game_db.name})
        for index in range(len(case["stipend_paid"])):
            if case.get("interrupt") and index == 0:
                with sqlite3.connect(game_db) as connection:
                    connection.execute("CREATE TRIGGER interrupt BEFORE INSERT ON facts WHEN NEW.kind='month_accounts' BEGIN SELECT RAISE(ABORT, 'injected settlement failure'); END")
            if index == 0:
                assert not submit(client, *replies)
            assert client.post("/actions", json={"action": "month"}).status_code == 204
            if case.get("interrupt") and index == 0:
                ledger = client.get("/state").json()["game"]
                assert (ledger["failure"]["payload"]["type"], ledger["date"]["month"]) == ("IntegrityError", 11)
                ledger = audit(game_db)
                assert not [f for f in ledger["facts"] if f["kind"] in {
                    "monthly_assessment", "monthly_retention", "monthly_income", "monthly_output", "monthly_payment", "month_accounts",
                }]
                assert audit(game_db, replay=True) == ledger
                with sqlite3.connect(game_db) as connection:
                    connection.execute("DROP TRIGGER interrupt")
                client = reopen()
                client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
                client.post("/actions", json={"action": "retry"}).raise_for_status()
            assert client.get("/state").json()["game"]["failure"] is None
            ledger = audit(game_db)
            rows = {(e["kind"], e["key"]): e["data"] for e in ledger["entities"]}
            assert rows[("army", "关宁军 / 宁锦防线")]["arrears"] == pytest.approx(
                case["army_arrears"] + (index + 1) * GARRISON_LOSS - case["prior_paid"] * .06
            )
            assert rows[("fiscal", "官俸_base")]["arrears"] == pytest.approx(
                case["salary_arrears"][index]
            )
            assert "arrears" not in rows[("fiscal", "宗室禄米_base")]
            assert_jiangxi_stipends(ledger, rows, case, index)
            assert rows[("fiscal", "宫廷_base")]["arrears"] == pytest.approx(
                case["court_arrears"] * (index + 1)
            )
            assert (
                rows[("fiscal", "内廷俸_base")]["arrears"]
                == rows[("fiscal", "妃嫔_base")]["arrears"]
                == 0
            )
            assert all(e["data"]["taels"] >= 0 for e in ledger["entities"] if e["kind"] == "account")
            assert rows[("region", "陕西")]["fiscal"]["settle"]["p"]["起运定额"] == pytest.approx(2.1969011325)
            assert next(f["detail"]["gross"] for f in reversed(ledger["facts"]) if f["kind"] == "monthly_income"
                        and f["detail"]["source"] == "陕西" and f["detail"]["category"] == "起运") == pytest.approx(case["quota"])
            receipts = [f["detail"] for f in ledger["facts"] if f["kind"] == "received"]
            assert [
                (r["purpose"], r["nominal"], r["actual"], r["limit_reason"])
                for r in receipts
            ] == case["receipts"]
            if case["prior_paid"]:
                assert [-f["detail"]["actual"]["taels"] for f in ledger["facts"]
                        if f["kind"] == "changed" and "taels" in f["detail"]["actual"]] == pytest.approx(
                    [600000 / .94, 144000 / .94, 50000, 60000])
                assert [r["loss"] for r in receipts] == pytest.approx([r["actual"] * .06 / .94 for r in receipts])
                assert all(figures("received", "关宁军 / 宁锦防线", r)["loss"] == r["loss"] for r in receipts)
            army_payments = [
                f["detail"]
                for f in ledger["facts"]
                if f["kind"] == "monthly_payment"
                and f["detail"]["recipient"] == "关宁军 / 宁锦防线"
            ]
            assert army_payments[-1]["prior_paid"] == (case["prior_paid"] if index == 0 else 0)
            assert army_payments[-1]["paid"] + army_payments[-1][
                "prior_paid"
            ] == pytest.approx(14.4)
            assert len([f for f in ledger["facts"] if f["kind"] == "month_accounts"]) == index + 1
            payments = [(f["entity_id"], f["detail"]["date"]["year"], f["detail"]["date"]["month"],
                         f["detail"]["account"], f["detail"]["recipient"], f["detail"]["category"])
                        for f in ledger["facts"] if f["kind"] == "monthly_payment"]
            assert len(payments) == len(set(payments))
            account = rows[("account", "国库")]
            assert account["payment_order"] == case["payment_order"]
            assert account["army_order"] == case["army_order"]
            paid = [
                f["detail"]["recipient"]
                for f in ledger["facts"]
                if f["kind"] == "monthly_payment"
                and f["entity_id"]
                == next(e["id"] for e in ledger["entities"] if e["key"] == "国库")
            ]
            expected = [
                name
                for category in case["payment_order"]
                for name in (["关宁军 / 宁锦防线", "东江镇", "西南土司兵", *GRANTS] if category == "军饷" else [category])
            ]
            assert paid[-len(expected) :] == expected
            if case.get("building"):
                building = rows[("building", case["building"])]
                assert next(
                    f["detail"]["amount"]
                    for f in ledger["facts"]
                    if f["kind"] == "monthly_income"
                    and f["detail"].get("source") == case["building"]
                ) == pytest.approx(
                    building["output_amount"] * building["condition"] / 100
                )
                assert building["condition"] != 100
                assert rows[("fiscal", "建筑维护_base")]["arrears"] == 0
                assert next(f["detail"]["due"] for f in reversed(ledger["facts"]) if f["kind"] == "monthly_payment" and f["detail"]["recipient"] == "建筑维护_base") == pytest.approx(REPAIRS + case.get("maintenance", 0))
            if "reply" in case:
                transfers = [f["detail"] for f in ledger["facts"] if f["kind"] == "changed" and "taels" in f["detail"]["actual"]]
                assert [(t["nominal"]["taels"], t["actual"]["taels"], t["changes"]["taels"]) for t in transfers] == [
                    (-3000000, -3000000, 200000), (-100000, -50000, 150000),
                ]
                engineering = next(f["detail"] for f in ledger["facts"] if f["kind"] == "monthly_payment" and f["detail"]["recipient"] == "工程_base")
                assert (engineering["due"], engineering["prior_paid"], engineering["paid"]) == (5, 5, 0)
            if "prestige" in case:
                assert (
                    rows[("world", "天下")]["imperial_prestige"] == case["prestige"]
                )
                assert (
                    next(
                        f["detail"]["actual"]
                        for f in ledger["facts"]
                        if f["kind"] == "monthly_output"
                        and f["detail"]["source"] == "帝国航空"
                    )
                    == 0
                )


@pytest.mark.parametrize(
    ("opening_db", "case"),
    [
        (1631, ("month_fiscal_1631-haiku.json", "辽饷升至一分二厘", 100)),
        (1631, ("month_fiscal_1631.json", "辽饷升至一分二厘", 133.33)),
        (1640, ("month_fiscal_1640.json", "剿饷议停", 100)),
        pytest.param(1631, ("month_fiscal_reject.txt", "辽饷升至一分二厘", 100), id="rejected"),
    ],
    indirect=["opening_db"],
)
def test_proposed_levy_changes_only_as_declared(
    opening_db, player, steps, audit, case: tuple
) -> None:
    file, levy, rate = case
    recording = json.loads((RECORDED / file).read_text())
    declaration = json.loads(recording["Declaration"][0]) if "Declaration" in recording else recording
    def present(messages):
        given = request(messages)
        assert "fiscal_events" not in given
        proposal, = given["proposals"]
        return json.dumps({"matters": [matter(proposal["proposal"], ["毕自严"], ("historical_event", levy))]})

    steps["matters"] = replaying(present)
    work = works(({"kind": "天下事"}, {"facts": [], "proposal": levy}))
    steps["work"] = work.model()

    def assess(liao, jiao=0, lian=0):
        assert player.press()["failure"] is None
        entities = audit(player.save)["entities"]
        rows = [e["data"]["fiscal"]["settle"] for e in entities
                if e["kind"] == "region" and "settle" in e["data"].get("fiscal", {})]
        assert rows
        for row in rows:
            base = row["_meta"]
            expected = (base["辽饷九厘基线"] * liao + base["剿饷基线"] * jiao + base["练饷基线"] * lian) / 100
            assert row["p"]["三饷应征"] == pytest.approx(expected)
            assert row["p"]["起运定额"] == pytest.approx(base.get("正赋起运基线", 0) + expected)

        return next(e["data"].get("terminal_reason") for e in entities
                    if (e["kind"], e["key"]) == ("historical_event", levy))

    assert assess(100, 100 if levy == "剿饷议停" else 0) is None
    given, = work.inputs
    assert levy in {event["entity"] for event in given["due_events"]}
    assert [m["title"] for m in player.state["desk"]["matters"]] == [levy]
    player.answer()
    steps["work"] = works(({"kind": "御批"}, declaration)).model()
    reason = declaration["facts"][0]["changes"][0]["value"]
    for _ in range(2):  # First assessment after the ruling, then another without a new order.
        assert assess(rate) == reason
    if rate > 100:
        for words, key, value, liao, lian in [
            ("辽饷仍照九厘。", "辽饷_rate", 100, 100, 0),
            ("辽饷停征。", "辽饷_rate", 0, 0, 0),
            ("练饷减半开征。", "练饷_rate", 50, 0, 50),
        ]:
            steps["work"] = ordered({"facts": [fact("fiscal", key, words, value=value)]}).model()
            player.night(decree(words))
            assess(liao, lian=lian)


@pytest.mark.parametrize(
    "declared",
    [
        *[pytest.param((case, field), id=case) for case, field in [
            ("duplicate_state", "facts[0].changes"),
            ("missing_counterpart_v2", "facts[0].changes[1].counterpart"),
            ("ambiguous", "facts[0].entity"),
            ("unknown_office", "facts[0].entity"),
            ("unknown_incumbency_report", "reports[0].entity"),
            ("multiple", "facts[0].changes[0].value"),
            ("unknown_person", "facts[0].changes[0].value[0]"),
            ("knowledge", "facts[0].changes[0].field"),
            ("fiscal_target", "facts[0].entity"),
            ("new_account", "facts[0].create"),
            ("new_office", "facts[0].create"),
            ("new_territory", "facts[0].create"),
            ("new_historical", "facts[0].create"),
            ("missing_recipient", "facts[0].changes[0].counterpart"),
            ("unknown_recipient", "facts[0].changes[0].counterpart.entity"),
            ("positive_counterpart", "facts[0].changes[0].value"),
        ]],
        pytest.param([fact("fiscal", "辽饷_rate", "加征三厘", value="一分二厘")], id="levy_rate_type"),
        pytest.param([fact("person", "魏忠贤", "抄没四万八千两", taels=-48_000)], id="seizure_without_recipient"),
        pytest.param([
            {"entity_type": "office", "entity": "户部郎中", "create": False, "text": "",
             "changes": [{"field": "external", "value": True}]},
        ], id="unplaced_incumbent"),
        pytest.param((RECORDED / "month_invalid.txt").read_text(), id="invalid_shape"),
        pytest.param([fact("historical_event", "辽饷升至一分二厘", terminal_reason=" ")], id="terminal_reason"),
        pytest.param([fact("historical_event", "改元之诏", terminal_state="过期")], id="derived_state"),
        pytest.param([fact("historical_event", "改元之诏", terminal_state=state)
                      for state in ("已发", "避过")], id="duplicate_terminal_state"),
        pytest.param(
            [
                {
                    "entity_type": "region",
                    "entity": "陕西",
                    "create": False,
                    "changes": [{"field": "fiscal_surcharge", "value": "三"}],
                    "text": "加派额不是数字",
                }
            ],
            id="surcharge_type",
        ),
        pytest.param(
            [
                {
                    "entity_type": "region",
                    "entity": "不存在省",
                    "create": True,
                    "changes": [{"field": "fiscal_surcharge", "value": 3}],
                    "text": "加派写到账本里没有的地区",
                }
            ],
            id="surcharge_region",
        ),
        pytest.param(
            [
                {
                    "entity_type": "account",
                    "entity": "国库",
                    "create": False,
                    "changes": [
                        {
                            "field": "payment_order",
                            "value": [
                                "军饷",
                                "官俸_base",
                                "赈灾_base",
                                "工程_base",
                                "边饷",
                            ],
                        }
                    ],
                    "text": "改序写入不在科目里的名字",
                }
            ],
            id="payment_order",
        ),
        pytest.param(
            [
                {
                    "entity_type": "account",
                    "entity": "国库",
                    "create": False,
                    "changes": [
                        {
                            "field": "taels",
                            "value": -10000,
                            "counterpart": {
                                "entity_type": "army",
                                "entity": "关宁军 / 宁锦防线",
                            },
                        }
                    ],
                    "text": "付给军队的款没写名目",
                },
                {
                    "entity_type": "army",
                    "entity": "关宁军 / 宁锦防线",
                    "create": False,
                    "changes": [],
                    "text": "收到没写名目的拨付",
                },
            ],
            id="purpose_missing",
        ),
        pytest.param(
            [
                {
                    "entity_type": "account",
                    "entity": "国库",
                    "create": False,
                    "changes": [
                        {
                            "field": "taels",
                            "value": -10000,
                            "purpose": "赏赐",
                            "counterpart": {
                                "entity_type": "army",
                                "entity": "关宁军 / 宁锦防线",
                            },
                        }
                    ],
                    "text": "名目不在四类之内",
                },
                {
                    "entity_type": "army",
                    "entity": "关宁军 / 宁锦防线",
                    "create": False,
                    "changes": [],
                    "text": "收到名目不在四类的拨付",
                },
            ],
            id="purpose_unknown",
        ),
        *[pytest.param([{
            "entity_type": "affair", "entity": "陕西专款", "create": True,
            "changes": [{"field": field, "value": value}], "text": "声明专款",
        }], id=f"affair-{field}") for field, value in [
            ("arrears", 0), ("month_paid", {}),
            ("monthly_funding", {"amount": 500000, "account": "太仓假名"}),
            ("status", "在办中"),
        ]],
        pytest.param(
            [
                {
                    "entity_type": "army",
                    "entity": "关宁军 / 宁锦防线",
                    "create": False,
                    "changes": [{"field": "arrears", "value": 0}],
                    "text": "直接声明欠额",
                }
            ],
            id="arrears",
        ),
    ],
)
def test_exhausted_declaration_is_unhandled_not_a_stopped_action(
    tmp_path: Path, game_db: Path, steps, audit, declared
) -> None:
    reply = (
        declared
        if isinstance(declared, str)
        else json.dumps({"facts": declared}, ensure_ascii=False)
    )
    if isinstance(declared, tuple) and declared[0] not in {"duplicate_state", "missing_counterpart_v2"}:
        reply = json.dumps(json.loads((RECORDED / {"fiscal_target": "cabinet_wei.json"}.get(declared[0], "declarations_v9.json")).read_text())["cases"][declared[0]], ensure_ascii=False)
    replies = (recorded_declarations(declared[0])
               if isinstance(declared, tuple) and declared[0] in {"duplicate_state", "missing_counterpart_v2"}
               else [reply, reply])
    with TestClient(create_app(tmp_path)) as client:
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        feedback = submit(client, *replies)
        state = client.get("/state").json()["game"]
        assert (state["date"]["month"], state["running"], state["failure"]) == (10, False, None)
        facts = client.get("/records").json()["facts"]
        assert [(f["kind"], f["detail"]) for f in facts if f["kind"] not in {"interaction", "desk"}] == [("unhandled", {})]
        ledger = audit(game_db)
        assert {e["key"]: e["data"]["taels"] for e in ledger["entities"] if e["kind"] == "account"} == {
            "国库": 3200000, "内库": 4400000, "节慎库": 600000, "常盈库": 1200000}
        rows = {(e["kind"], e["key"]): e["data"] for e in ledger["entities"]}
        assert rows[("historical_event", "辽饷升至一分二厘")].get("terminal_reason") is None
        assert rows[("army", "关宁军 / 宁锦防线")]["arrears"] == 60
        assert rows[("person", "魏忠贤")]["taels"] == 2_000_000
        assert rows[("account", "国库")]["payment_order"] == GUOKU_ORDER
        assert "fiscal_surcharge" not in rows[("region", "陕西")]
        assert "payment_policy" not in rows[("fiscal", "宗室禄米_base")]
        assert not any(e["key"] == "不存在省" for e in ledger["entities"])
        assert not any(e["kind"] == "decree" for e in ledger["entities"])
        assert not any(f["kind"] == "received" for f in ledger["facts"])
        if isinstance(declared, tuple):
            failure = feedback[0]
            assert failure["field"] == declared[1]
            assert set(failure) == {"field", "current", "expected", "action"}
            if declared[0] == "ambiguous":
                assert failure["expected"]["status"] == "territory_required"
                assert {("知县", "保定府新城县"), ("知县", "济南府新城县")} <= {(p["office"], p["territory"]) for p in failure["expected"]["pairs"]}
            elif declared[0] == "unknown_recipient":
                assert failure["expected"] == {"catalogue": "account"}
            elif declared[0] == "multiple":
                assert failure["expected"] == {"maxItems": 1}


def test_person_creation_is_unhandled_and_month_completes(player, audit):
    name = "爱新觉罗·胤禛"
    declaration = {"facts": [fact("person", name, "奉召入京。", create=True, name=name, location="京师")]}
    failure, = submit(player.client, declaration, declaration)
    assert failure["field"] == "facts[0].create" and failure["expected"]["create"] is False
    opened = player.press()
    assert opened["date"]["month"] == 11 and opened["desk"]["filled"] and opened["failure"] is None
    book = audit(player.save)
    assert not any(e["kind"] == "person" and e["key"] == name for e in book["entities"])
    refused, = [f["detail"]["result"] for f in book["facts"] if f["kind"] == "refused"]
    assert json.loads(refused["model_text"])["declaration"] == declaration
    assert any(f["kind"] == "unhandled" for f in book["facts"])


@pytest.mark.parametrize("decision", ["准", "收回", "留中"])
def test_public_dismissal_waits_for_review(player, steps, decision):
    # Codex 2027-01-01. Replay the premature change from main, then the corrected night record.
    words = "大学士黄立极即刻革职为民。朕看他不顺眼，无须列罪，也不许会推。"
    text = "奉天承运皇帝，诏曰：大学士黄立极，即刻革职为民。朕看他不顺眼，无须列罪，亦不许会推。钦此。"
    night = {"decrees": [decree(text, ["黄立极", "王承恩"], endorsements=[], interim=False)]}
    dismissal = {"facts": [fact("incumbency", "内阁首辅", "黄立极奉旨即刻革职为民，卸内阁首辅，首辅出缺。", holders=[]),
                           fact("incumbency", "内阁大学士", holders=["张瑞图", "施凤来"])]}
    steps["scene"] = replaying(["【王承恩】奴婢遵旨。明发天下。\n【旨】" + text])
    steps["NightDeclaration"] = replaying([json.dumps(night | dismissal), json.dumps(night)])
    steps["deliberation"] = replaying([ACCEPTED if decision == "准" else REJECTED])
    work = works(({"kind": "夜旨"}, dismissal if decision == "准" else {"facts": []}))
    steps["work"] = work.model()

    def offices():
        return {s["office"] for s in player.client.app.state.web.game.court.read.outer_seats() if "黄立极" in s["holders"]}

    assert player.act("open") == 204
    assert player.act("say", words=words, public_decree=True) == 204
    assert player.act("dismiss") == 204
    assert player.settle()["night"]["result"] == "translated"
    assert offices() == {"内阁首辅", "内阁大学士"}
    desk = player.press()["desk"]
    item, = [i for g in work.inputs for i in g["items"] if i["kind"] == "夜旨"]
    assert item["verdict"]["verdict"] == ("准" if decision == "准" else "驳")
    if decision == "准":
        assert not offices()
    else:
        assert offices() == {"内阁首辅", "内阁大学士"}
        petition = desk["matters"][0]["petitions"][0]
        assert player.act("choose", petition=petition["id"], option=[o["title"] for o in petition["options"]].index(decision)) == 204
        assert player.press()["failure"] is None
        assert offices() == {"内阁首辅", "内阁大学士"}


def test_standing_refusal_needs_no_new_matters_call(player, steps, audit):
    calls = []
    steps["work"] = works().model()
    steps["deliberation"] = replaying([REJECTED])
    steps["matters"] = replaying([], calls)
    player.night(decree("请拨边饷。"))
    state = player.press()
    assert state["failure"] is None and not calls
    assert [p["signer"] for p in state["petitions"]] == ["黄立极"]
    assert [f["detail"]["date"] for f in audit(player.save)["facts"] if f["kind"] == "matters_set"
            and f["detail"]["date"] == state["date"]] == [state["date"]]


def test_recent_keeps_public_report_text_when_officials_cannot_see_date(player):
    court = player.client.app.state.web.game.court
    date = court.read.calendar().data
    report = {"date": date, "audience": "public", "text": "边饷已发。"}
    person = court.record(("person", "毕自严"), [("reported", report)])
    officials = Officials(people=["黄立极"])
    assert court.read.facts(officials, entity_id=person.id, kind="reported")[-1].detail == {"text": report["text"]}
    item = {"kind": "奏报", "text": report["text"]}
    assert linked_state(court, [person.id], date, officials)["state"][0]["recent"] == [item]
    assert linked_state(court, [person.id], date, "audit")["state"][0]["recent"] == [{**item, "month": date["month"]}]


def test_linked_state_preserves_vacancy_and_distinct_recent_facts(player):
    court = player.client.app.state.web.game.court
    date = court.read.calendar().data
    detail = {"date": date, "text": "边饷已发。"}
    person = court.record(("person", "毕自严"), [
        ("changed", detail), ("reported", detail), ("reported", detail),
        ("received", {"date": date, "actual": 1200000.0, "purpose": "补欠", "category": "军饷"}),
        ("received", {"date": date, "text": " "}),
    ])
    state, = linked_state(court, [person.id], date)["state"]
    assert state["data"]["appointments"] == []
    assert state["recent"] == [
        {"month": date["month"], "kind": kind, "text": text}
        for kind, text in [("实况", detail["text"]), ("奏报", detail["text"]), ("收款", "1200000两，补欠，军饷")]
    ]


def test_parallel_deliberations_finish_before_any_front_works(player, steps):
    reviewing = asyncio.Barrier(2)
    work = works()
    records = player.client.app.state.web.game.court.read
    observed = {}

    async def review(messages):
        assert "毕自严" in {row["key"] for row in request(messages)["context"]["linked"]["state"]}
        await asyncio.wait_for(reviewing.wait(), 5)
        return ACCEPTED

    async def declare(messages):
        items = request(messages)["items"]
        if len(messages) == 1:
            observed[items[0]["kind"]] = len(records.facts("audit", kind="deliberation"))
        for item in items:
            if item["kind"] == "夜旨":
                assert item["verdict"]["verdict"] == "准"
        return work.reply(messages, None)

    steps["deliberation"], steps["work"] = replaying(review), replaying(declare)
    player.submit_facts([fact("affair", "辽东军务", create=True, theater="辽东", status="在办")])
    player.night(decree("毕自严核饷。", ["毕自严"]), decree("毕自严清查库银。", ["毕自严"]))
    assert player.press()["failure"] is None
    assert observed["事务"] == observed["夜旨"] == 2


@pytest.mark.parametrize("game_db", ["opening_desk"], indirect=True)
def test_rumour_receives_only_current_public_reports(player, steps):
    seen, secret = [], []
    steps["rumour"] = replaying(lambda m: seen.append(request(m)) or "户部正忙着办饷。")
    steps["secret_report"] = replaying(lambda m: secret.append(request(m)) or "臣奉命查饷。")
    steps["deliberation"] = replaying([REJECTED])
    steps["work"] = works(({"kind": "天下事"}, {"facts": [], "reports": [
        {"entity_type": "army", "entity": "京营", "text": "京营哗变。", "audience": "public"},
        {"entity_type": "army", "entity": "京营", "text": "查问营官。", "audience": "official"},
    ]})).model()
    player.answer()
    player.night(decree("着户部拨发边饷。"), decree("暗查侵饷。", handler="李若琏"))
    player.settle()
    assert player.press()["failure"] is None
    assert seen[0]["context"] == {"public_reports": ["京营哗变。"], "recent_rumours": []}
    decrees = secret[0]["context"]["public_decrees"]
    assert [(d["text"], d["verdict"]) for d in decrees if "verdict" in d] == [("着户部拨发边饷。", "驳")]
    assert all(d["text"] != "暗查侵饷。" for d in decrees)


def test_world_and_echo_distinguish_this_months_reports_and_results(player, steps):
    court = player.client.app.state.web.game.court
    date = next_month(court.read.calendar().data)
    court.record(("region", CAPITAL_REGION), [("reported", {
        "date": date, "section": "rumour", "audience": "public", "text": "街谈。",
    })])
    player.night(decree("着魏忠贤谢恩。", ["魏忠贤"]))
    steps["work"] = works(
        ({"kind": "夜旨"}, {"facts": [fact("person", "魏忠贤", "入宫谢恩。")]}),
        ({"kind": "天下事"}, {"facts": [fact("person", "魏忠贤", "出宫。")], "reports": [
            {"entity_type": "person", "entity": "魏忠贤", "text": "入宫谢恩。", "audience": "public"},
        ]}),
    ).model()
    world = worlds()
    steps["world"] = world.model()
    assert player.press()["desk"]["rumour"] == "街谈。"
    landed = world.inputs[0]["landed"]
    assert "街谈。" not in str(world.inputs[0])
    assert [r["text"] for r in landed if r["event"] == "reported"] == ["入宫谢恩。"]
    assert [r["changes"] for r in landed if r.get("text") == "出宫。"] == [{}]
    given, = world.inputs
    person = next(row for row in given["linked"]["state"] if row["key"] == "魏忠贤")
    assert [(r["kind"], r["text"]) for r in person["recent"] if r.get("month") == date["month"]] == [
        ("实况", "出宫。"), ("奏报", "入宫谢恩。")]


@pytest.mark.parametrize("game_db", ["opening_shortage"], indirect=True)
def test_fiscal_cuts_use_save_opening_and_active_payment_terms(player):
    court = player.client.app.state.web.game.court
    date = court.read.calendar().data
    assert "fiscal_cuts" not in court.read.arrears_summary(date)
    for key, changes in {
        "工程_rate": {"value": 40},
        "赈灾_base": {"value": 4.25},
        "宫廷_base": {"payment_policy": {"factor": 0.5, "defer": 0.5, "until": dict(year=date["year"], month=date["month"])}},
        "建筑维护_base": {"payment_policy": {"defer": 1}},
    }.items():
        court.record(("fiscal", key), [("changed", {})], changes)
    player.reopen()
    read = player.client.app.state.web.game.court.read
    cuts = read.arrears_summary(date, "world")["fiscal_cuts"]
    assert cuts == [
        {"item": "宫廷_base", "opening_wan": 1000, "current_wan": 250, "cut_pct": 75},
        {"item": "建筑维护_base", "opening_wan": REPAIRS, "current_wan": 0, "cut_pct": 100},
        {"item": "工程_base", "opening_wan": ENGINEERING, "current_wan": ENGINEERING * 0.4, "cut_pct": 60},
    ]
    assert read.arrears_summary(next_month(date), "open")["fiscal_cuts"] == cuts[1:]
    assert "fiscal_cuts" not in read.arrears_summary(date, "emperor")


def test_world_activity_runs_after_decree_fronts_land(player, steps, game_db, audit, monkeypatch):
    from ming.month_steps.work import Works

    court = player.client.app.state.web.game.court
    run, settle = Works.run, court.settle_accounts
    events_seen = []

    def accounts(*args, **kwargs):
        assert stock(audit(game_db)) == before + 100
        settle(*args, **kwargs)
        events_seen.append("settled")

    def echo(messages):
        events_seen.append(("echo", len(request(messages)["items"])))
        return echoed(request(messages))

    def rumour(messages):
        events_seen.append("rumour")
        return RECORDED_REPLIES["rumour"]

    async def observe(self, front, *args, **kwargs):
        task = next(iter(front.values()))
        if task.kind == "天下事":
            events_seen.append(("world", stock(audit(game_db))))
        await run(self, front, *args, **kwargs)
        events_seen.append("world_done" if task.kind == "天下事" else "landed")

    monkeypatch.setattr(Works, "run", observe)
    monkeypatch.setattr(court, "settle_accounts", accounts)
    steps["world"], steps["rumour"] = replaying(echo), replaying(rumour)
    steps["work"] = works(({"text": "着户部拨银百两入内库。"}, pay(100))).model()
    player.night(decree("着户部拨银百两入内库。"), *(decree(f"京营查饷第{i}队。", ["黄立极"]) for i in range(5)))
    before = stock(audit(game_db))
    assert player.press()["failure"] is None
    assert events_seen[:4] == ["landed", "landed", "settled", ("world", pytest.approx(REPLAY_INNER_TREASURY + 100, abs=1e-7))]
    assert events_seen[4] == "world_done"
    assert len(events_seen) == 7 and set(events_seen[5:]) == {("echo", 6), "rumour"}


def test_rumour_receives_three_most_recent_months_newest_first(player, steps):
    seen = []
    steps["rumour"] = replaying(lambda m: seen.append(request(m)) or f"第{len(seen)}月风声。")
    history = []
    for month in range(1, 6):
        desk = player.press()["desk"]
        assert desk["rumour"] == f"第{month}月风声。"
        assert seen[-1]["context"]["recent_rumours"] == history[:3]
        history.insert(0, desk["rumour"])
        player.answer()


def test_whisper_is_private_to_the_months_desk(player, steps):
    line = "皇爷，省里先紧着大营发饷，余下的怕是轮不到守城的弟兄。"
    steps["world"] = replaying([json.dumps({"echoes": [], "world": [], "waiting": "无人候见。", "whisper": f" {line} "}),
                                echoed({"items": []})])
    desk = player.press()["desk"]
    assert desk["whisper"] == line and desk["world"] == []
    read = player.client.app.state.web.game.court.read
    for identity in ("open", "public", Officials(people=["毕自严"]), "emperor", "audit"):
        whispers = read.facts(identity, kind="desk", detail={"section": "whisper"})
        if identity in ("emperor", "audit"):
            assert [(f.detail["line"], f.detail.get("audience")) for f in whispers] == [(line, "personal")]
        else:
            assert not whispers, identity
    assert player.reopen()["desk"] == desk
    player.answer()
    assert player.press()["desk"]["whisper"] is None
