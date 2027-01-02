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
from tests.desk_models import decree, ordered, pin, pin_store, submit, works
from tests.recorded import CASH, ENGINEERING, GRANT_ITEMS, GUANNING, RECORDED, REPAIRS, REPLAY_INNER_TREASURY, REPLAY_TREASURY, ROUTINE
from tests.test_court import fact, reopening, replaying
from tests.test_desk import player

__all__ = ["player"]
SHAANXI = [f"{name}年例_base" for name in ("延绥", "宁夏", "甘肃", "固原", "下马关")]


@pytest.mark.parametrize("override", [{}, {"embezzlement_rate": 1}])
def test_provincial_pay_and_store_survive_reopening(game_db, override):
    with closing(Court(game_db)) as court:
        pin(court, "region", 陕西=override)
        pin(court, "fiscal", **{key: {"value": quota} for key, quota in zip(SHAANXI, (2.5, .5, 1, .75, .25), strict=True)})
        court.settle_accounts(court.read.calendar())
    with closing(Court(game_db)) as court:
        regions = {r.key: r for r in court.read.entities("audit", kind="region", key=["陕西", "南直隶 / 南京"])}
        stores = {key: r.data["fiscal"]["settle"]["st"]["省库库银"] for key, r in regions.items()}
        army, = court.read.entities("audit", kind="army", key="陕西边军")
        pay, = court.read.facts("audit", kind="monthly_payment", entity_id=army.id)
        grants = court.read.entities("audit", kind="fiscal", key=SHAANXI)
        sent = [f.detail for f in court.read.facts(
            "audit", kind="monthly_payment", entity_id=regions["陕西"].id, detail={"category": "京运补"})]
    net = 5 * .94 * (0 if override else .9)
    available = min(5.88, (5.0563 + 2.1969011325) * .55 - 2.1969011325 + net)
    assert {g.key: g.data["arrears"] for g in grants} == dict.fromkeys(SHAANXI, 0)
    assert [d["recipient"] for d in sent] == SHAANXI
    assert sum(d["paid"] for d in sent) == 5
    assert sum(d["jingyun_loss"] for d in sent) == pytest.approx(5 * .06)
    assert sum(d["embezzlement_loss"] for d in sent) == pytest.approx(5 * .94 - net)
    assert pay.detail["account"] == "陕西"
    assert pay.detail["limit_reason"] == ("balance" if override else None)
    assert army.data["month_paid"]["amount"] == pytest.approx(available)
    assert army.data["arrears"] == pytest.approx(25 + 5.88 - available)
    assert stores == pytest.approx({"陕西": 0, "南直隶 / 南京": (35.9535 - 8.77) * .82 - 5.9535 - 3 - 4})


def remitted(court, source):
    """What of a province's remittance reached its accounts, each surtax apart from the rest."""
    received = court.read.facts("audit", kind="monthly_income", detail={"source": source})
    return {f.detail["category"]: f.detail["amount"] for f in received if f.detail["category"] in ("辽饷", "剿饷", "练饷", "起运")}


@pytest.mark.parametrize(("change", "assessed", "land"), [
    ({}, 35.9535, 8.77),
    ({"remittance_retention": .5}, 35.9535, 8.77),
    ({"fiscal_surcharge": -3}, 32.9535, 5.77),  # A remission comes off the land tax, not the surtax.
    ({"hidden_land": 1400}, 35.9535 + 400 * (30 + 5.9535) / 5000, 8.77 + 400 * 14.7235 / 5000),
    ({"opening_hidden_land": 580, "hidden_land": 580}, 35.9535, 8.77),
    ({"opening_hidden_land": 580, "hidden_land": 480}, 35.9535 + 100 * (30 + 5.9535) / 5000, 8.77 + 100 * 14.7235 / 5000),
    ({"fiscal_surcharge": 3}, 38.9535, 11.77),
    ({"辽饷九厘基线": 2}, 32, 8.77),
])
def test_nanjing_remittance_and_provincial_store(game_db, change, assessed, land):
    key = "南直隶 / 南京"
    with closing(Court(game_db)) as court:
        if change:
            court.record(("region", key), [("changed", {})], change)
        court.settle_accounts(court.read.calendar())
        region, = court.read.entities("audit", kind="region", key=key)
        sent = remitted(court, key)
        retention, = court.read.facts("audit", kind="monthly_retention", entity_id=region.id)
    # The surtax is filled in whole; only the land tax bears the arrears. The province keeps back a share of both.
    levy, land = (quota * (1 - change.get("remittance_retention", 0)) for quota in (change.get("辽饷九厘基线", 5.9535), land * .82))
    assert sent == pytest.approx({"辽饷": levy * .95 * .95, "起运": land * .95 * .95})
    assert retention.detail["retained"] == pytest.approx(assessed * .82 - levy - land)
    assert region.data["fiscal"]["settle"]["st"]["省库库银"] == pytest.approx(retention.detail["retained"] - 3 - 4)


def test_one_province_is_spared_one_surtax_until_a_later_decree_restores_it(player):
    court, spared, other = player.client.app.state.web.game.court, "南直隶 / 南京", "浙江"

    def month(*decrees):
        if decrees:
            player.submit_facts(decrees)
        now = court.read.calendar().data["month"]
        assert player.press()["failure"] is None
        return {key: {f.detail["category"]: f.detail["amount"] for f in court.read.facts("audit", kind="monthly_income", detail={"source": key})
                      if f.detail["date"]["month"] == now} for key in (spared, other)}

    levied = month(fact("fiscal", "剿饷_rate", value=50))
    # Each surtax comes to its own account whole but for the road: the province's quota of the two is 5.9535 and, at half rate, a quarter.
    assert {k: levied[spared][k] for k in ("辽饷", "剿饷")} == pytest.approx({"辽饷": 5.9535 * .95 * .95, "剿饷": 5.9535 / 4 * .95 * .95})
    exempt = {spared: {k: v for k, v in levied[spared].items() if k != "辽饷"}, other: levied[other]}
    for decrees in ([fact("region", spared, 辽饷九厘基线=0)], []):  # The month of the decree, then one with no word of it.
        assert month(*decrees) == {key: pytest.approx(income) for key, income in exempt.items()}
    # A remission besides comes off its land tax alone.
    exempt[spared]["起运"] = (8.77 - 3) * .82 * .95 * .95
    assert month(fact("region", spared, fiscal_surcharge=-3)) == {key: pytest.approx(income) for key, income in exempt.items()}
    assert month(fact("region", spared, 辽饷九厘基线=5.9535, 剿饷基线=5.9535 / 2, fiscal_surcharge=0)) == {key: pytest.approx(income) for key, income in levied.items()}


@pytest.mark.parametrize(("bad", "field"), [
    (fact("region", "浙江", 辽饷九厘基线=-1), "region.辽饷九厘基线"), (fact("region", "朝鲜", 剿饷基线=1), "facts[0].entity")])
def test_a_surtax_is_not_set_below_nothing_or_where_none_is_settled(player, bad, field):
    with pytest.raises(AssertionError) as refused:
        player.submit_facts([bad])
    assert refused.value.args[0][0]["field"] == field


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
        receipts = {r.key: court.read.facts("audit", kind="monthly_retention", entity_id=r.id)[0].detail
                    for r in court.read.entities("audit", kind="region", key=["南直隶 / 南京", "四川"])}
    for name, rate, base, quota, levy, collected in [
        ("南直隶 / 南京", (30 + 5.9535) / 980 if registered else 0, 35.9535, 14.7235, 5.9535, .82),
        ("四川", (2.2652 + 1.01120754225) / 5000, 3.27640754225, 1.85390754225, 1.01120754225, .62),
    ]:
        assert receipts[name]["collected"] == pytest.approx((base + 100 * rate) * collected)
        gross = quota * (1 + 100 * rate / base)
        assert receipts[name]["gross"] == pytest.approx(gross)
        assert receipts[name]["remittance_pool"] == pytest.approx(levy + (gross - levy) * collected)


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
    steps["work"] = ordered({"facts": [fact("region", key, remittance_retention=new)]}).model()
    read = player.client.app.state.web.game.court.read
    balance = 0
    for month, rate in [(10, prior), (11, new)]:
        assert player.press()["failure"] is None
        date = {"year": 1627, "month": month}
        region, = read.entities("audit", kind="region", key=key)
        assert region.data["remittance_retention"] == new
        retention, = read.facts("audit", kind="monthly_retention", date=date, entity_id=region.id)
        pool = (5.9535 + 8.77 * .82) * (1 - rate)
        retained = 35.9535 * .82 - pool
        balance += retained - 3 - 4
        assert retention.detail["remittance_pool"] == pytest.approx(pool)
        assert retention.detail["meltage"] == pytest.approx(35.9535 * .82 * .14)
        assert "C_地方截留" not in region.data["fiscal"]["settle"]["st"]
        assert retention.detail["retained"] == pytest.approx(retained)
        assert region.data["fiscal"]["settle"]["st"]["省库库银"] == pytest.approx(balance)


def test_what_falls_to_the_enemy_loses_its_store_and_its_pay(game_db):
    with closing(Court(game_db)) as court:
        pin_store(court, "南直隶 / 南京", 省库库银=5.0)
        pin(court, "army", 东江镇={"owner_power": "后金"})
        region = court.record(("region", "南直隶 / 南京"), [("changed", {})], {"controlled_by": "后金"})
        court.settle_accounts(calendar := court.read.calendar())
        region, = court.read.entities("audit", kind="region", key=region.key)
        assert region.data["fiscal"]["settle"]["st"]["省库库银"] == 0.0
        loss, = court.read.facts("audit", kind="province_lost", entity_id=region.id)
        assert loss.detail == {"date": calendar.data, "lost": 5.0, "unit": "万两"}
        army, = court.read.entities("audit", kind="army", key="东江镇")
        assert not court.read.facts("audit", kind="monthly_payment", entity_id=army.id)


@pytest.mark.parametrize("game_db", ["opening_still"], indirect=True)
def test_grants_are_paid_in_listed_order_and_only_paid_silver_reaches_the_province(game_db):
    listed = list(dict.fromkeys(["延绥年例_base", "大同年例_base", *GRANT_ITEMS]))
    with closing(Court(game_db)) as court:
        pin(court, "fiscal", **dict.fromkeys(GRANT_ITEMS, {"value": 1}) | {
            "延绥年例_base": {"value": 2}, "大同年例_base": {"value": 5}, "蓟州年例_base": {"value": 4, "payment_policy": {"defer": .3}},
            "官俸_base": {"value": 6}, "赈灾_base": {"value": 30}, "工程_base": {"value": 5}})
        pin(court, "army", 宣大边军={"manpower": 300_000, "salary_rate": 1.5})
        # 官俸 6, 赈灾 30, 关宁 14.4, then 13.8 of grants in full or at their share, and 0.5 more.
        court.record(("account", "国库"), [("changed", {})],
                     {"taels": 647_000, "payment_order": [*ROUTINE[:2], "军饷", *listed, *ROUTINE[2:]]})
        court.settle_accounts(court.read.calendar())
        payments = [f.detail for f in court.read.facts("audit", kind="monthly_payment", entity_id=list(court.read.named_entities([("account", "国库")])))]
        grants = {d["recipient"]: d for d in payments if d["category"] == "京运补"}
        items = {e.key: e.data for e in court.read.entities("audit", kind="fiscal", key=GRANT_ITEMS)}
        regions = {r.id: r for r in court.read.entities("audit", kind="region")}
        shanxi = next(r for r in regions.values() if r.key == "山西")
        spent = sum(f.detail["paid"] for f in court.read.facts("audit", kind="monthly_payment", entity_id=shanxi.id, detail={"account": "山西"}))
        assert court.read.treasury(live=True)["国库"] == 0
        assert {d["category"]: (d["paid"], d["limit_reason"]) for d in payments if d["category"] in ROUTINE[2:]} == {
            key: (0, "balance") for key in ROUTINE[2:]
        }
        unpaid = court.read.arrears_summary(next_month(court.read.calendar().data))["unpaid_last_month_wan"]
    # 延绥, 大同, 蓟州 at seven tenths, then 密云, 永平, 昌平, 易州 in full; 宣府 gets what is left.
    expected = {"延绥年例_base": (2, None), "大同年例_base": (5, None), "蓟州年例_base": (2.8, "policy"),
                "密云年例_base": (1, None), "永平年例_base": (1, None), "昌平年例_base": (1, None),
                "易州年例_base": (1, None), "宣府年例_base": (.5, "balance")}
    # Shanxi owes 45 and has the 9.6 it collects, all its own, and what reached it of the 5.5.
    store_in = 12 * .8 + 5.5 * .94 * .92
    assert unpaid["军饷"] == round(14.4 * .06 + 30 * 1.5 - store_in, 2)
    assert list(grants) == listed
    for key, item in items.items():
        paid, reason = expected.get(key, (0, "balance"))
        assert (grants[key]["paid"], grants[key]["limit_reason"]) == (pytest.approx(paid), reason)
        assert item["arrears"] == grants[key]["unpaid"] == pytest.approx(item["value"] - paid)
        assert unpaid.get(key, 0) == round(item["arrears"], 2)
    store = shanxi.data["fiscal"]["settle"]["st"]
    assert store["C_中饱"] == pytest.approx(5.5 * .94 * .08)
    assert store["省库库银"] + spent == pytest.approx(store_in)


def test_raising_tax_bases_increases_monthly_treasury_income(player):
    player.submit_facts([fact("fiscal", "盐税_base", value=30), fact("fiscal", "商税_base", value=10), fact("fiscal", "盐税_rate", value=80)])
    assert player.press()["failure"] is None
    court = player.client.app.state.web.game.court
    income = court.read.facts("audit", kind="monthly_income", detail={"account": "国库"})
    for category, expected in (("盐税", 30 * .8), ("商税", 10 * 75 / 77)):
        assert sum(f.detail["amount"] for f in income if f.detail["category"] == category) == pytest.approx(expected)


def test_transit_loss_applies_after_arrears_before_taicang(game_db):
    with closing(Court(game_db)) as court:
        court.record(("region", "陕西"), [("changed", {})], {"arrears_rate": .9, "transit_loss_rate": .2})
        court.settle_accounts(court.read.calendar())
        receipt, = court.read.facts("audit", kind="monthly_income", detail={"category": "辽饷", "source": "陕西"})
    shipped = (5.0563 + 2.1969011325) * .1  # All the province collects, and short of its surtax.
    assert receipt.detail["pool"] == pytest.approx(shipped)
    assert receipt.detail["transit_loss"] == pytest.approx(shipped * .2)
    assert receipt.detail["central_loss"] == pytest.approx(shipped * .8 * .05)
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
    assert amounts["矿税_base", "矿税_base"] == pytest.approx(2 * (13.49 - .7 - .82 + 2 * health) / 17)
    for key, assessed, transit in ((capital, 7.694275, .02), (nanjing, 35.9535, .05)):  # Neither collects as much as its surtax.
        assert amounts.get(("辽饷", key), 0) == pytest.approx(assessed * health * (1 - transit) * .95)
        assert amounts.get(("起运", key), 0) == pytest.approx(0)


@pytest.mark.parametrize("unrest", [90, 100])
def test_unrest_reduces_granary_support(game_db, unrest):
    with closing(Court(game_db)) as court:
        court.record(("region", "北直隶 / 京师"), [("changed", {})], {"arrears_rate": .5, "unrest": unrest})
        court.settle_accounts(court.read.calendar())
        outputs = court.read.facts("audit", kind="monthly_output", detail={"source": "京师常平仓", "field": "public_support"})
        assert [f.detail["actual"] for f in outputs] == pytest.approx([2 * .48 * .5 * .1] if unrest == 90 else [])


@pytest.mark.parametrize("surcharge", [-8, -5, -3, 0, 3])
def test_a_surcharge_goes_up_with_the_land_tax_and_a_remission_spares_the_surtax(game_db, surcharge):
    with closing(Court(game_db)) as court:
        court.record(("region", "陕西"), [("changed", {})], {"arrears_rate": .1, "fiscal_surcharge": surcharge})
        court.record(("region", "北直隶 / 京师"), [("changed", {})], {"arrears_rate": .9, "fiscal_surcharge": -5, "remittance_retention": .5})
        court.settle_accounts(court.read.calendar())
        region, = court.read.entities("audit", kind="region", key="陕西")
        retention, = court.read.facts("audit", kind="monthly_retention", entity_id=region.id)
        sent, capital = (remitted(court, key) for key in ("陕西", "北直隶 / 京师"))
    # Arrears leave the capital province less than its surtax, which takes all of it whatever is remitted; half is kept back.
    assert capital == pytest.approx({"辽饷": (4 + 3.694275) * .1 * .5 * .98 * .95, "起运": 0})
    # Shaanxi owes the capital its surtax alone, and a remission leaves that whole even past the end of the land tax.
    levy, land = 2.1969011325, max(0, surcharge) * .9
    assessed = levy + max(0, 5.0563 + surcharge)
    collected = max(levy, assessed * .9)
    assert retention.detail["collected"] == pytest.approx(collected)
    assert retention.detail["uncollected"] == pytest.approx(assessed - collected)
    assert retention.detail["remittance_pool"] == pytest.approx(levy + land)
    assert sent == pytest.approx({"起运": land * .93 * .95, "辽饷": levy * .93 * .95})


def test_a_decree_names_the_account_a_levy_fills_and_an_army_or_expense_draws_on(player):
    court = player.client.app.state.web.game.court

    def paid_by(army):
        row, = court.read.entities("audit", kind="army", key=army)
        detail = court.read.facts("audit", kind="monthly_payment", entity_id=row.id)[-1].detail
        return detail["account"], detail["paid"], detail["unpaid"]

    orders = {a.key: a.data["payment_order"] for a in court.read.entities("audit", kind="account")}
    first = ["官俸_base", *orders["内库"]]
    player.submit_facts([
        fact("fiscal", "辽饷_rate", account="太仆寺常盈库"), fact("fiscal", "剿饷_rate", value=100, account="节慎库"), fact("fiscal", "练饷_rate", value=100), fact("fiscal", "官俸_base", account="内承运库"), fact("fiscal", "工程_base", account="节慎库"),
        fact("army", "陕西边军", pay_account="内承运库"), fact("army", GUANNING, pay_account="内库"), fact("account", "内库", payment_order=first)])
    assert player.press()["failure"] is None
    # An expense given no place in its new account's order joins the end of it.
    assert {a.key: a.data["payment_order"] for a in court.read.entities("audit", kind="account")} == orders | {
        "国库": [item for item in orders["国库"] if item not in ("官俸_base", "工程_base")], "内库": first, "节慎库": [*orders["节慎库"], "工程_base"]}
    charged = {(f.detail["category"], f.detail["account"], f.detail["paid"]) for f in court.read.facts("audit", kind="monthly_payment")}
    assert {c for c in charged if c[0] in ("官俸_base", "工程_base")} == {("官俸_base", "内库", 6), ("工程_base", "节慎库", 5)}
    assert {f.detail["account"] for f in court.read.facts("audit", kind="monthly_income", detail={"category": "辽饷"})} == {"常盈库"}
    assert {f.detail["account"] for f in court.read.facts("audit", kind="monthly_income", detail={"category": "剿饷"})} == {"节慎库"}
    # Silver is lost on the road there, and only the ministry's own vault loses any more.
    sent = remitted(court, "南直隶 / 南京")
    assert sent["辽饷"] == pytest.approx(5.9535 * .95)
    assert sent["剿饷"] == pytest.approx(5.9535 / 2 * .95)
    assert sent["练饷"] == pytest.approx(5.9535 / 4 * .95 * .95)
    # The palace treasury hands over the whole month's pay; nothing is lost on a ministry road.
    assert paid_by("陕西边军") == ("内库", pytest.approx(5.88), 0) and paid_by(GUANNING) == ("内库", 14.4, 0)
    # A blank gives each back to whoever paid it before.
    player.submit_facts([fact("army", army, pay_account="") for army in ("陕西边军", GUANNING)])
    assert player.press()["failure"] is None
    store = (5.0563 + 2.1969011325 * 1.75) * .55 - 2.1969011325 * 1.75 + 4 * .94 * .9
    assert paid_by("陕西边军")[:2] == ("陕西", pytest.approx(store)) and paid_by(GUANNING)[:2] == ("国库", 14.4)


@pytest.mark.parametrize("game_db", ["opening_still"], indirect=True)
@pytest.mark.parametrize(("payer", "recipient"), [("国库", "常盈库"), ("常盈库", "节慎库")])  # Either may be the older in the ledger.
def test_what_one_treasury_sends_another_reaches_it_by_the_month_or_by_decree(player, payer, recipient):
    court = player.client.app.state.web.game.court
    pin(court, "fiscal", 工程_base={"value": 5, "to_account": recipient}, 抽分匠班银_base={"value": 0}, 马价银_base={"value": 0})
    player.submit_facts([fact("fiscal", "工程_base", account=payer)])
    pin(court, "account", **{payer: {"taels": 80_000, "payment_order": ["工程_base"]}, recipient: {"taels": 0, "payment_order": ["军饷"]}})
    pin(court, "army", 东江镇={"manpower": 10_000, "salary_rate": 1.2, "pay_account": recipient})

    def books():
        stock = {a.key: a.data["taels"] / 10_000 for a in court.read.entities("audit", kind="account")}
        item, = court.read.entities("audit", kind="fiscal", key="工程_base")
        return stock[payer], stock[recipient], item.data["arrears"]

    def send(sender, taels, purpose):
        payment = fact("account", sender, taels=-taels)
        payment["changes"][0].update(purpose=purpose, counterpart={"entity_type": "fiscal", "entity": "工程_base"})
        player.submit_facts([payment])

    # It arrives in time for the month's own pay, 1.2 to 东江.
    assert player.press()["failure"] is None
    assert books() == pytest.approx((3, 5 - 1.2, 0))
    # A decree sends part of the next month's ahead; the month then sends what there is, and owes the rest.
    send(payer, 10_000, "当月饷")
    assert books() == pytest.approx((2, 4.8, 0))
    assert player.press()["failure"] is None
    assert books() == pytest.approx((0, 4.8 + 2 - 1.2, 2))
    pin(court, "account", 内库={"taels": 20_000})
    send("内库", 20_000, "补欠")
    assert books() == pytest.approx((0, 7.6, 0))


@pytest.mark.parametrize("game_db", ["opening_still"], indirect=True)
def test_what_a_second_empty_treasury_of_the_ministry_owes_is_in_the_arrears_and_its_own_statement(player):
    court = player.client.app.state.web.game.court
    pin(court, "account", 常盈库={"department": "户部"})
    pin(court, "fiscal", 官俸_base={"value": 6}, 大同年例_base={"value": 5}, 宫廷_base={"value": 7}, 商税_base={"value": 3}, 赃罚银_base={"value": 1})
    player.submit_facts([fact("army", GUANNING, pay_account="常盈库"), *(
        fact("fiscal", key, account="常盈库") for key in ("官俸_base", "大同年例_base", "宫廷_base"))])
    state = player.press()
    assert state["treasury"].keys() == {"国库", "内库", "常盈库"}
    assert state["treasury_detail"]["常盈库"] == {
        "income": {}, "expense": {}, "unpaid": {"军饷": 14.4, "官俸_base": 6, "京运补": 5, "宫廷_base": 7}, "net": 0}
    # Customs, less the share of a province that remits nothing, and fines are two incomes of the old account.
    assert state["treasury_detail"]["国库"]["income"] == {"商税": round(3 * 75 / 77, 2), "赃罚银_base": 1}
    summary = court.read.arrears_summary(state["date"], "world")
    assert summary["last_month_payments_wan"]["宫廷_base"] == {"due_wan": 7, "paid_wan": 0, "unpaid_wan": 7}
    assert summary["last_month_payments_wan"]["军饷"] == {"due_wan": 14.4, "paid_wan": 0, "unpaid_wan": 14.4}
    assert summary["last_month_payments_wan"]["大同年例_base"] == {"due_wan": 5, "paid_wan": 0, "unpaid_wan": 5}
    assert summary["official_salary_arrears"] == {"total_wan": 6, "months": 1}


@pytest.mark.parametrize("game_db", ["opening_still"], indirect=True)
@pytest.mark.parametrize(("kind", "key", "change"), [
    ("account", "常盈库", {"taels": 1}), ("fiscal", "马价银_base", {"value": 3}), ("fiscal", "马价银_base", {"arrears": 2}),
    ("army", GUANNING, {"pay_account": "常盈库"}), ("account", "国库", {"debt_taels:常盈库": 5}), ("account", "常盈库", {"debt_taels:国库": 5}),
    ("affair", "蓟镇买马", {"monthly_funding": {"amount": 2, "account": "常盈库"}})])
def test_a_treasury_with_no_silver_levy_or_debt_is_off_the_desk_until_it_has_one(player, kind, key, change):
    court = player.client.app.state.web.game.court
    pin(court, "account", 常盈库={"department": "户部", "taels": 0})
    pin(court, "fiscal", 马价银_base={"value": 0})
    before = player.client.get("/state").json()["game"]["treasury"]
    assert before.keys() == {"国库", "内库"}
    pin(court, kind, **{key: change})
    assert player.client.get("/state").json()["game"]["treasury"].keys() == {"国库", "内库", "常盈库"}


@pytest.mark.parametrize("game_db", ["opening_still"], indirect=True)
def test_an_empty_treasury_owing_an_army_no_one_else_pays_is_on_the_desk(player):
    court = player.client.app.state.web.game.court
    pin(court, "account", 国库={"taels": 0, "payment_order": ["军饷"]})
    pin(court, "fiscal", **{item.key: {"value": 0, "arrears": 0} for item in court.read.entities("audit", kind="fiscal")
                            if item.data.get("account") == "国库"})
    pin(court, "army", **{army.key: {"pay_account": ""} for army in court.read.entities("audit", kind="army")})
    pin(court, "army", 西南土司兵={"station_region": ""})
    state = player.press()
    assert state["treasury_detail"]["国库"]["unpaid"]["军饷"] > 0
    assert state["treasury"]["国库"] == 0


@pytest.mark.parametrize(("bad", "field", "current"), [
    (fact("fiscal", "辽饷_rate", account=""), "changes[0].value", ""), (fact("army", "京营", pay_account="无此库"), "changes[0].value", "无此库"),
    (fact("fiscal", "盐税_base", account="内库"), "entity", "盐税_base")])
def test_money_is_not_routed_to_an_unknown_account_or_from_an_item_without_one(player, bad, field, current):
    with pytest.raises(AssertionError) as refused:
        player.submit_facts([bad])
    assert (refused.value.args[0][0]["field"], refused.value.args[0][0]["current"]) == (f"facts[0].{field}", current)


@pytest.mark.parametrize("game_db", ["opening_still"], indirect=True)
@pytest.mark.parametrize("outpost", [
    {"station": "北直隶 / 山海关", "station_region": "北直隶 / 京师"}, {"station": "自京师出镇宁远", "station_region": "辽东 / 宁锦"},
    {"station": "自京师出镇宁远", "station_region": None}])  # A region not recorded is not taken for the capital's.
def test_jingyun_loss_reduces_army_receipt_without_reducing_treasury_spending(game_db, outpost):
    with closing(Court(game_db)) as court:
        pin(court, "fiscal", central_jingyun_human_loss_rate={"value": 8})
        pin(court, "account", 国库={"payment_order": ["军饷"]})
        pin(court, "army", 京营={"manpower": 40_000, "salary_rate": 1, "pay_account": "国库", "station": "京师"},
            **{GUANNING: {"pay_account": "国库", **outpost}})
        court.settle_accounts(court.read.calendar())
        capital, army = (court.read.entities("audit", kind="army", key=key)[0] for key in ("京营", GUANNING))
        payment, = court.read.facts("audit", kind="monthly_payment", entity_id=army.id)
        assert court.read.treasury(live=True)["国库"] == pytest.approx(16_000)
    # The garrison in the capital draws its pay at the vault; one elsewhere in the same region is paid by road.
    assert (capital.data["month_paid"]["amount"], capital.data["arrears"]) == (4, 0)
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
    stock = {e["key"]: e["data"]["taels"] for e in ledger["entities"] if e["kind"] == "account"}
    assert {name: stock[name] for name in CASH} == pytest.approx(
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
    closed = {e["key"]: e["data"]["taels"] for e in ledger["entities"] if e["kind"] == "account"}
    assert closed == dict.fromkeys(closed, 0) | CASH | {"国库": 0, "内库": 7600000}
    assert [(f["detail"]["nominal"], f["detail"]["actual"], f["detail"]["source"])
            for f in ledger["facts"] if f["kind"] == "received"] == [(5000000, 3200000, "国库")]


@pytest.mark.parametrize("game_db", ["opening_still"], indirect=True)
@pytest.mark.parametrize(("factor", "defer", "engineering", "repairs"), [
    # 工程 takes all that 官俸 leaves, or its set share, and 建筑维护 what is left after it.
    (1, 0, (15, "balance"), (0, "balance")),
    (.5, 0, (15, "balance"), (0, "balance")),
    (1, .7, (13.5, "policy"), (1.5, "balance")),
    (1, 1, (0, "policy"), (REPAIRS, None)),
])
def test_routine_items_are_paid_in_listed_order_up_to_their_share(game_db, factor, defer, engineering, repairs):
    with closing(Court(game_db)) as court:
        date = court.read.calendar().data
        pin(court, "account", 国库={"taels": 180_000, "payment_order": ROUTINE})
        pin(court, "fiscal", 工程_base={"value": 45, "payment_policy": {"factor": factor, "defer": defer}},
            官俸_base={"value": 6, "month_paid": {"date": date, "amount": 3}})
        court.settle_accounts(court.read.calendar())
        balance = court.read.treasury(live=True)["国库"]
        items = court.read.entities("audit", kind="fiscal", key=ROUTINE)
        flows = court.read.facts("audit", kind="monthly_payment", entity_id=[item.id for item in items])
    dues = dict(zip(ROUTINE, [6, 0, 45 * factor, REPAIRS], strict=True))
    expected = dict(zip(ROUTINE, [(3, None), (0, None), engineering, repairs], strict=True))
    assert balance == pytest.approx((15 - engineering[0] - repairs[0]) * 10000)
    assert len(flows) == 4
    for item in items:
        detail, = [f.detail for f in flows if f.entity_id == item.id]
        paid, reason = expected[item.key]
        credited = paid + (3 if item.key == "官俸_base" else 0)
        assert detail["paid"] == pytest.approx(paid)
        assert detail["limit_reason"] == reason
        assert item.data["month_paid"] == {"date": date, "amount": pytest.approx(credited)}
        assert detail["unpaid"] == item.data["arrears"] == pytest.approx(dues[item.key] - credited)


@pytest.mark.parametrize("game_db", ["opening_still"], indirect=True)
def test_affair_exhausts_cash_before_the_items_listed_after_it(game_db):
    grant = {"entity_type": "affair", "entity": "陕西专款"}
    with closing(Court(game_db)) as court:
        court.record(("affair", "陕西专款"), [("changed", {})],
                     {"monthly_funding": {"amount": 900000, "account": "国库"}})
        pin(court, "fiscal", 官俸_base={"value": 6}, 工程_base={"value": 5}, 建筑维护_base={"payment_policy": {"defer": 1}})
        account = court.record(("account", "国库"), [("changed", {})],
                               {"taels": 300_000, "payment_order": ["军饷", *GRANT_ITEMS, ROUTINE[0], grant, *ROUTINE[1:]]})
        court.settle_accounts(court.read.calendar())
        payments = {f.detail["category"]: f.detail for f in court.read.facts(
            "audit", kind="monthly_payment", entity_id=account.id
        )}
        assert court.read.treasury(live=True)["国库"] == 0
    assert payments["官俸_base"]["paid"] == 6
    assert payments["陕西专款"]["paid"] == pytest.approx(30 - 14.4 - 6)
    assert payments["陕西专款"]["limit_reason"] == "balance"
    for key, reason in zip(ROUTINE[1:], (None, "balance", "policy"), strict=True):
        assert payments[key]["paid"] == 0
        assert payments[key]["limit_reason"] == reason


@pytest.mark.parametrize("game_db", ["opening_still"], indirect=True)
def test_provincial_army_shortfall_is_debt_only(game_db):
    with closing(Court(game_db)) as court:
        pin(court, "army", 宣大边军={"manpower": 300_000, "salary_rate": 1.5})
        calendar = court.read.calendar()
        before = court.read.treasury(live=True)["国库"]
        court.settle_accounts(calendar)
        statements = court.read.treasury_breakdown()
        statement = statements["国库"]
        pressure = court.read.arrears_summary(next_month(calendar.data), "open")
        # The province owes it. The treasury, which paid all it was asked, does not owe it over again.
        assert statements["provincial_army_unpaid"] == pressure["unpaid_last_month_wan"]["军饷"] > 0
        assert statement["unpaid"].keys() <= set(ROUTINE)
        assert statement["expense"]["军饷"] == 14.4
        assert statement["net"] == round((court.read.treasury(live=True)["国库"] - before) / 10000, 2)


# Repairs follow the buildings; no other item, grants included, takes a negative quota.
@pytest.mark.parametrize("game_db", ["opening_still"], indirect=True)
@pytest.mark.parametrize(("defer", "paid", "item", "quota"), [
    (0, REPAIRS, "建筑维护_base", 0), (0.5, REPAIRS / 2, "工程_base", -1), (1, 0, "大同年例_base", -1)])
def test_defer_office_repairs_only(game_db, defer, paid, item, quota):
    with closing(Court(game_db)) as court:
        pin(court, "account", 国库={"payment_order": ["工程_base", "建筑维护_base"]})
        pin(court, "fiscal", 工程_base={"value": ENGINEERING})
        calendar = court.read.calendar()
        bench = Bench(court, "world", calendar.id, world_front(calendar))
        task = bench.pending[calendar.id]
        config = [{"key": e.key, **e.data} for e in court.read.entities("audit", kind="fiscal")]
        assert "建筑维护_base" in levers(config)
        row = {"id": str(calendar.id), "declaration": {"facts": [fact("fiscal", item, value=quota)]}}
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


@pytest.mark.parametrize("game_db", ["opening_still"], indirect=True)
@pytest.mark.parametrize(("quota", "sent", "payer", "road"), [(0, 0, "国库", .94), (8, 30_000, "国库", .94), (8, 30_000, "内库", 1)])
def test_decreed_grant_changes_and_prepays_only_the_named_garrison(player, quota, sent, payer, road):
    court = player.client.app.state.web.game.court
    pin(court, "account", **{payer: {"taels": 300_000}})
    pin(court, "fiscal", 宣府年例_base={"value": 3})
    payment = fact("account", payer, taels=-sent)
    payment["changes"][0].update(purpose="当月饷", counterpart={"entity_type": "fiscal", "entity": "大同年例_base"})
    player.submit_facts([fact("fiscal", "宣府年例_base", account=payer), fact("fiscal", "大同年例_base", value=quota, account=payer), *([payment] if sent else [])])
    state = player.press()
    assert state["failure"] is None
    read = player.client.app.state.web.game.court.read
    assert state["treasury_detail"][payer]["expense"]["京运补"] == pytest.approx(3 + quota - sent / 10_000)
    region, = read.entities("audit", kind="region", key="山西")
    # The prepaid silver reached the same store, through the same losses, as the rest of the month's grants.
    assert region.data["fiscal"]["settle"]["st"]["C_中饱"] == pytest.approx((3 + quota) * road * .08)


@pytest.mark.parametrize("game_db", ["opening_still"], indirect=True)
def test_grant_arrears_stand_until_a_decree_pays_them(player, steps):
    def read():
        return player.client.app.state.web.game.court.read

    def owed():
        item, = read().entities("audit", kind="fiscal", key="山西三关年例_base")
        return item.data["arrears"]

    pin(player.client.app.state.web.game.court, "account", 国库={"taels": 0})
    pin(player.client.app.state.web.game.court, "fiscal", 山西三关年例_base={"value": 2.125})
    assert player.press()["failure"] is None
    assert owed() == 2.125
    court = player.client.app.state.web.game.court
    court.record(("account", "国库"), [("changed", {})], {"taels": 3000000})
    assert player.press()["failure"] is None
    assert owed() == 2.125  # Silver is back, and no one has ordered the old debt paid.
    payment = fact("account", "国库", taels=-10000)
    payment["changes"][0].update(purpose="补欠", counterpart={"entity_type": "fiscal", "entity": "山西三关年例_base"})
    steps["work"] = ordered({"facts": [payment]}).model()
    player.night(decree("补发山西三关旧欠一万两。"))
    assert player.press()["failure"] is None
    assert owed() == 1.125
    province, = read().entities("audit", kind="region", key="山西")
    arrived, = read().facts("audit", kind="received", entity_id=province.id, detail={"purpose": "补欠"})
    assert arrived.detail["actual"] == pytest.approx(10000 * .94 * .92)


@pytest.mark.parametrize("purpose", ["补欠", "当月饷", "专项"])
def test_no_grant_is_sent_to_a_lost_province(player, purpose):
    court = player.client.app.state.web.game.court
    court.record(("fiscal", "大同年例_base"), [("changed", {})], {"arrears": 10})
    court.record(("region", "山西"), [("changed", {})], {"controlled_by": "后金"})
    before = court.read.treasury(live=True)["国库"]
    payment = fact("account", "国库", taels=-10000)
    payment["changes"][0].update(purpose=purpose, counterpart={"entity_type": "fiscal", "entity": "大同年例_base"})
    with pytest.raises(AssertionError) as refused:
        submit(player.client, {"facts": [payment]})
    assert refused.value.args[0][0]["current"] == "山西"
    item, = court.read.entities("audit", kind="fiscal", key="大同年例_base")
    assert (court.read.treasury(live=True)["国库"], item.data["arrears"]) == (before, 10)
