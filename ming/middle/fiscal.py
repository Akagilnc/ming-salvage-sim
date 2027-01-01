"""Deterministic monthly obligations and cash flows, in the ledger transaction."""

from collections.abc import Container, Sequence
from itertools import groupby
from operator import itemgetter
from typing import cast

from sqlalchemy import func, or_

from ming.ledger import ENTITY_COLUMNS as E, FACT_COLUMNS as F, FACT_ROWS, Entity, Item, Ledger
from ming.middle.view import EntityView
from ming.middle.calendar import previous_month
from ming.middle.declaration import EntityRef
from ming.middle.queries import FUNDED_AFFAIRS
from ming.middle.fields import FIELDS, RIGID_ITEMS
from ming.middle.money import (
    POOLS, remitting_region, WAN, SETTLEMENT, RegionFiscal, Parameters, central_loss, obligation as obligation,
    paid_in, payable_army as payable_army, Payment, hand_over, allocate, active_policy, net_payment,
)

# Building output goes to an account or a 0-100 world scale; "" yields nothing.
OUTPUT_SCALES = {"皇威": "imperial_prestige", "民心": "public_support"}
OUTPUT_METRICS = ["国库", "内库", *OUTPUT_SCALES, ""]
# Provincial taxes collected at a national rate, and the estate's own route.
REGION_TAXES = {"salt_tax": "盐税", "commerce_tax": "商税"}
LEVIES = ("辽饷", "剿饷", "练饷")
ESTATE = "皇庄"


def settling(fiscal_keys: Container[str]) -> bool:
    """A region the month accounts settle, not every region row."""
    return SETTLEMENT in fiscal_keys


def settling_province(region: EntityView) -> bool:
    return remitting_region(region.data) and settling(region.data.get("fiscal", {}))


def _has_provincial_store(region: EntityView) -> bool:
    return settling_province(region) and RegionFiscal.read(region).p.正赋应征 > 0


def _arrears_rate(region: EntityView, p: Parameters) -> float:
    return min(1.0, max(0.0, region.data.get("arrears_rate", p.逋赋率)))


def _land_tax(region: EntityView, p: Parameters) -> tuple[float, float]:
    """Monthly assessment and gross remittance before arrears and retention."""
    cleared = max(0.0, region.data["opening_hidden_land"] - region.data["hidden_land"])
    reg = region.data["opening_registered_land"]
    base_assessed = p.正赋应征 + p.三饷应征
    rate = base_assessed / reg if reg > 0 and base_assessed > 0 else 0.0
    hidden_revenue = cleared * rate
    surcharge = float(region.data.get("fiscal_surcharge", 0))
    remit_share = min(1.0, p.起运定额 / base_assessed) if base_assessed > 0 else 0.0
    return max(0.0, base_assessed + surcharge + hidden_revenue), max(0.0, p.起运定额 + surcharge + hidden_revenue * remit_share)


def _region_health(region: EntityView) -> float:
    if not remitting_region(region.data):
        return 0.0
    p = RegionFiscal.read(region).p if settling(region.data.get("fiscal", {})) else Parameters()
    return 1.0 - _arrears_rate(region, p)


def _average_health(regions: list[EntityView]) -> float:
    return sum(map(_region_health, regions)) / len(regions) if regions else 1.0


def levers(config: Sequence[Item]) -> list[str]:
    """Adjustable fiscal items. Building maintenance uses payment_policy only."""
    return [
        *(row["key"] for row in config if row["key"] not in RIGID_ITEMS and (row["budget_role"] == "fixed" or row["key"] == "建筑维护_base")),
        *(f"{category}_base" for category in REGION_TAXES.values()),
        *(f"{category}_rate" for category in (*REGION_TAXES.values(), *LEVIES)),
        "central_taicang_human_loss_rate",
        "central_jingyun_human_loss_rate",
        f"{ESTATE}_base",
        f"{ESTATE}_rate",
    ]


class Accounts:
    def __init__(self, ledger: Ledger, date: Item | None = None) -> None:
        self.ledger = ledger
        self.changed: dict[tuple[str, str], Entity] = {}
        funded = ledger.entities(query=FUNDED_AFFAIRS)
        self.origins = {str(row["id"]): row["origin"] for row in funded}
        self.rows = [
            EntityView.model_validate(row)
            for row in [*funded, *ledger.entities(
                kind=(
                    "calendar",
                    "account",
                    "fiscal",
                    "army",
                    "region",
                    "building",
                    "world",
                ),
            )]
        ]
        self.calendar = next(e for e in self.rows if e.kind == "calendar")
        self.date = self.calendar.data if date is None else date
        self._rates = self._closing_rates()
        self.meltage: dict[str, tuple[float, float]] = {}
        receipts = FACT_ROWS.order_by(None).with_only_columns(
            F.entity_id, func.sum(F.detail["actual"].as_float()).label("paid"),
        ).where((E.kind == "army") & F.detail["purpose"].as_string().in_(("补欠", "犒赏")) |
                (E.kind == "region") & (F.detail["salary_paid_taels"].as_float() > 0)).group_by(F.entity_id)
        self.received = {r["entity_id"]: r["paid"] / WAN for r in ledger.facts(query=receipts, kind="received", date=self.date)}
        self.accounts = {e.key: e for e in self.rows if e.kind == "account"}
        self.config = {e.key: e for e in self.rows if e.kind == "fiscal"}
        self.regions_by_key = {e.key: e for e in self.rows if e.kind == "region"}
        self.buildings = [e for e in self.rows if e.kind == "building"]
        self.existing = {(e.kind, e.key): e.model_dump() for e in self.rows}
        self.existing["calendar", "world"]["data"] = self.date

    def _closing_rates(self) -> dict[str, Item]:
        """Pre-settlement work can already have changed the new desk month's rates."""
        month = itemgetter("year", "month")
        rates: dict[str, Item] = {}
        if month(self.date) < month(self.calendar.data):
            fields = ("remittance_retention", "meltage_rate")
            changes = F.detail["changes"]
            query = FACT_ROWS.with_only_columns(E.key, F.date, changes.label("rates")).where(
                E.kind == "region", F.kind == "changed", or_(*(changes[k].as_float().is_not(None) for k in fields)))
            for row in self.ledger.scan(query):
                for field in fields:
                    if field in row["rates"]:
                        prior = rates.setdefault(row["key"], {})
                        if month(row["date"]) <= month(self.date):
                            prior[field] = row["rates"][field]
                        else:
                            prior.setdefault(field, None)
        return rates

    def record_living(self, row: EntityView | Entity, postings: list[tuple[Item, Item]]) -> None:
        """Write once on the last payroll posting, after any automatic repayments."""
        payments = [detail for detail, _ in postings]
        prior: Item = row.data.get("living", {})
        if prior.get("date") != previous_month(self.date):
            prior = {}
        result: Item = {"date": {"year": self.date["year"], "month": self.date["month"]}}
        for pay in payments:
            category = pay["category"]
            if category.startswith("补发"):
                continue
            expected = pay["due"]
            current = pay["prior_paid"] + net_payment(pay) + sum(
                net_payment(p) for p in payments if p["category"] == "补发" + category)
            if category != "宗室禄米":
                current += self.received.get(row.id, 0)
            if category == "地方官俸":
                actual, custom = self.meltage[row.key]
                minimum = expected
                current += actual
                expected += custom
            elif category == "军饷" and "actual_manpower" in row.data:
                minimum = row.data["actual_manpower"] * self.existing["world", "天下"]["data"]["soldier_ration_taels"] / WAN
            else:
                minimum = None
            last = prior.get(category, {})
            result[category] = {
                "当前": current, "期望": expected,
                "低于期望": last.get("低于期望", 0) + 1 if current + 1e-6 < expected else 0,
                "零收": last.get("零收", 0) + 1 if current == 0 else 0,
            }
            if minimum is not None:
                result[category].update(最低=minimum, 低于最低=last.get("低于最低", 0) + 1 if current + 1e-6 < minimum else 0)
        postings[-1][1]["living"] = result

    def record(self, row: EntityView | Entity, kind: str, detail: Item, changes: Item | None = None) -> None:
        pair = row.kind, row.key
        if pair not in self.changed:
            self.changed[pair] = row if isinstance(row, Entity) else self.ledger.get(row.id)
        entity = self.changed[pair]
        if "affair_id" in detail:
            detail["origin_ref"] = self.origins[detail["affair_id"]]
        if row.kind == "army" and kind == "monthly_payment":
            assert changes is not None
            self.record_living(row, [(detail, changes)])
        detail.setdefault("date", self.date)
        entity.record(kind, "", detail, changes)
        # Later fiscal steps consume this entity's uncommitted state, not the read table.
        row.data = entity.data
        if kind == "arrived" and (region := self.regions_by_key.get(entity.data["location"])):
            hand_over(entity, region.data.get("controlled_by"), self.record)

    def income(
        self, source: EntityView, account: str, amount: float, category: str
    ) -> None:
        self._record_income(source, account, amount, {"category": category})

    def _record_income(
        self, source: EntityView, account: str, amount: float, detail: Item
    ) -> None:
        target = self.accounts[account]
        detail = {
            **detail,
            "date": self.date,
            "source": source.key,
            "account": account,
            "amount": amount,
            "unit": "万两",
        }
        # One flow row on the receiving account; the detail names the source.
        self.record(
            target, "monthly_income", detail, {"taels": target.data["taels"] + amount * WAN}
        )

    def taxes(self) -> None:
        rates = {name: self.config[f"{name}_rate"].data["value"] / 100 for name in LEVIES}
        for region in self.regions_by_key.values():
            if not settling(region.data.get("fiscal", {})):
                continue
            settle, components = RegionFiscal.read(region).assess(rates)
            self.record(
                region, "monthly_assessment",
                {
                    "date": self.date,
                    "levies": settle.p.三饷应征,
                    "components": components,
                    "surcharge": region.data.get("fiscal_surcharge", 0),
                    "remittance": settle.p.起运定额,
                    "unit": "万两",
                },
                settle.changes(region),
            )

    def remittance(self, region: EntityView, fiscal: RegionFiscal, central_loss: float) -> None:
        p = fiscal.p
        transit_rate = min(1.0, max(0.0, region.data.get("transit_loss_rate", p.漂没率)))
        assessed, gross = _land_tax(region, p)
        arrears_rate = _arrears_rate(region, p)
        collected = assessed * (1 - arrears_rate)
        rate = self._rates.get(region.key, {}).get("meltage_rate", region.data.get("meltage_rate"))
        meltage = collected * (p.火耗率 if rate is None else rate)
        self.meltage[region.key] = meltage, collected * p.火耗率
        retention = self._rates.get(region.key, {}).get("remittance_retention", region.data.get("remittance_retention")) or 0
        pool = min(collected, gross * (1 - arrears_rate) * (1 - retention))
        retained = max(0.0, collected - pool)
        arrived = pool * (1 - transit_rate)
        net = arrived * (1 - central_loss)
        self._record_income(region, "国库", net, {
            "category": "起运", "gross": gross,
            "collected": collected, "pool": pool,
            "transit_loss": pool - arrived, "central_loss": arrived - net,
        })

        if assessed > 0 or p.正赋应征 > 0:
            uncollected = max(0.0, assessed - collected)
            updated = fiscal.with_store(省库库银=fiscal.st.省库库银 + retained,
                                        民欠旧赋=fiscal.st.民欠旧赋 + uncollected)
            self.record(region, "monthly_retention", {
                "date": self.date, "collected": collected, "remittance_pool": pool,
                "retained": retained, "meltage": meltage, "uncollected": uncollected,
                "treasury": updated.st.省库库银, "unit": "万两",
            }, updated.changes(region))

    def lose_province(self, region: EntityView) -> None:
        row = RegionFiscal.read(region)
        pools = {key: getattr(row.st, key) for key in POOLS.values()}
        if any(amount > 0 for amount in pools.values()):
            # Keep the original "lost" field for treasury silver.
            detail = {"date": self.date, "lost": pools.pop("省库库银"), "unit": "万两"}
            detail.update({key: amount for key, amount in pools.items() if amount})
            self.record(region, "province_lost", detail, row.with_store(**dict.fromkeys(POOLS.values(), 0.0)).changes(region))

    def revenues(self) -> None:
        regions = self.regions_by_key.values()
        remitting: list[EntityView] = []
        taicang_loss = central_loss("taicang", self.existing)
        for region in regions:
            fiscal = region.data.get("fiscal", {})
            if not remitting_region(region.data):
                if settling(fiscal):
                    self.lose_province(region)
                continue
            remitting.append(region)
            if settling(fiscal):
                self.remittance(region, RegionFiscal.read(region), taicang_loss)

        for field, category in REGION_TAXES.items():
            total_weight = sum(r.data.get("fiscal", {}).get(field, 0) for r in regions)
            if total_weight <= 0:
                continue
            base = self.config[f"{category}_base"].data["value"]
            rate = self.config[f"{category}_rate"].data["value"]
            for region in remitting:
                weight = region.data.get("fiscal", {}).get(field, 0)
                if weight > 0:
                    amount = base * (weight / total_weight) * rate / 100
                    self.income(region, "国库", amount, category)

        self.other_revenues()

    def other_revenues(self) -> None:
        regions = self.regions_by_key
        capital = regions.get("北直隶 / 京师")
        factors = {
            "织造_base": _average_health([regions[k] for k in ("南直隶 / 南京", "浙江") if k in regions]),
            "矿税_base": _average_health([r for r in regions.values() if settling(r.data.get("fiscal", {}))]),
        }
        self.income(
            self.config[f"{ESTATE}_base"],
            "内库",
            obligation(("fiscal", f"{ESTATE}_base"), self.existing) * (_region_health(capital) if capital else 1.0),
            ESTATE,
        )
        for item in self.config.values():
            if (
                item.data.get("direction") == "income"
                and item.data["budget_role"] == "fixed"
            ):
                self.income(
                    item,
                    item.data["account"],
                    obligation((item.kind, item.key), self.existing) * factors.get(item.key, 1.0),
                    item.key,
                )

    def production(self) -> None:
        world = next(e for e in self.rows if e.kind == "world")
        for building in self.buildings:
            region = self.regions_by_key.get(building.data.get("region_id", ""))
            if region is not None and not remitting_region(region.data):
                continue
            metric = building.data.get("output_metric", "")
            amount = (
                building.data.get("output_amount", 0)
                * building.data.get("condition", 100)
                / 100
            )
            if region is not None:
                amount *= _region_health(region)
            if metric in self.accounts:
                self.income(building, metric, amount, "建筑产出")
            elif metric:
                if region is not None:
                    amount *= max(0.0, 1.0 - region.data.get("unrest", 0) / 100)
                if amount <= 0:
                    continue
                field = OUTPUT_SCALES[metric]
                lower, upper = cast(tuple[float, float], FIELDS["world", field].bounds)
                actual = min(upper, max(lower, world.data[field] + amount))
                detail = {
                    "date": self.date,
                    "source": building.key,
                    "field": field,
                    "nominal": amount,
                    "actual": actual - world.data[field],
                }
                self.record(world, "monthly_output", detail, {field: actual})

    def allocate_provinces(self, account: EntityView) -> None:
        recipients = [
            (r, fiscal) for r in self.regions_by_key.values()
            if settling_province(r)
            and (fiscal := RegionFiscal.read(r)).p.拨付gross > 0
        ]
        shares = allocate(account.data["taels"], [row.p.拨付gross for _, row in recipients])
        jingyun = central_loss("jingyun", self.existing)
        for (region, row), (paid, balance) in zip(recipients, shares, strict=True):
            due = row.p.拨付gross
            after_jingyun = paid * (1 - jingyun)
            emb_rate = min(1.0, max(0.0, region.data.get("embezzlement_rate", row.p.中饱率)))
            net = after_jingyun * (1 - emb_rate)
            detail: Item = {
                "date": self.date, "category": "京运补", "recipient": region.key, "account": account.key,
                "due": due, "prior_paid": 0, "paid": paid, "unpaid": due - paid,
                "jingyun_loss": paid - after_jingyun, "embezzlement_loss": after_jingyun - net,
                "net": net, "limit_reason": "balance" if paid < due else None, "unit": "万两",
            }
            self.record(account, "monthly_payment", detail, {"taels": balance})
            self.record(region, "monthly_payment", detail, row.with_store(
                省库库银=row.st.省库库银 + net, C_中饱=row.st.C_中饱 + detail["embezzlement_loss"],
            ).changes(region))

    def pay_armies(self, account: EntityView, armies: dict[str, EntityView]) -> None:
        order = list(dict.fromkeys([*account.data["army_order"], *armies]))
        provincial: dict[str, EntityView] = {}
        for key in order:
            if key not in armies:
                continue
            army = armies[key]
            region = self.regions_by_key.get(army.data.get("station_region", ""))
            if account.key == "国库" and region and _has_provincial_store(region):
                provincial[key] = army
            else:
                self.pay(army, account, "军饷")
        if account.key == "国库":
            self.allocate_provinces(account)
            self.pay_provincial_armies(provincial, order)
            self.pay_provincial_stipends()

    def pay_provincial_stipends(self) -> None:
        defer = active_policy(self.config["宗室禄米_base"].data, self.date).defer
        stipends = (("官俸", "地方官俸", 0.0), ("宗禄", "宗室禄米", defer))
        for region in self.regions_by_key.values():
            if not settling_province(region):
                continue
            row = RegionFiscal.read(region)
            postings: list[tuple[Item, Item]] = []
            for back in (False, True):
                for key, category, withheld in stipends:
                    debt = key + "欠"
                    owed = getattr(row.st, debt)
                    due = owed if back else row.p.Due.get(key, 0)
                    if due <= 0 or back and (withheld or row.st.省库库银 <= 0):
                        continue
                    payment = Payment(region, self.date, due, 0, due, due * (1 - withheld), 0)
                    detail, paid = payment.flow(region.key, "补发" + category if back else category, row.st.省库库银)
                    if back:
                        detail["purpose"] = "补欠"
                    row = row.with_store(省库库银=row.st.省库库银 - paid,
                                         **{debt: owed - paid if back else owed + detail["unpaid"]})
                    postings.append((detail, row.changes(region)))
            if postings:
                self.record_living(region, postings)
                for detail, changes in postings:
                    self.record(region, "monthly_payment", detail, changes)

    def pay_provincial_armies(self, provincial: dict[str, EntityView], order: Sequence[str]) -> None:
        for key in order:
            if key not in provincial:
                continue
            army = provincial[key]
            region = self.regions_by_key[army.data["station_region"]]
            fiscal = RegionFiscal.read(region)
            available = fiscal.st.省库库银
            detail, received = Payment.prepare(army, region.key, self.existing).settle(region.key, "军饷", available)
            self.record(region, "monthly_payment", detail, fiscal.with_store(省库库银=available - detail["paid"]).changes(region))
            self.record(army, "monthly_payment", detail, received)

    def expenses(self) -> None:
        armies = {
            e.key: e for e in self.rows if e.kind == "army" and payable_army(e.data)
        }
        recipients = {(e.kind, e.key): e for e in self.rows}
        for account in self.accounts.values():
            order: list[str | Item] = account.data.get("payment_order", [])
            # 游戏设定：军饷与专款按序，国库相邻常支按可付额同比例支给。
            for routine, items in groupby(order, lambda item: isinstance(item, str) and item != "军饷"):
                if routine and account.key == "国库":
                    self.pay_routine(account, [self.config[key] for key in items if isinstance(key, str)])
                    continue
                for item in items:
                    if item == "军饷":
                        self.pay_armies(account, armies)
                    elif isinstance(item, str):
                        self.pay(self.config[item], account, item)
                    else:
                        ref = EntityRef.model_validate(item)
                        target = recipients[ref.entity_type, ref.entity]
                        # The first month was already paid on landing, either side of the advance.
                        if not (paid_in(target.data, self.date) or paid_in(target.data, self.calendar.data)):
                            self.pay(target, account, ref.entity)

    def pay_routine(self, account: EntityView, targets: list[EntityView]) -> None:
        payments = [Payment.prepare(target, account.key, self.existing) for target in targets]
        shares = allocate(account.data["taels"], [payment.payable for payment in payments])
        for target, payment, (paid, balance) in zip(targets, payments, shares, strict=True):
            detail, received = payment.settle(account.key, target.key, paid)
            self.record(account, "monthly_payment", detail, {"taels": balance})
            self.record(target, "monthly_payment", detail, received)

    def pay(self, target: EntityView, account: EntityView, category: str) -> None:
        Payment.prepare(target, account.key, self.existing).pay(account, category, self.record)
