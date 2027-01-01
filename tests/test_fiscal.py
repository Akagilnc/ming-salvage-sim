"""Fiscal settlement and transfers through the court and decree entry points."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from ming.middle.calendar import next_month
from ming.middle.court import Court
from ming.middle.fiscal import levers
from ming.middle.outcome import figures
from ming.middle.view import Officials
from ming.month_steps.agenda import world_front
from ming.month_steps.bench import Bench
from ming.web import create_app
from tests.desk_models import decree, ordered, submit, works
from tests.recorded import ENGINEERING, REPAIRS, CENTRAL_PAY, GRANTS, OPENING_INCOME, INNER_INCOME, OPENING_NET, OPENING_TAXES, RECORDED, REPLAY_INNER_TREASURY, REPLAY_TREASURY, GUOKU_ORDER, ARMY_PAY
from tests.test_court import fact, reopening, replaying
from tests.test_desk import player

__all__ = ["player"]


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
    available = min(5.88, 5.0563 * .55 + net)
    assert figures(grant.kind, "陕西", grant.detail)["received"] == pytest.approx(net)
    assert grant.detail["net"] == pytest.approx(net)
    assert grant.detail["jingyun_loss"] == pytest.approx(4 * .06)
    assert grant.detail["embezzlement_loss"] == pytest.approx(4 * .94 - net)
    assert pay.detail["account"] == "陕西"
    assert pay.detail["limit_reason"] == ("balance" if override else None)
    assert army.data["month_paid"]["amount"] == pytest.approx(available)
    assert army.data["living"]["军饷"] == pytest.approx({
        "当前": available, "最低": 2.52, "期望": 5.88, "低于期望": int(bool(override)), "低于最低": 0, "零收": 0,
    })
    assert army.data["arrears"] == pytest.approx(25 + 5.88 - available)
    assert stores == pytest.approx({"陕西": 0, "南直隶 / 南京": (35.9535 - 14.7235) * .82 - 3.45 - 4})


@pytest.mark.parametrize(("change", "assessed", "gross"), [
    ({}, 35.9535, 14.7235),
    ({"remittance_retention": .5}, 35.9535, 14.7235 / 2),
    ({"hidden_land": 1400}, 35.9535 + 400 * (30 + 5.9535) / 7938, 14.7235 + 400 * 14.7235 / 7938),
    ({"opening_hidden_land": 580, "hidden_land": 580}, 35.9535, 14.7235),
    ({"opening_hidden_land": 580, "hidden_land": 480}, 35.9535 + 100 * (30 + 5.9535) / 7938, 14.7235 + 100 * 14.7235 / 7938),
    ({"fiscal_surcharge": 3}, 38.9535, 17.7235),
])
def test_nanjing_remittance_and_provincial_store(game_db, change, assessed, gross):
    pool = gross * .82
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
    assert region.data["fiscal"]["settle"]["st"]["省库库银"] == pytest.approx(retention.detail["retained"] - 3.45 - 4)


@pytest.mark.parametrize("registered", [980, 0])
def test_cleared_land_uses_opening_provincial_rate(game_db, registered):
    with closing(Court(game_db)) as court:
        for name in ("南直隶 / 南京", "四川"):
            change = {"opening_hidden_land": 100, "hidden_land": 0}
            if name == "南直隶 / 南京":
                change["opening_registered_land"] = registered
                change["registered_land"] = registered + 100
            court.record(("region", name), [("changed", {})], change)
        court.settle_accounts(court.read.calendar())
        receipts = {f.detail["source"]: f.detail for f in court.read.facts(
            "audit", kind="monthly_income", detail={"category": "起运"})}
    for name, rate, base, quota, collected in [
        ("南直隶 / 南京", (30 + 5.9535) / 980 if registered else 0, 35.9535, 14.7235, .82),
        ("四川", (2.2652 + 1.01120754225) / 1348.276723, 3.27640754225, 1.85390754225, .62),
    ]:
        assert receipts[name]["collected"] == pytest.approx((base + 100 * rate) * collected)
        gross = quota * (1 + 100 * rate / base)
        assert receipts[name]["gross"] == pytest.approx(gross)
        assert receipts[name]["pool"] == pytest.approx(gross * collected)


def test_salary_arrears_drop_after_partial_and_full_repayment(game_db):
    with closing(Court(game_db)) as court:
        court.record(("fiscal", "官俸_base"), [("changed", {})], {"payment_policy": {"defer": 1}})
        calendar = court.read.calendar()
        court.settle(calendar, next_month(calendar.data))
        calendar = court.read.calendar()
        for taels, remaining in ((20000, 4), (40000, 0)):
            payment = fact("account", "国库", "补发官俸", taels=-taels)
            payment["changes"][0].update(purpose="补欠", counterpart={"entity_type": "fiscal", "entity": "官俸_base"})
            bench = Bench(court, "world", calendar.id, world_front(calendar))
            row = {"id": str(calendar.id), "declaration": {"facts": [payment]}}
            assert bench.propose(bench.pending[calendar.id], [row])["recorded"]
            for identity in ("audit", "open"):
                summary = court.read.arrears_summary(calendar.data, identity)
                if remaining:
                    assert summary["official_salary_arrears"] == {"total_wan": remaining, "months": 1}
                else:
                    assert "official_salary_arrears" not in summary


def test_last_month_payments_include_fully_paid_rows_and_prior_payments(game_db):
    with closing(Court(game_db)) as court:
        court.record(("fiscal", "官俸_base"), [("changed", {})], {"payment_policy": {"defer": .2}})
        calendar = court.read.calendar()
        date = next_month(calendar.data)
        court.settle(calendar, date)
        for identity in ("audit", "open"):
            summary = court.read.arrears_summary(date, identity)
            assert summary["unpaid_last_month_wan"]["官俸_base"] == 1.2
            assert summary["last_month_payments_wan"]["官俸_base"] == {
                "due_wan": 6, "paid_wan": 4.8, "unpaid_wan": 1.2,
            }
        court.record(("account", "国库"), [("monthly_payment", {
            "date": calendar.data, "category": "官俸_base", "due": 4, "prior_paid": 1, "paid": 3, "unpaid": 0,
        })])
        for identity in ("audit", "open"):
            assert court.read.arrears_summary(date, identity)["last_month_payments_wan"]["官俸_base"] == {
                "due_wan": 10, "paid_wan": 8.8, "unpaid_wan": 1.2,
            }


def test_last_month_payments_count_net_army_pay_with_prior_payment(game_db):
    with closing(Court(game_db)) as court:
        date = court.read.calendar().data
        court.record(("account", "国库"), [("monthly_payment", {
            "date": date, "category": "军饷", "due": 10, "prior_paid": 2, "paid": 6, "loss": 1, "unpaid": 3,
        })])
        for identity in ("audit", "open"):
            summary = court.read.arrears_summary(next_month(date), identity)
            assert summary["last_month_payments_wan"]["军饷"] == {
                "due_wan": 10, "paid_wan": 7, "unpaid_wan": 3,
            }

        date = next_month(date)
        court.record(("account", "国库"), [
            ("monthly_payment", {"date": date, "category": "军饷", "due": 10, "paid": 10, "loss": 1, "unpaid": 1}),
            ("monthly_payment", {"date": date, "category": "军饷", "due": 10, "paid": 5, "loss": 0, "unpaid": 5}),
        ])
        for identity, paid, unpaid in (("audit", 14, 6), ("open", 15, 5)):
            summary = court.read.arrears_summary(next_month(date), identity)
            assert summary["last_month_payments_wan"]["军饷"] == {
                "due_wan": 20, "paid_wan": paid, "unpaid_wan": unpaid,
            }


def test_salary_arrears_accumulate_across_months(game_db):
    with closing(Court(game_db)) as court:
        date = court.read.calendar().data
        assert "official_salary_arrears" not in court.read.arrears_summary(date)
        for defer in (.5, 1):
            court.record(("fiscal", "官俸_base"), [("changed", {})], {"payment_policy": {"defer": defer}})
            calendar = court.read.calendar()
            court.settle(calendar, next_month(calendar.data))
        date = court.read.calendar().data
        for identity in ("audit", "open"):
            pressure = court.read.arrears_summary(date, identity)
            assert pressure["unpaid_last_month_wan"]["官俸_base"] == 6
            assert pressure["official_salary_arrears"] == {"total_wan": 9, "months": 2}
        court.record(("account", "国库"), [("monthly_payment", {
            "date": date, "category": "官俸", "unpaid": amount,
        }) for amount in (0, 1e-6, 1.25)])
        court.record(("account", "国库"), [("monthly_payment", {
            "date": next_month(date), "category": "官俸", "unpaid": 2, "audience": "personal",
        })])
        following = next_month(next_month(date))
        assert court.read.arrears_summary(following)["official_salary_arrears"] == {
            "total_wan": 12.25, "months": 4,
        }
        assert court.read.arrears_summary(following, "open")["official_salary_arrears"] == {
            "total_wan": 10.25, "months": 3,
        }


@pytest.mark.parametrize(("prior", "new"), [(0, .5), (.2, .6)])
def test_nanjing_retention_starts_in_the_month_works_records_it(player, steps, prior, new):
    key = "南直隶 / 南京"
    initial = [fact("region", key, remittance_retention=prior)] if prior else []
    if initial:
        player.submit_facts(initial)
    player.night(decree("准南京奏留起运银。"))
    work = ordered({"facts": [
        fact("region", key, "奉禁减耗，奏留起运", remittance_retention=new, meltage_rate=.1),
        fact("account", "内库", "犒赏蓟镇兵") | {"changes": [{"field": "taels", "value": -20000, "purpose": "犒赏", "counterpart": {
            "entity_type": "army", "entity": "蓟镇兵"}}]},
    ]})
    steps["work"] = work.model()
    read = player.client.app.state.web.game.court.read
    balance = 0
    for month, rate in [(10, prior), (11, new)]:
        assert player.press()["failure"] is None
        date = {"year": 1627, "month": month}
        region, = read.entities("audit", kind="region", key=key)
        assert region.data["remittance_retention"] == new
        receipt, = read.facts("audit", kind="monthly_income", date=date, detail={"category": "起运", "source": key})
        retention, = read.facts("audit", kind="monthly_retention", date=date, entity_id=region.id)
        pool = 14.7235 * .82 * (1 - rate)
        retained = 35.9535 * .82 - pool
        balance += retained - 3.45 - 4
        assert receipt.detail["pool"] == pytest.approx(pool)
        assert receipt.detail["amount"] == pytest.approx(pool * .95 * .95)
        assert retention.detail["meltage"] == pytest.approx(35.9535 * .82 * (.14 if month == 10 else .1))
        block = work.inputs[-1]["fiscal_pressure"]["living"]
        south = next(line for line in block if line.startswith(key))
        assert ("官 81275 40000 81275 0 0 0 0" if month == 10 else "官 69482 40000 81275 0 1 0 0") in south
        north = next(line for line in block if line.startswith("北直隶"))
        if month == 10:
            assert "官 8618 20000 28618 20000 1 1 0" in north
            assert "蓟镇兵 70232 36000 80600 170368 1 0 0" in north
            assert any("宗 18828 109900 91072 1 0" in line for line in block)
        else:
            assert "蓟镇兵 20000 36000 80600 250968 2 1 0" in north
        visible, = read.entities("open", kind="region", key=key)
        assert "living" not in visible.data and "meltage_rate" not in visible.data
        assert "火耗率" not in visible.data["fiscal"]["settle"]["p"]
        assert "meltage_rate" not in str(read.query("open", "region", key))
        assert "C_地方截留" not in region.data["fiscal"]["settle"]["st"]
        assert retention.detail["retained"] == pytest.approx(retained)
        assert region.data["fiscal"]["settle"]["st"]["省库库银"] == pytest.approx(balance)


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
        court.record(("fiscal", "赈灾_base"), [("changed", {})], {"value": 30})
        court.record(("account", "国库"), [("changed", {})],
                     {"taels": 0, "payment_order": [*GUOKU_ORDER[1:3], "军饷", *GUOKU_ORDER[3:]]})
        court.settle_accounts(court.read.calendar())
        payments = court.read.facts("audit", kind="monthly_payment", entity_id=list(court.read.named_entities([("account", "国库")])))
        grants = [f.detail for f in payments if f.detail["category"] == "京运补"]
        regions = [r.id for r in court.read.entities("audit", kind="region")]
        pay = court.read.facts("audit", kind="monthly_payment", entity_id=regions, detail={"category": "军饷"})
        assert court.read.treasury(live=True)["国库"] == 0
        assert {f.detail["category"]: (f.detail["paid"], f.detail["limit_reason"])
                for f in payments if f.detail["category"] in GUOKU_ORDER[3:]} == {
            key: (0, "balance") for key in GUOKU_ORDER[3:]
        }
        unpaid = court.read.arrears_summary(next_month(court.read.calendar().data))["unpaid_last_month_wan"]
    k = (OPENING_INCOME - 6 - 30 - CENTRAL_PAY) / sum(GRANTS.values())
    assert 0 < k < 1
    assert "京运补" not in unpaid
    assert (provincial := sum(f.detail["unpaid"] for f in pay)) > 0
    assert unpaid["军饷"] == round(CENTRAL_PAY * .06 + provincial, 2)
    assert {g["recipient"]: g["paid"] for g in grants} == pytest.approx({r: due * k for r, due in GRANTS.items()})
    assert all(g["limit_reason"] == "balance" and g["unpaid"] == pytest.approx(g["due"] * (1 - k)) for g in grants)


@pytest.mark.parametrize("game_db", ["opening_desk"], indirect=True)
def test_opening_treasury_receives_net_remittances_and_controlled_tax_shares(game_db):
    with closing(Court(game_db)) as court:
        keys = "崇文门钞关 南京户部库 长芦盐仓 杭州北新关 汉口码头 自流井盐场 月港市舶税口 广州市舶提举司 东川铜矿厂".split()
        sources = court.read.entities("audit", kind="building", key=keys)
        assert len(sources) == len(keys)
        assert all((b.data["output_metric"], b.data["output_amount"]) == ("", 0) for b in sources)
        before = court.read.treasury(live=True)
        court.settle_accounts(court.read.calendar())
        after = court.read.treasury(live=True)
        income = [f.detail for f in court.read.facts("audit", kind="monthly_income") if f.detail["account"] == "国库"]
    inner_net = (after["内库"] - before["内库"]) / 10_000
    assert 0 <= inner_net <= 2.5 and inner_net == pytest.approx(INNER_INCOME - 15)
    assert abs((after["国库"] - before["国库"]) / 10_000 - OPENING_NET) < 1e-10
    for category, total in OPENING_TAXES.items():
        assert sum(d["amount"] for d in income if d["category"] == category) == pytest.approx(total)
    shaanxi = next(d for d in income if d["category"] == "起运" and d["source"] == "陕西")
    assert shaanxi["unit"] == "万两"
    gross = 2.1969011325
    assert {k: shaanxi[k] for k in ("gross", "collected", "pool", "transit_loss", "central_loss", "amount")} == pytest.approx({
        "gross": gross, "collected": (5.0563 + gross) * .55, "pool": gross * .55, "transit_loss": gross * .55 * .07,
        "central_loss": gross * .55 * .93 * .05, "amount": gross * .55 * .93 * .95,
    })


def test_raising_tax_bases_increases_monthly_treasury_income(player):
    player.submit_facts([fact("fiscal", "盐税_base", value=30), fact("fiscal", "商税_base", value=10)])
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
    shipped = 2.1969011325 * .1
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
    for key, quota, transit, building in (
        (capital, 4 + 3.694275, .02, "崇文门钞关"),
        (nanjing, 8.77 + 5.9535, .05, "南京户部库"),
    ):
        assert amounts.get(("起运", key), 0) == pytest.approx(quota * health * (1 - transit) * .95)
        assert ("建筑产出", building) not in amounts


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
    assert income["amount"] == pytest.approx(max(0, 2.1969011325 + surcharge) * .1 * .93 * .95)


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
    with TestClient(create_app(game_db.parent)) as client:
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        assert not submit(client, json.loads((RECORDED / "month_money_once_5000000.json").read_text())["reply"])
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



@pytest.mark.parametrize("game_db", ["opening_desk"], indirect=True)
@pytest.mark.parametrize(("factor", "defer"), [(1, 0), (.5, 0), (1, .5), (1, 1)])
def test_routine_items_share_cash_after_policy_and_prior_payment(game_db, factor, defer):
    with closing(Court(game_db)) as court:
        date = court.read.calendar().data
        court.record(("account", "国库"), [("changed", {})], {"taels": 0})
        court.record(("fiscal", "工程_base"), [("changed", {})],
                     {"value": 45, "payment_policy": {"factor": factor, "defer": defer}})
        court.record(("fiscal", "官俸_base"), [("changed", {})], {"month_paid": {"date": date, "amount": 3}})
        court.settle_accounts(court.read.calendar())
        balance = court.read.treasury(live=True)["国库"]
        items = court.read.entities("audit", kind="fiscal", key=GUOKU_ORDER[1:])
        flows = court.read.facts("audit", kind="monthly_payment", entity_id=[item.id for item in items])
    available = OPENING_INCOME - ARMY_PAY
    dues = dict(zip(GUOKU_ORDER[1:], [6, 0, 45 * factor, REPAIRS], strict=True))
    payable = {**dues, "官俸_base": 3, "工程_base": 45 * factor * (1 - defer)}
    ratio = min(1, available / sum(payable.values()))
    assert balance == pytest.approx(max(0, available - sum(payable.values())) * 10000)
    assert len(flows) == 4
    assert sum(f.detail["paid"] for f in flows) == pytest.approx(min(available, sum(payable.values())))
    for item in items:
        detail, = [f.detail for f in flows if f.entity_id == item.id]
        paid = payable[item.key] * ratio
        credited = paid + (3 if item.key == "官俸_base" else 0)
        assert detail["paid"] == pytest.approx(paid)
        reason = "balance" if ratio < 1 and payable[item.key] else "policy" if item.key == "工程_base" and defer else None
        assert detail["limit_reason"] == reason
        assert item.data["month_paid"] == {"date": date, "amount": pytest.approx(credited)}
        assert detail["unpaid"] == item.data["arrears"] == pytest.approx(dues[item.key] - credited)


@pytest.mark.parametrize("game_db", ["opening_desk"], indirect=True)
def test_affair_splits_routine_groups_and_exhausts_cash_before_the_second(game_db):
    grant = {"entity_type": "affair", "entity": "陕西专款"}
    with closing(Court(game_db)) as court:
        court.record(("affair", "陕西专款"), [("changed", {})],
                     {"monthly_funding": {"amount": 900000, "account": "国库"}})
        court.record(("fiscal", "建筑维护_base"), [("changed", {})], {"payment_policy": {"defer": 1}})
        account = court.record(("account", "国库"), [("changed", {})],
                               {"taels": 0, "payment_order": [*GUOKU_ORDER[:2], grant, *GUOKU_ORDER[2:]]})
        court.settle_accounts(court.read.calendar())
        payments = {f.detail["category"]: f.detail for f in court.read.facts(
            "audit", kind="monthly_payment", entity_id=account.id
        )}
        assert court.read.treasury(live=True)["国库"] == 0
    assert payments["官俸_base"]["paid"] == 6
    assert payments["陕西专款"]["paid"] == pytest.approx(OPENING_INCOME - ARMY_PAY - 6)
    assert payments["陕西专款"]["limit_reason"] == "balance"
    for key, reason in zip(GUOKU_ORDER[2:], (None, "balance", "policy"), strict=True):
        assert payments[key]["paid"] == 0
        assert payments[key]["limit_reason"] == reason


def test_provincial_army_shortfall_is_debt_only(game_db):
    with closing(Court(game_db)) as court:
        calendar = court.read.calendar()
        before = court.read.treasury(live=True)["国库"]
        court.settle_accounts(calendar)
        statement = court.read.treasury_breakdown()["国库"]
        pressure = court.read.arrears_summary(next_month(calendar.data), "open")
        assert statement["unpaid"]["各省军饷"] == pressure["unpaid_last_month_wan"]["军饷"] > 0
        assert statement["expense"]["军饷"] == CENTRAL_PAY
        assert statement["net"] == round((court.read.treasury(live=True)["国库"] - before) / 10000, 2)


@pytest.mark.parametrize("defer,paid", [(0, REPAIRS), (0.5, REPAIRS / 2), (1, 0)])
def test_defer_office_repairs_only(game_db, defer, paid):
    with closing(Court(game_db)) as court:
        calendar = court.read.calendar()
        bench = Bench(court, "world", calendar.id, world_front(calendar))
        task = bench.pending[calendar.id]
        config = [{"key": e.key, **e.data} for e in court.read.entities("audit", kind="fiscal")]
        assert "建筑维护_base" in levers(config)
        row = {"id": str(calendar.id), "declaration": {"facts": [fact("fiscal", "建筑维护_base", value=0)]}}
        assert bench.propose(task, [row])["refused"]["field"] == "fiscal.value"
        row["declaration"]["facts"] = [fact("fiscal", "建筑维护_base", payment_policy={"defer": defer})]
        assert bench.propose(task, [row])["recorded"]
        court.settle_accounts(calendar)
        statement = court.read.treasury_breakdown()["国库"]
        assert statement["expense"].get("建筑维护_base", 0) == paid
        assert statement["unpaid"].get("建筑维护_base", 0) == REPAIRS - paid
        assert statement["expense"]["工程_base"] == ENGINEERING


def test_decree_loads_maintenance_and_paired_rate_without_explicit_changes(player):
    payment = fact("account", "国库")
    payment["changes"] = [
        {"field": "taels", "value": -1000000, "purpose": "当月饷",
         "counterpart": {"entity_type": "fiscal", "entity": key}}
        for key in ("建筑维护_base", "工程_base")
    ]
    player.submit_facts([payment])
    assert player.settle()["failure"] is None
    read = player.client.app.state.web.game.court.read
    assert {item.key: item.data["month_paid"]["amount"] for item in read.entities(
        "audit", kind="fiscal", key=["建筑维护_base", "工程_base"]
    )} == {"建筑维护_base": REPAIRS, "工程_base": ENGINEERING}


@pytest.mark.parametrize("quota", [0, 8])
def test_decreed_provincial_grant_changes_only_the_named_quota(player, quota):
    player.submit_facts([fact("region", "陕西", jingyun_grant=quota)])
    state = player.press()
    assert state["failure"] is None
    read = player.client.app.state.web.game.court.read
    region, = read.entities("audit", kind="region", key="陕西")
    assert region.data["fiscal"]["settle"]["p"]["拨付gross"] == quota
    assert "火耗率" not in str(read.query("open", "region", "陕西"))
    assert state["treasury_detail"]["国库"]["expense"]["京运补"] == pytest.approx(sum(GRANTS.values()) - GRANTS["陕西"] + quota)


@pytest.mark.parametrize("region,quota", [("陕西", -1), ("朝鲜", 8)])
def test_invalid_grant_returns_for_correction_without_changing_accounts(game_db, region, quota):
    with closing(Court(game_db)) as court:
        calendar = court.read.calendar()
        bench = Bench(court, "world", calendar.id, world_front(calendar))
        row = {"id": str(calendar.id), "declaration": {"facts": [
            fact("region", "陕西", jingyun_grant=6), fact("region", region, jingyun_grant=quota),
        ]}}
        result = bench.propose(bench.pending[calendar.id], [row])
        assert result["refused"]["field"] == "region.jingyun_grant"
        court.settle_accounts(calendar)
        assert court.read.treasury_breakdown()["国库"]["expense"]["京运补"] == pytest.approx(sum(GRANTS.values()))
