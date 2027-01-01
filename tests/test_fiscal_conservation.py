"""Opening-input oracles for #2184. Amounts are in 万两 unless explicitly in taels."""

from collections import Counter
from contextlib import closing
from math import ceil

import pytest
from pydantic_ai import ModelRetry

from ming.middle.calendar import next_month
from ming.middle.court import Court
from ming.middle.declaration import Declaration
from tests.test_court import fact
from tests.test_desk import pay, player

__all__ = ["player"]


def land(court, *facts):
    calendar = court.read.calendar()
    work, outcome = court.propose(Declaration.model_validate({"facts": facts}), calendar, calendar.id)
    court.land_item(work, calendar, "world_activity", {})
    return outcome


def data(court, kind):
    return {r.key: r.data for r in court.read.entities("audit", kind=kind)}


def stores(court):
    return {key: r["fiscal"]["settle"]["st"] for key, r in data(court, "region").items()
            if "settle" in r.get("fiscal", {})}


def cash(court):
    transit = sum(t["taels"] for t in data(court, "transfer").values())
    return (court.read.treasury(live=True)["国库"] + transit) / 10000 + sum(
        st[k] for st in stores(court).values() for k in ("省库库银", "C_中饱")
    )


def provincial_oracle(seed, military, losses):
    p, st = seed["p"], seed["st"]
    assessment = p["正赋应征"] + p["三饷应征"]
    receipts = assessment * (1 - p["逋赋率"])
    shipped = min(assessment, p["起运定额"]) * (1 - p["逋赋率"])
    grant = p["拨付gross"] * (1 - losses["jingyun"])
    leak = grant * p["中饱率"]
    available = st["省库库银"] + receipts - shipped + grant - leak
    due = p["Due"]
    after_armies = max(0, available - military)
    after_salary = max(0, after_armies - due["官俸"])
    remaining = max(0, after_salary - due["宗禄"])
    balances = {
        "官俸欠": max(0, st["官俸欠"] - remaining) + max(0, due["官俸"] - after_armies),
        "宗禄欠": max(0, st["宗禄欠"] - max(0, remaining - st["官俸欠"])) + max(0, due["宗禄"] - after_salary),
        "民欠旧赋": st["民欠旧赋"] + assessment * p["逋赋率"],
        "C_中饱": st["C_中饱"] + leak,
        "省库库银": max(0, remaining - st["官俸欠"] - st["宗禄欠"]),
    }
    sunk = shipped * (1 - (1 - p["漂没率"]) * (1 - losses["taicang"])) + p["拨付gross"] - grant
    return balances, receipts - sunk - (available - balances["省库库银"])


def other_income(regions, buildings, config):
    total = 0
    for category, field in (("盐税", "salt_tax"), ("商税", "commerce_tax")):
        weights = {k: r.get("fiscal", {}).get(field, 0) for k, r in regions.items()}
        share = sum(w for k, w in weights.items() if regions[k]["controlled_by"] == "大明") / sum(weights.values())
        total += config[category + "_base"] * config[category + "_rate"] / 100 * share
    for b in buildings:
        if b["output_metric"] == "国库":
            region = regions[b["region_id"]]
            if region["controlled_by"] == "大明":
                total += b["output_amount"] * b["condition"] / 100 * (1 - region["fiscal"]["settle"]["p"]["逋赋率"])
    return total


@pytest.mark.parametrize("game_db", ["opening_desk"], indirect=True)
@pytest.mark.parametrize("arrears", [0, 10])
def test_opening_cash_and_waterfall_by_province(game_db, arrears):
    with closing(Court(game_db)) as court:
        if arrears:
            fiscal = data(court, "region")["浙江"]["fiscal"]
            fiscal["settle"]["st"].update(官俸欠=arrears, 宗禄欠=arrears)
            court.record(("region", "浙江"), [("changed", {})], {"fiscal": fiscal})
        regions = data(court, "region")
        seeds = {k: r["fiscal"]["settle"] for k, r in regions.items()
                 if r.get("fiscal", {}).get("settle", {}).get("p", {}).get("正赋应征", 0) > 0}
        assert len(seeds) == 15
        config = {k: item["value"] for k, item in data(court, "fiscal").items()}
        assert 40.5 <= config["辽饷_base"] <= 43.5
        assert sum(s["p"]["三饷应征"] for s in seeds.values()) == pytest.approx(config["辽饷_base"])
        losses = {route: sum(config[f"central_{route}_{part}_loss_rate"] for part in ("human", "sink")) / 100
                  for route in ("jingyun", "taicang")}
        military = Counter()
        for army in data(court, "army").values():
            if army["owner_power"] == "大明" and "salary_rate" in army:
                military[army["station_region"]] += army["manpower"] * army["salary_rate"] / 10000
        buildings = data(court, "building").values()
        # The opening treasury alone covers all grants and direct obligations, so k = 1.
        central = sum(amount for key, amount in military.items() if key not in seeds)
        central += sum(b.get("maintenance", 0) for b in buildings)
        central += sum(config[k + "_base"] * config[k + "_rate"] / 100 for k in ("官俸", "工程", "赈灾"))
        assert central + sum(s["p"]["拨付gross"] for s in seeds.values()) < court.read.treasury(live=True)["国库"] / 10000
        oracle = {k: provincial_oracle(seed, military[k], losses) for k, seed in seeds.items()}
        delta = other_income(regions, buildings, config) - central + sum(flow for _, flow in oracle.values())
        before = cash(court)
        court.settle_accounts(court.read.calendar())
        actual = stores(court)
        assert abs(cash(court) - before - delta) < 1e-6
        for key, (expected, _) in oracle.items():
            assert {k: actual[key][k] for k in expected} == pytest.approx(expected), key
        assert all(actual[k]["省库库银"] > 0 for k in ("南直隶 / 南京", "江西", "湖广"))
        if arrears:
            assert actual["浙江"]["官俸欠"] == actual["浙江"]["省库库银"] == 0
            assert 0 < actual["浙江"]["宗禄欠"] < arrears
            repayments = court.read.facts("audit", kind="monthly_payment", detail={"account": "浙江", "purpose": "补欠"})
            assert [(r.detail["category"], r.detail["limit_reason"]) for r in repayments] == [
                ("补发地方官俸", None), ("补发宗室禄米", "balance"),
            ]
            assert [r.detail["paid"] for r in repayments] == pytest.approx([arrears, arrears - oracle["浙江"][0]["宗禄欠"]])
        else:
            assert actual["浙江"]["省库库银"] > 0
        assert all(actual[k]["宗禄欠"] > 0 for k in ("山西", "河南", "陕西"))
        date = court.read.calendar().data
        visible = court.read.arrears_summary(date)["provincial_fiscal"]
        assert [r["region"] for r in visible] == sorted(seeds)
        assert court.read.arrears_summary(date, "emperor")["provincial_fiscal"] == []
        assert "宗室禄米_base" not in court.read.treasury_breakdown()["国库"]["expense"]


def test_clearance_is_atomic_and_uses_opening_rate(game_db):
    key = "南直隶 / 南京"
    with closing(Court(game_db)) as court:
        with pytest.raises(ModelRetry):
            land(court, fact("region", key, registered_land=1))
        for requested, expected in [(30000, 9738), (-2, 0), (1400, 1400)]:
            land(court, fact("region", key, hidden_land=requested))
            region, = court.read.entities("audit", kind="region", key=key)
            assert region.data["registered_land"] + region.data["hidden_land"] == 9738
            assert region.data["hidden_land"] == expected
            assert court.read.facts("audit", kind="changed", entity_id=region.id)[-1].detail["actual"]["hidden_land"] == expected
        court.settle_accounts(court.read.calendar())
        income, = court.read.facts("audit", kind="monthly_income", detail={"source": key, "category": "起运"})
        assessed = (30 + 5.9535) * (1 + 400 / 7938)
        gross = 14.7235 * (1 + 400 / 7938)
        retained, = court.read.facts("audit", kind="monthly_retention", entity_id=region.id)
        assert income.detail["gross"] == pytest.approx(gross)
        assert income.detail["collected"] == pytest.approx(assessed * .82)
        assert income.detail["pool"] + retained.detail["retained"] == pytest.approx(assessed * .82)
        assert retained.detail["retained"] == pytest.approx((assessed - gross) * .82)


def test_rigid_obligations_survive_deferral(game_db):
    with closing(Court(game_db)) as court:
        rigid = ("官俸", "宗室禄米", "内廷俸", "妃嫔")
        for name in rigid:
            for suffix, changes in [("base", {"value": 0}), ("rate", {"value": 0}),
                                    ("base", {"payment_policy": {"factor": .9}})]:
                with pytest.raises(ModelRetry):
                    land(court, fact("fiscal", name + "_" + suffix, **changes))
        land(court, fact("fiscal", "宗室禄米_base", payment_policy={"factor": 1.5, "defer": -.5}))
        assert data(court, "fiscal")["宗室禄米_base"]["payment_policy"] == {"factor": 1, "defer": 0}
        land(court, *(fact("fiscal", name + "_base", payment_policy={"defer": 1}) for name in rigid))
        court.settle_accounts(court.read.calendar())
        fiscal = data(court, "fiscal")
        for key, due in (("官俸", 6), ("内廷俸", 5), ("妃嫔", 3)):
            assert fiscal[key + "_base"]["arrears"] == due
        local = stores(court)
        assert local["江西"]["官俸欠"] == 0
        assert local["江西"]["宗禄欠"] == .79
        assert local["湖广"]["宗禄欠"] == 2.63
        payments = court.read.facts("audit", kind="monthly_payment", detail={"category": "宗室禄米"})
        assert payments and all(p.detail["account"] == p.detail["recipient"] and p.detail["due"] > 0
                                and p.detail["paid"] == 0 and p.detail["limit_reason"] == "policy" for p in payments)

        calendar = court.read.calendar()
        court.settle(calendar, next_month(calendar.data))
        province, fund = "北直隶 / 京师", "补外官旧俸"
        assert local[province]["官俸欠"] == 2
        salary = {"field": "taels", "purpose": "官俸", "counterpart": {"entity_type": "region", "entity": province}}
        land(court, fact("affair", fund, create=True, region=province),
             transfer(province, "中饱", "affair", fund, .55), transfer(province, "中饱", "region", province, .1))
        opening = cash(court)
        with pytest.raises(ModelRetry, match="官俸"):
            land(court, fact("affair", fund) | {"changes": [dict(salary, value=-5400, purpose="补欠")]})
        land(court, fact("affair", fund) | {"changes": [dict(salary, value=-5400)]})
        assert stores(court)[province]["官俸欠"] == pytest.approx(1.46)
        bad = dict(salary, value=-20000, counterpart={"entity_type": "region", "entity": "朝鲜"})
        with pytest.raises(ModelRetry):
            land(court, fact("account", "国库") | {"changes": [bad]})
        before = court.read.treasury(live=True)["国库"]
        land(court, fact("account", "国库") | {"changes": [dict(salary, value=-20000)]})
        assert before - court.read.treasury(live=True)["国库"] == pytest.approx(14600)
        calendar = court.read.calendar()
        results = court.read.open_results([calendar.id], calendar.data)[calendar.id]
        assert [(r["purpose"], r["received"], r["salary_paid_taels"], r["salary_arrears_after_taels"])
                for r in results if r["key"] == province and r["event"] == "received"] == [
            ("专项", 1000, 0, 20000), ("官俸", 5400, 5400, 14600), ("官俸", 14600, 14600, 0)]
        assert opening - cash(court) == pytest.approx(2)
        region = data(court, "region")[province]
        assert "taels" not in region
        st = region["fiscal"]["settle"]["st"]
        assert (st["省库库银"], st["官俸欠"]) == (.1, 0)
        court.settle_accounts(calendar)
        living = court.read.arrears_summary(next_month(calendar.data), "world")["living"]
        assert any("官 28618 20000 28618 20000 0 0 0" in line for line in living)
        assert any("宗 0 7900 15800 2 2" in line for line in living)


def transfer(key, pool, kind, target, amount=999):
    return fact("region", key, fund_transfer={
        "source": pool, "target": {"entity_type": kind, "entity": target}, "amount_wan": amount,
    })


@pytest.mark.parametrize("falls", [False, True], ids=["held", "captured"])
def test_huguang_grant_spending_on_arrival(game_db, falls):
    name = "湖广赈务"
    remit = pay(10000)["facts"][0]
    remit["changes"][0]["counterpart"] = {"entity_type": "affair", "entity": name}
    spend = pay(6000)["facts"][0] | {"entity_type": "affair", "entity": name}
    with closing(Court(game_db)) as court:
        before = court.read.treasury(live=True)
        opening = fact("affair", name, create=True, region="湖广")
        if falls:
            land(court, opening, remit)
        else:
            land(court, opening, remit, spend)
        assert court.read.treasury(live=True) == {**before, "国库": before["国库"] - 10000}
        (key, cargo), = data(court, "transfer").items()
        assert (cargo["taels"], cargo["transit_to"]) == (10000, "湖广")
        if falls:
            land(court, fact("region", "湖广", controlled_by="后金"))
        court.settle_journeys(cargo["arrival_date"])
        if not falls:
            land(court, spend)
            arrived = data(court, "transfer")[key]
            assert (arrived["location"], arrived["taels"]) == ("湖广", 4000)
            land(court, spend)
            assert data(court, "transfer")[key]["taels"] == 0
            assert court.read.treasury(live=True)["内库"] == before["内库"] + 10000
            return

        land(court, fact("affair", name, monthly_funding={"amount": 5000, "account": "国库"}))
        calendar = court.read.calendar()
        court.settle(calendar, next_month(calendar.data))
        court.settle_accounts(court.read.calendar())
        parcels = data(court, "transfer").values()
        assert sorted((t["taels"], t["controlled_by"]) for t in parcels) == [(5000, "后金")] * 2 + [(10000, "后金")]
        handed = court.read.facts("audit", kind="possession_changed")
        assert sorted(f.detail["taels"] for f in handed) == [5000, 5000, 10000]
        assert all(f.detail["date"] for f in handed)
        spend = pay(20000)["facts"][0] | {"entity_type": "affair", "entity": name}
        before = court.read.treasury(live=True)
        land(court, spend)
        assert court.read.treasury(live=True) == before


def test_huguang_remittances_reach_treasury_together(game_db):
    with closing(Court(game_db)) as court:
        court.settle_accounts(court.read.calendar())
        before = cash(court)
        local = stores(court)["湖广"]["省库库银"]
        treasury = court.read.treasury(live=True)["国库"]
        land(court, *(transfer("湖广", "省库", "account", "国库", n) for n in (1, 2)))
        assert stores(court)["湖广"]["省库库银"] == pytest.approx(local - 3)
        assert court.read.treasury(live=True)["国库"] == treasury
        cargo = list(data(court, "transfer").values())
        assert sorted(t["taels"] for t in cargo) == [10000, 20000]
        assert all(t["transit_to"] == "北直隶 / 京师" for t in cargo)
        assert abs(cash(court) - before) < 1e-9
        date = cargo[0]["arrival_date"]
        while (calendar := court.read.calendar()).data["month"] != date["month"]:
            court.settle(calendar, next_month(calendar.data), accounts=False)
        court.settle_journeys(date)
        assert court.read.arrivals("open", date) == []
        assert court.read.treasury(live=True)["国库"] == treasury + 30000
        assert abs(cash(court) - before) < 1e-9


def test_transfers_share_live_balances_and_survive_reopening(game_db):
    with closing(Court(game_db)) as court:
        court.settle_accounts(court.read.calendar())
        with pytest.raises(ModelRetry, match="省库.*中饱"):
            land(court, transfer("浙江", "火耗", "account", "国库", 1))
        for bad in (transfer("浙江", "省库", "army", "满洲八旗主力"), transfer("浙江", "省库", "account", "内库"), transfer("朝鲜", "省库", "account", "国库"),
                    transfer("浙江", "省库", "region", "朝鲜"), transfer("浙江", "省库", "affair", "未立案"),
                    transfer("浙江", "省库", "account", "国库", 0)):
            with pytest.raises(ModelRetry):
                land(court, transfer("浙江", "省库", "account", "国库", 1), bad)
        before = cash(court)
        opening = court.read.treasury(live=True)["国库"]
        result = land(court, transfer("浙江", "省库", "region", "山西"),
                      transfer("浙江", "省库", "account", "国库"),
                      transfer("山西", "中饱", "account", "国库"),
                      fact("region", "山西", jingyun_grant=3))
    with closing(Court(game_db)) as court:
        assert abs(cash(court) - before) < 1e-9
        shipments = data(court, "transfer").values()
        cargo, = (t for t in shipments if t["transit_to"] == "山西")
        assert cargo["travel_speed"] == "押运" and cargo["transit_to"] == "山西"
        assert cargo["distance"] == data(court, "distance")["浙江"]["山西"]
        elapsed = ceil(cargo["distance"] / 45)
        for days in (elapsed - 1, elapsed):
            years, month = divmod(9 + days // 30, 12)
            court.settle_journeys({"year": 1627 + years, "month": month + 1, "day": days % 30 + 1})
            assert (stores(court)["山西"]["省库库银"] > 0) == (days == elapsed)
        for shipment in shipments:
            court.settle_journeys(shipment["arrival_date"])
        assert abs(cash(court) - before) < 1e-9
        assert not any(t["taels"] for t in data(court, "transfer").values())
        expected = [(23 + 3.5025 - 7.0325) * .8 - 3, 0, 10 * .94 * .08]
        assert [r["paid"] / 10000 for r in result if "paid" in r] == pytest.approx(expected)
        assert all(r["limit_reason"] == "balance" for r in result if "paid" in r)
        assert court.read.treasury(live=True)["国库"] - opening == pytest.approx(expected[2] * 10000)
        assert all("fund_transfer" not in r for r in data(court, "region").values())
        local = stores(court)
        assert local["浙江"]["省库库银"] == local["山西"]["C_中饱"] == 0
        receipts = court.read.facts("audit", kind="received")
        assert sorted(f.detail["actual"] / 10000 for f in receipts) == pytest.approx(sorted(expected))
        assert local["山西"]["省库库银"] == pytest.approx(expected[0])
        arrears = 25
        # 380 li from Shanxi takes nine days, already received by desk day.
        henan = local["河南"]["省库库银"]
        land(court, transfer("山西", "省库", "region", "河南", 1))
        assert stores(court)["河南"]["省库库银"] == pytest.approx(henan + 1)
        assert abs(cash(court) - before) < 1e-9
        land(court, transfer("山西", "省库", "army", "陕西边军", 1))
        cargo, = (t for t in data(court, "transfer").values() if t["taels"])
        assert cargo["transit_to"] == "陕西"
        assert data(court, "army")["陕西边军"]["arrears"] == pytest.approx(arrears)
        assert abs(cash(court) - before) < 1e-9
        court.settle_journeys(cargo["arrival_date"])
        assert data(court, "army")["陕西边军"]["arrears"] == pytest.approx(arrears - 1)
        assert cash(court) == pytest.approx(before - 1)


@pytest.mark.parametrize("army_first", [True, False])
@pytest.mark.parametrize("army", ["京营", "陕西边军"])
def test_pool_and_treasury_share_army_arrears_in_order(game_db, army_first, army):
    with closing(Court(game_db)) as court:
        fiscal = data(court, "region")["北直隶 / 京师"]["fiscal"]
        fiscal["settle"]["st"]["省库库银"] = 20
        court.record(("region", "北直隶 / 京师"), [("changed", {})], {"fiscal": fiscal})
        court.record(("account", "国库"), [("changed", {})], {"taels": 0})
        court.record(("army", army), [("changed", {})], {"arrears": 12})
        remit = transfer("北直隶 / 京师", "省库", "account", "国库", 10)
        direct = transfer("北直隶 / 京师", "省库", "army", army, 10)
        pay = fact("account", "国库", taels=-100000)
        pay["changes"][0].update(purpose="补欠", counterpart={"entity_type": "army", "entity": army})
        before = cash(court)
        # A payment before remittance must not borrow against the later credit.
        result = land(court, pay, *([direct, remit, pay] if army_first else [remit, pay, direct]))
        # 京运 loses 6% of the treasury payment. Direct provincial payments arrive in full.
        gross = 2 / .94 if army_first else 10
        local = 12 - gross * .94
        early, treasury = [r for r in result if r["key"] == "国库" and "paid" in r]
        assert early["paid"] == 0 and early["limit_reason"] == "balance"
        assert treasury["paid"] == pytest.approx(gross * 10000)
        assert treasury["limit_reason"] == ("obligation" if army_first else None)
        payments = [r for r in result if r["key"] == "北直隶 / 京师" and "paid" in r]
        provincial = payments[0 if army_first else 1]
        assert provincial["paid"] == pytest.approx(local * 10000)
        assert provincial["limit_reason"] == (None if army_first else "obligation")
        assert stores(court)["北直隶 / 京师"]["省库库银"] == pytest.approx(10 - local)
        if army == "陕西边军":
            parcels = data(court, "transfer").values()
            assert len(parcels) == 3
            cargo, = (t for t in parcels if t["transit_to"])
            assert data(court, "army")[army]["arrears"] == pytest.approx(local)
            court.settle_journeys(cargo["arrival_date"])
        assert data(court, "army")[army]["arrears"] == 0
        assert before - cash(court) == pytest.approx(12 + gross * .06)


@pytest.mark.parametrize("silver", [0, 5])
def test_lost_province_blocks_both_directions_and_loses_all_pools(game_db, silver):
    with closing(Court(game_db)) as court:
        region, = court.read.entities("audit", kind="region", key="浙江")
        fiscal = region.data["fiscal"]
        pools = {"省库库银": silver, "C_中饱": 3}
        fiscal["settle"]["st"].update(pools)
        court.record(("region", region.key), [("changed", {})], {"fiscal": fiscal, "controlled_by": "后金"})
        for bad in (transfer("浙江", "中饱", "account", "国库"), transfer("江西", "省库", "region", "浙江")):
            with pytest.raises(ModelRetry):
                land(court, bad)
        court.settle_accounts(court.read.calendar())
        store = stores(court)["浙江"]
        assert all(store[key] == 0 for key in pools)
        loss, = court.read.facts("audit", kind="province_lost", entity_id=region.id)
        assert loss.detail["lost"] == silver
        assert loss.detail["C_中饱"] == 3


@pytest.mark.parametrize("game_db", ["funded_affair"], indirect=True)
def test_sealed_silver_survives_stipends_and_changes_hands(player, game_db, audit):
    name = "山西赈济"
    player.submit_facts([fact("affair", name, create=True, region="山西"),
                         transfer("山西", "中饱", "affair", name, .7)])
    assert player.press()["failure"] is None
    player.reopen()
    ledger = audit(game_db)
    ids = {e["key"]: e["id"] for e in ledger["entities"] if e["kind"] in ("region", "affair")}
    parcel, = [e for e in ledger["entities"] if e["kind"] == "transfer" and e["data"]["target_id"] == ids[name]]
    assert parcel["data"]["receipt"]["pool"] == "中饱"
    assert parcel["data"]["location"] == "山西"
    assert parcel["data"]["taels"] == 7000
    assert any(f["entity_id"] == ids["山西"] and f["kind"] == "monthly_payment"
               and f["detail"]["date"]["month"] == 11 and f["detail"]["category"] == "地方官俸" and f["detail"]["paid"] > 0 for f in ledger["facts"])
    player.submit_facts([fact("region", "山西", controlled_by="后金")])
    assert player.press()["failure"] is None
    with closing(Court(game_db)) as court:
        captured = data(court, "transfer")[parcel["key"]]
        assert (captured["controlled_by"], captured["taels"]) == ("后金", 7000)
        change, = court.read.facts("audit", kind="possession_changed")
        assert str(change.entity_id) == parcel["id"] and change.detail["to"] == "后金"
        case, = court.read.entities("audit", kind="affair", key=name)
        assert court.read.affair_material([case], court.read.calendar().data)[case.id]["remaining_taels"] == 0


@pytest.mark.parametrize(("grants", "requests", "paid"), [
    ([100], [0.123456789012345, 100], [0.123456789012345, 99.87654321098765]),
    ([100], [0.123456789012345, 90, 100], [0.123456789012345, 90, 9.87654321098765]),
    ([100, 1.2345678901234567], [102], [100, 1.2345678901234567]),
])
def test_fractional_distributions(game_db, grants, requests, paid):
    name = "赈务"
    deposits = [pay(amount)["facts"][0] for amount in grants]
    for grant in deposits:
        grant["changes"][0]["counterpart"] = {"entity_type": "affair", "entity": name}
    payouts = [pay(amount)["facts"][0] | {"entity_type": "affair", "entity": name} for amount in requests]
    with closing(Court(game_db)) as court:
        before = court.read.treasury(live=True)
        land(court, fact("affair", name, create=True), *deposits, *payouts)
        assert [t["taels"] for t in data(court, "transfer").values()] == [0] * len(grants)
        assert court.read.treasury(live=True)["内库"] == before["内库"] + sum(grants)
        assert sorted(f.detail["actual"] for f in court.read.facts("audit", kind="distributed")) == sorted(paid)
