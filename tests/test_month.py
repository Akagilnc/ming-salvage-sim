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
from ming.middle.view import Officials
from ming.month_steps.agenda import world_front
from ming.month_steps.bench import Bench
from ming.month_steps.matters import Docket, NewMatters, references
from ming.web import create_app
from tests.desk_models import choose_all, decree, nightly, recorded_declarations, request, works, worlds
from tests.recorded import CENTRAL_PAY, GRANTS, OPENING_INCOME, GARRISON_LOSS, INNER_INCOME, OPENING_NET, OPENING_TAXES, RECORDED, REPLAY_INNER_INCOME, REPLAY_INNER_TREASURY, REPLAY_TREASURY, SALARY_SHORTFALL
from tests.test_court import fact, reopening, replaying, retried
from tests.test_desk import ACCEPTED, REJECTED, player

__all__ = ["player"]

GUOKU_ORDER = [
    "军饷",
    "官俸_base",
    "宗室禄米_base",
    "赈灾_base",
    "工程_base",
    "建筑维护_base",
]
ARMY_ORDER = [
    "京营", "关宁军 / 宁锦防线", "山海关守军", "宣大边军", "蓟镇兵", "登莱兵与水师",
    "东江镇", "陕西边军", "南京守备军", "福建水师", "广东水师", "西南土司兵",
]
BORDER_ORDER = ["军饷", "宗室禄米_base", "官俸_base", "赈灾_base", "建筑维护_base", "工程_base"]
BORDER_ARMIES = [
    "关宁军 / 宁锦防线", "宣大边军", "蓟镇兵", "山海关守军", "陕西边军", "登莱兵与水师",
    "东江镇", "京营", "南京守备军", "福建水师", "广东水师", "西南土司兵",
]


@pytest.mark.parametrize("override", [{}, {"embezzlement_rate": 1}])
def test_provincial_pay_and_store_survive_reopening(game_db, override):
    with closing(Court(game_db)) as court:
        if override:
            court.record(("region", "陕西"), [("changed", {})], override)
        court.settle_accounts(court.read.calendar())
    with closing(Court(game_db)) as court:
        regions = {r.key: r for r in court.read.entities("audit", kind="region", key=["陕西", "南直隶 / 南京"])}
        stores = {key: r.data["fiscal"]["settle"]["st"]["省库库银"] for key, r in regions.items()}
        army, = court.read.entities("audit", kind="army", key="陕西边军")
        pay, = court.read.facts("audit", kind="monthly_payment", entity_id=army.id)
        grant, = court.read.facts("audit", kind="monthly_payment", entity_id=regions["陕西"].id, detail={"category": "京运补"})
    net = 4 * .94 * (0 if override else .9)
    available = (5.0563 + 2.1969011325) * .55 - 2.1969011325 + net
    assert figures(grant.kind, "陕西", grant.detail)["received"] == pytest.approx(net)
    assert grant.detail["net"] == pytest.approx(net)
    assert grant.detail["jingyun_loss"] == pytest.approx(4 * .06)
    assert grant.detail["embezzlement_loss"] == pytest.approx(4 * .94 - net)
    assert pay.detail["account"] == "陕西" and pay.detail["limit_reason"] == "balance"
    assert army.data["month_paid"]["amount"] == pytest.approx(available)
    assert army.data["arrears"] == pytest.approx(25 + 5.88 - available)
    assert stores == pytest.approx({"陕西": 0, "南直隶 / 南京": 35.9535 * .82 - 14.7235 - 3.45})


@pytest.mark.parametrize(("change", "assessed", "pool"), [
    ({}, 35.9535, 14.7235),
    ({"remittance_retention": .5}, 35.9535, 14.7235 / 2),
    ({"hidden_land": 580}, 37.9535, 14.7235 + 2 * 14.7235 / 35.9535),
    ({"opening_hidden_land": 580, "hidden_land": 580}, 35.9535, 14.7235),
    ({"opening_hidden_land": 580, "hidden_land": 480}, 36.4535, 14.7235 + 100 * .005 * 14.7235 / 35.9535),
    ({"fiscal_surcharge": 3}, 38.9535, 17.7235),
])
def test_nanjing_remittance_and_provincial_store(game_db, change, assessed, pool):
    key = "南直隶 / 南京"
    with closing(Court(game_db)) as court:
        if change:
            court.record(("region", key), [("changed", {})], change)
        court.settle_accounts(court.read.calendar())
        region, = court.read.entities("audit", kind="region", key=key)
        receipt, = court.read.facts("audit", kind="monthly_income", detail={"category": "起运", "source": key})
        retention, = court.read.facts("audit", kind="monthly_retention", entity_id=region.id)
    assert receipt.detail["amount"] == pytest.approx(pool * .95 * .95)
    assert retention.detail["retained"] == pytest.approx(assessed * .82 - pool)
    assert region.data["fiscal"]["settle"]["st"]["省库库银"] == pytest.approx(retention.detail["retained"] - 3.45)


def test_fallen_province_loses_its_store(game_db):
    with closing(Court(game_db)) as court:
        region, = court.read.entities("audit", kind="region", key="南直隶 / 南京")
        fiscal = region.data["fiscal"]
        fiscal["settle"]["st"]["省库库银"] = 5.0
        court.record(("region", region.key), [("changed", {})], {"fiscal": fiscal, "controlled_by": "后金"})
        court.settle_accounts(calendar := court.read.calendar())
        region, = court.read.entities("audit", kind="region", key=region.key)
        assert region.data["fiscal"]["settle"]["st"]["省库库银"] == 0.0
        loss, = court.read.facts("audit", kind="province_lost", entity_id=region.id)
        assert loss.detail == {"date": calendar.data, "lost": 5.0, "unit": "万两"}


@pytest.mark.parametrize("game_db", ["opening_desk"], indirect=True)
def test_central_armies_precede_proportional_provincial_grants(game_db):
    with closing(Court(game_db)) as court:
        court.record(("account", "国库"), [("changed", {})],
                     {"taels": 0, "payment_order": [*GUOKU_ORDER[1:3], "军饷", *GUOKU_ORDER[3:]]})
        court.settle_accounts(court.read.calendar())
        payments = court.read.facts("audit", kind="monthly_payment", entity_id=list(court.read.named_entities([("account", "国库")])))
        grants = [f.detail for f in payments if f.detail["category"] == "京运补"]
        regions = [r.id for r in court.read.entities("audit", kind="region")]
        pay = court.read.facts("audit", kind="monthly_payment", entity_id=regions, detail={"category": "军饷"})
        assert 0 <= court.read.treasury(live=True)["国库"] < 1e-7
        unpaid = court.read.arrears_summary(next_month(court.read.calendar().data))["unpaid_last_month_wan"]
    k = (OPENING_INCOME - 25 - 66 - CENTRAL_PAY) / sum(GRANTS.values())
    assert 0 < k < 1
    assert "京运补" not in unpaid
    assert (provincial := sum(f.detail["unpaid"] for f in pay)) > 0
    assert unpaid["军饷"] == round(CENTRAL_PAY * .06 + provincial, 2)
    assert {g["recipient"]: g["paid"] for g in grants} == pytest.approx({r: due * k for r, due in GRANTS.items()})
    assert all(g["limit_reason"] == "balance" and g["unpaid"] == pytest.approx(g["due"] * (1 - k)) for g in grants)


@pytest.mark.parametrize("game_db", ["opening_desk"], indirect=True)
def test_opening_treasury_receives_net_remittances_and_controlled_tax_shares(game_db):
    with closing(Court(game_db)) as court:
        before = court.read.treasury(live=True)
        court.settle_accounts(court.read.calendar())
        after = court.read.treasury(live=True)
        income = [f.detail for f in court.read.facts("audit", kind="monthly_income") if f.detail["account"] == "国库"]
    inner_net = (after["内库"] - before["内库"]) / 10_000
    assert 0 <= inner_net <= 2.5 and inner_net == pytest.approx(INNER_INCOME - 15)
    assert after["国库"] - before["国库"] == pytest.approx(OPENING_NET * 10_000)
    for category, total in OPENING_TAXES.items():
        assert sum(d["amount"] for d in income if d["category"] == category) == pytest.approx(total)
    shaanxi = next(d for d in income if d["category"] == "起运" and d["source"] == "陕西")
    assert shaanxi["unit"] == "万两"
    gross = 2.1969011325
    assert {k: shaanxi[k] for k in ("gross", "collected", "pool", "transit_loss", "central_loss", "amount")} == pytest.approx({
        "gross": gross, "collected": (5.0563 + gross) * .55, "pool": gross, "transit_loss": gross * .07,
        "central_loss": gross * .93 * .05, "amount": gross * .93 * .95,
    })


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
    assert unpaid["军饷"] == 21.82
    assert work.inputs[0]["fiscal_pressure"] == {
        **pressure, "unpaid_last_month_wan": {**unpaid, "军饷": 22.15},
    }
    assert unpaid["官俸_base"] == round(SALARY_SHORTFALL - 14.4, 2)
    assert "宫廷_base" not in unpaid
    armies = pressure["army_arrears"]
    assert armies[0] == {"army": "关宁军 / 宁锦防线", "arrears_wan": 74.4, "arrears_months": 5.2}
    assert {"army": "山海关守军", "arrears_wan": 9.08, "arrears_months": 2.9} in armies


@pytest.mark.parametrize("game_db", ["approved_night"], indirect=True)
def test_terminal_front_stops_later_work_and_reaches_command(player, steps):
    ending = {"ending": "边军哗变入关", "title": "宁锦兵变", "epitaph": "关宁久欠，士卒弃守，清兵遂陷京师。"}
    work = works(({"kind": "夜旨"}, {"facts": [fact("world", "天下", game_over=ending)]}))
    steps["work"] = work.model()
    game = player.client.app.state.web.game
    state = player.client.portal.call(game.command, "month", {})
    assert state["game_over"] == ending
    assert len(work.inputs) == 1
    read = game.court.read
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


def test_raising_tax_bases_increases_monthly_treasury_income(player):
    player.night(facts=[fact("fiscal", "盐税_base", value=30), fact("fiscal", "商税_base", value=10)])
    assert player.press()["failure"] is None
    court = player.client.app.state.web.game.court
    income = court.read.facts("audit", kind="monthly_income", detail={"account": "国库"})
    for category, expected in (("盐税", 30), ("商税", 10 * 75 / 77)):
        assert sum(f.detail["amount"] for f in income if f.detail["category"] == category) == pytest.approx(expected)


def test_transit_loss_applies_after_arrears_before_taicang(game_db):
    with closing(Court(game_db)) as court:
        court.record(("region", "陕西"), [("changed", {})], {"arrears_rate": .9, "transit_loss_rate": .2})
        court.settle_accounts(court.read.calendar())
        receipt, = court.read.facts("audit", kind="monthly_income", detail={"category": "起运", "source": "陕西"})
    shipped = (5.0563 + 2.1969011325) * .1
    assert receipt.detail["pool"] == pytest.approx(shipped)
    assert receipt.detail["transit_loss"] == pytest.approx(shipped * .2)
    assert receipt.detail["amount"] == pytest.approx(shipped * .8 * .95)


@pytest.mark.parametrize(("change", "health"), [({"arrears_rate": .9}, .1), ({"controlled_by": "后金"}, 0)])
def test_provincial_control_and_collection_drive_local_and_inner_income(game_db, change, health):
    capital, nanjing = "北直隶 / 京师", "南直隶 / 南京"
    with closing(Court(game_db)) as court:
        for key in (capital, nanjing):
            court.record(("region", key), [("changed", {})], change)
        court.settle_accounts(court.read.calendar())
        if not health:
            army, = court.read.entities("audit", kind="army", key="京营")
            pay, = court.read.facts("audit", kind="monthly_payment", entity_id=army.id)
            assert pay.detail["account"] == "国库"
            assert not court.read.facts("audit", kind="monthly_payment", detail={"recipient": capital})
        amounts = {(f.detail["category"], f.detail["source"]): f.detail["amount"]
                   for f in court.read.facts("audit", kind="monthly_income")}
    assert amounts["皇庄", "皇庄_base"] == pytest.approx(12 * health)
    assert amounts["织造_base", "织造_base"] == pytest.approx(3 * (health + .8) / 2)
    assert amounts["矿税_base", "矿税_base"] == pytest.approx(2 * (11.81 - .7 - .82 + 2 * health) / 17)
    for key, assessed, transit, building, output in (
        (capital, 4 + 3.694275, .02, "崇文门钞关", 4 * .62),
        (nanjing, 30 + 5.9535, .05, "南京户部库", 6 * .68),
    ):
        assert amounts.get(("起运", key), 0) == pytest.approx(assessed * health * (1 - transit) * .95)
        assert amounts.get(("建筑产出", building), 0) == pytest.approx(output * health)


@pytest.mark.parametrize("unrest", [90, 100])
def test_unrest_reduces_granary_support(game_db, unrest):
    with closing(Court(game_db)) as court:
        court.record(("region", "北直隶 / 京师"), [("changed", {})], {"arrears_rate": .5, "unrest": unrest})
        court.settle_accounts(court.read.calendar())
        outputs = court.read.facts("audit", kind="monthly_output", detail={"source": "京师常平仓", "field": "public_support"})
        assert [f.detail["actual"] for f in outputs] == pytest.approx([2 * .48 * .5 * .1] if unrest == 90 else [])


@pytest.mark.parametrize("surcharge", [-8, 0, 3])
def test_surcharge_increases_remittance_when_collection_is_below_quota(game_db, surcharge):
    with closing(Court(game_db)) as court:
        court.record(("region", "陕西"), [("changed", {})], {"arrears_rate": .9, "fiscal_surcharge": surcharge})
        court.settle_accounts(court.read.calendar())
        income = next(f.detail for f in court.read.facts("audit", kind="monthly_income")
                      if f.detail["category"] == "起运" and f.detail["source"] == "陕西")
    collected = max(0, 5.0563 + 2.1969011325 + surcharge) * .1
    assert (income["collected"] == 0 == income["gross"]) if surcharge < 0 else (income["collected"] < income["gross"])
    assert income["amount"] == pytest.approx(collected * .93 * .95)


def test_jingyun_loss_reduces_army_receipt_without_reducing_treasury_spending(game_db):
    with closing(Court(game_db)) as court:
        court.record(("fiscal", "central_jingyun_human_loss_rate"), [("changed", {})], {"value": 8})
        court.settle_accounts(court.read.calendar())
        army, = court.read.entities("audit", kind="army", key="关宁军 / 宁锦防线")
        payment, = court.read.facts("audit", kind="monthly_payment", entity_id=army.id)
        assert court.read.treasury(live=True)["国库"] == pytest.approx(REPLAY_TREASURY)
    loss = 14.4 * (.08 + .02)
    result = figures(payment.kind, army.key, payment.detail)
    assert result["received"] == pytest.approx(14.4 - loss)
    assert result["loss"] == pytest.approx(loss)
    assert payment.detail["paid"] == pytest.approx(14.4)
    assert payment.detail["loss"] == pytest.approx(loss)
    assert payment.detail["unpaid"] == pytest.approx(loss)
    assert army.data["month_paid"]["amount"] == pytest.approx(14.4 - loss)
    assert army.data["arrears"] == pytest.approx(60 + loss)


@pytest.mark.parametrize("game_db", ["payment_night"], indirect=True)
@pytest.mark.parametrize("payments", ["combined", "split"])
def test_a_decree_pays_both_sides_before_its_answer(game_db: Path, payments, steps, audit) -> None:
    work = works(({"kind": "夜旨"}, json.loads((RECORDED / f"month_two_payments_{payments}.txt").read_text())))
    steps["work"] = work.model()
    with reopening(game_db.parent) as reopen:
        client = reopen()
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        with sqlite3.connect(game_db) as connection:
            connection.execute("CREATE TRIGGER stop BEFORE INSERT ON facts WHEN NEW.kind='desk' AND "
                               "json_extract(NEW.detail,'$.section')='echo' BEGIN SELECT RAISE(ABORT,'stop'); END")
        client.post("/actions", json={"action": "month"}).raise_for_status()
        client.portal.call(client.app.state.web.game.drain)
        stopped = client.get("/state").json()["game"]
        assert stopped["failure"] and not stopped["desk"]["filled"]
        assert sorted(f["kind"] for f in audit(game_db)["facts"] if f["kind"] in {"worked", "received"}) == ["received", "received", "worked"]
        with sqlite3.connect(game_db) as connection:
            connection.execute("DROP TRIGGER stop")
        client.post("/actions", json={"action": "retry"}).raise_for_status()
        client.portal.call(client.app.state.web.game.drain)
        state = client.get("/state").json()["game"]
        assert (state["failure"], state["date"]["month"]) == (None, 11)
        ledger = audit(game_db)
        client = reopen()
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        client.portal.call(client.app.state.web.game.drain)
        assert client.get("/state").json()["game"]["desk"] == state["desk"]
        assert audit(game_db) == ledger
    decree = next(e["id"] for e in ledger["entities"] if e["kind"] == "decree")
    assert [e["decree_id"] for e in state["desk"]["echoes"]] == [decree]
    assert {e["key"]: e["data"]["taels"] for e in ledger["entities"] if e["kind"] == "account"} == pytest.approx(
        {"国库": REPLAY_TREASURY - 300000, "内库": REPLAY_INNER_TREASURY, "节慎库": 630000, "常盈库": 1250000})
    transfers = [f["detail"] for f in ledger["facts"] if f["kind"] == "changed" and "taels" in f["detail"]["nominal"]]
    received = [f for f in ledger["facts"] if f["kind"] == "received"]
    assert [(t["nominal"]["taels"], t["actual"]["taels"], t["origin_ref"]) for t in transfers] == [
        (-100000, -100000, decree), (-200000, -200000, decree)]
    names = {e["id"]: e["key"] for e in ledger["entities"]}
    assert [(names[f["entity_id"]], f["detail"]["actual"], f["detail"]["origin_ref"]) for f in received] == [
        ("陕西十万两赈银起解", 100000, decree), ("关宁二十万两补欠饷银起解", 200000, decree)]


def test_a_transfer_beyond_the_stock_pays_what_there_is(game_db: Path, steps, audit) -> None:
    steps["NightDeclaration"] = replaying([
        nightly(json.loads((RECORDED / "month_money_once_5000000.json").read_text())["reply"])])
    with TestClient(create_app(game_db.parent)) as client:
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        for action in ("open", "dismiss"):
            client.post("/actions", json={"action": action}).raise_for_status()
        client.portal.call(client.app.state.web.game.drain)
        reports = client.app.state.web.game.court.read.facts(Officials(people=["郭允厚"]), kind="reported")
    ledger = audit(game_db)
    public = audit(game_db, identity="public")
    # The office may hold that everything was paid; only the ledger knows better.
    assert reports and all(set(f.detail) == {"text"} for f in reports)
    assert not [e for e in public["entities"] if e["kind"] == "account"]
    assert not [f for f in public["facts"] if f["kind"] == "reported" or {"nominal", "actual"} & f["detail"].keys()]
    assert {e["key"]: e["data"]["taels"] for e in ledger["entities"] if e["kind"] == "account"} == {
        "国库": 0, "内库": 7600000, "节慎库": 600000, "常盈库": 1200000}
    assert [(f["detail"]["nominal"], f["detail"]["actual"], f["detail"]["source"])
            for f in ledger["facts"] if f["kind"] == "received"] == [(5000000, 3200000, "国库")]


BUILDING_REPLY = (RECORDED / "month_fiscal_building.txt").read_text()
DEBT = {
    "recording": (RECORDED / "month_fiscal_payments.txt").read_text(),
    "army_arrears": 60,
    "salary_arrears": (0,),
    "dues": (66,),
    "receipts": [],
    "quota": 2.1969011325,
    "prior_paid": 0,
    "stipend_arrears": 0,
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
        result = references(SimpleNamespace(deps=Docket(court, "open", set())), output)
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
        references(SimpleNamespace(deps=Docket(court, "open", set())), output)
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


@pytest.mark.parametrize(("signer", "field"), [
    ("查无此人", "matters[0].signers[0]"),
    ("毕自严", "fiscal_events"),
])
def test_matter_references_retry_unknown_signer_or_missing_levy(game_db, signer, field):
    output = NewMatters.model_validate({"matters": [{"title": "议饷", "signers": [signer], "about": []}]})
    with closing(Court(game_db)) as court, pytest.raises(ModelRetry) as error:
        references(SimpleNamespace(deps=Docket(court, "open", {"辽饷升至一分二厘"})), output)
    assert json.loads(str(error.value))["field"] == field


@pytest.mark.parametrize(
    ("opening_db", "case"),
    [
        (
            None,
            {
                "recording": (RECORDED / "month_fiscal_policy.txt").read_text(),
                "army_arrears": 41.2,
                "salary_arrears": (25, 25, 25, 25),
                "dues": (33, 33, 33, 66),
                "receipts": [("补欠", 200000, 188000, None)],
                "quota": 5.1969011325,
            },
        ),
        (
            None,
            {
                "army_arrears": 0,
                "salary_arrears": (0, 0),
                "dues": (66, 66),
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
                "salary_arrears": (SALARY_SHORTFALL, 2 * SALARY_SHORTFALL),
                "dues": (66, 66),
                "receipts": [
                    ("补欠", 5000000, 0, "balance"),
                    ("当月饷", 5000000, 0, "balance"),
                    ("犒赏", 50000, 0, "balance"),
                    ("专项", 60000, 0, "balance"),
                ],
                "stipend_arrears": 66,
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
    steps["NightDeclaration"] = replaying(
        recorded_declarations("shared_obligation") if case["recording"] == "shared_obligation" else [nightly(recording)]
    )
    with reopening(game_db.parent) as reopen:
        client = reopen()
        client.post("/actions", json={"action": "load", "save": game_db.name})
        for index, due in enumerate(case["dues"]):
            if case.get("interrupt") and index == 0:
                with sqlite3.connect(game_db) as connection:
                    connection.execute("CREATE TRIGGER interrupt BEFORE INSERT ON facts WHEN NEW.kind='month_accounts' BEGIN SELECT RAISE(ABORT, 'injected settlement failure'); END")
            if index == 0:
                # What a night puts on the ledger is there before its month is settled.
                for action in ("open", "dismiss"):
                    client.post("/actions", json={"action": action}).raise_for_status()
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
            assert rows[("fiscal", "宗室禄米_base")]["arrears"] == case["stipend_arrears"] * (index + 1)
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
            stipends = [
                f["detail"]
                for f in ledger["facts"]
                if f["kind"] == "monthly_payment"
                and f["detail"]["recipient"] == "宗室禄米_base"
            ]
            assert (stipends[-1]["due"], stipends[-1]["paid"]) == (due, due - case["stipend_arrears"])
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
                         f["detail"]["account"], f["detail"]["recipient"])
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
                assert next(f["detail"]["due"] for f in reversed(ledger["facts"]) if f["kind"] == "monthly_payment" and f["detail"]["recipient"] == "建筑维护_base") == pytest.approx(32 + case.get("maintenance", 0))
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
        (1631, ("month_fiscal_1631-haiku.json", "辽饷升至一分二厘", None, 51.79786519425)),
        (1631, ("month_fiscal_1631.json", "辽饷升至一分二厘", "已准", 69.063820259)),
        (1640, ("month_fiscal_1640.json", "剿饷议停", "已停", 51.79786519425)),
        pytest.param(1631, ("month_fiscal_reject.txt", "辽饷升至一分二厘", "已驳", 51.79786519425), id="rejected"),
    ],
    indirect=["opening_db"],
)
def test_a_due_levy_is_put_to_the_emperor_and_changes_only_as_declared(
    opening_db, game_db: Path, steps, audit, case: tuple
) -> None:
    file, levy, reason, levied = case
    recording = json.loads((RECORDED / file).read_text())
    declaration = json.loads(recording["Declaration"][0]) if "Declaration" in recording else recording
    asked = []
    steps["matters"] = replaying(lambda messages: json.dumps({"matters": [{
        "title": event["entity"], "signers": ["毕自严"], "about": [{"entity_type": "historical_event", "entity": event["entity"]}],
    } for event in asked.append(json.loads(messages[0].parts[0].content)) or asked[-1]["fiscal_events"]]}, ensure_ascii=False))
    steps["work"] = works(({"kind": "御批"}, declaration)).model()
    with TestClient(create_app(game_db.parent)) as client:
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        outcomes = []
        for _ in range(3):
            client.post("/actions", json={"action": "month"}).raise_for_status()
            client.portal.call(client.app.state.web.game.drain)
            state = client.get("/state").json()["game"]
            assert state["failure"] is None
            choose_all(client)
            client.portal.call(client.app.state.web.game.drain)
            ledger = audit(game_db)
            outcomes.append((
                next(e["data"].get("terminal_reason") for e in ledger["entities"]
                     if (e["kind"], e["key"]) == ("historical_event", levy)),
                sum(e["data"]["fiscal"]["settle"]["p"]["三饷应征"] for e in ledger["entities"]
                    if e["kind"] == "region" and "settle" in e["data"].get("fiscal", {})),
            ))
            steps["work"] = works().model() if len(outcomes) == 2 else works(({"kind": "御批"}, declaration)).model()
    assert [[e["entity"] for e in given["fiscal_events"]] for given in asked] == [[levy]]
    # Nothing moves until the answer is worked; the next assessment levies by it.
    assert [outcome for outcome, _ in outcomes] == [None, reason, reason]
    assert outcomes[-1][1] == pytest.approx(levied)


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
        pytest.param([
            {"entity_type": "office", "entity": "户部郎中", "create": False, "text": "",
             "changes": [{"field": "external", "value": True}]},
        ], id="unplaced_incumbent"),
        pytest.param((RECORDED / "month_invalid.txt").read_text(), id="invalid_shape"),
        pytest.param(
            [
                {
                    "entity_type": "historical_event",
                    "entity": "辽饷升至一分二厘",
                    "create": False,
                    "changes": [{"field": "terminal_reason", "value": "不准"}],
                    "text": "结局不在该事件的闭集里",
                }
            ],
            id="terminal_reason",
        ),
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
                                "宗室禄米_base",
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
    reply = nightly(reply)
    received = []
    steps["NightDeclaration"] = replaying(
        recorded_declarations(declared[0])
        if isinstance(declared, tuple) and declared[0] in {"duplicate_state", "missing_counterpart_v2"}
        else [reply, reply], received,
    )
    with TestClient(create_app(tmp_path)) as client:
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        for action in ("open", "dismiss"):
            client.post("/actions", json={"action": action}).raise_for_status()
        client.portal.call(client.app.state.web.game.drain)
        state = client.get("/state").json()["game"]
        assert (state["date"]["month"], state["running"], state["failure"]) == (10, False, None)
        assert state["night"]["result"] == "unhandled"
        facts = client.get("/records").json()["facts"]
        assert {f["kind"] for f in facts if f["kind"] not in {"interaction", "desk"}} == {"unhandled"}
        assert all(not f["detail"] for f in facts if f["kind"] == "unhandled")
        ledger = audit(game_db)
        assert {e["key"]: e["data"]["taels"] for e in ledger["entities"] if e["kind"] == "account"} == {
            "国库": 3200000, "内库": 4400000, "节慎库": 600000, "常盈库": 1200000}
        rows = {(e["kind"], e["key"]): e["data"] for e in ledger["entities"]}
        assert rows[("historical_event", "辽饷升至一分二厘")].get("terminal_reason") is None
        assert rows[("army", "关宁军 / 宁锦防线")]["arrears"] == 60
        assert rows[("account", "国库")]["payment_order"] == GUOKU_ORDER
        assert "fiscal_surcharge" not in rows[("region", "陕西")]
        assert "payment_policy" not in rows[("fiscal", "宗室禄米_base")]
        assert not any(e["key"] == "不存在省" for e in ledger["entities"])
        assert not any(e["kind"] == "decree" for e in ledger["entities"])
        assert not any(f["kind"] == "received" for f in ledger["facts"])
        if isinstance(declared, tuple):
            failure = retried(received)[0]
            assert failure["field"] == declared[1]
            assert set(failure) == {"field", "current", "expected", "action"}
            if declared[0] == "ambiguous":
                assert failure["expected"]["status"] == "territory_required"
                assert {("知县", "保定府新城县"), ("知县", "济南府新城县")} <= {(p["office"], p["territory"]) for p in failure["expected"]["pairs"]}
            elif declared[0] == "unknown_recipient":
                assert failure["expected"] == {"catalogue": "account"}
            elif declared[0] == "multiple":
                assert failure["expected"] == {"maxItems": 1}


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
    assert court.read.recent(officials, [person.id], [date])[1][person.id] == [report["text"]]
    assert court.read.recent("audit", [person.id], [date])[1][person.id] == [f"{date['month']}月：{report['text']}"]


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
    player.night(decree("毕自严核饷。", ["毕自严"]), decree("毕自严清查库银。", ["毕自严"]),
                 facts=[fact("affair", "辽东军务", create=True, theater="辽东", status="在办")])
    assert player.press()["failure"] is None
    assert observed["事务"] == observed["夜旨"] == 2


@pytest.mark.parametrize("game_db", ["opening_desk"], indirect=True)
def test_rumour_receives_only_public_closing_decrees(player, steps, audit):
    seen = []
    steps["rumour"] = replaying(lambda m: seen.append(request(m)) or "户部正忙着办饷。")
    steps["deliberation"] = replaying([REJECTED])
    player.answer()
    rulings = [e["data"]["text"] for e in audit(player.save)["entities"] if e["kind"] == "decree"]
    assert rulings
    player.night(decree("着户部拨发边饷。"), decree("暗查侵饷。", handler="李若琏"))
    player.settle()
    assert player.press()["failure"] is None
    assert seen[0]["context"]["fiscal_pressure"]["army_arrears"]
    assert sorted(seen[0]["context"]["recent_decrees"]) == sorted(rulings)
