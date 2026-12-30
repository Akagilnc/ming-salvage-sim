"""Deterministic monthly obligations and cash flows, in the ledger transaction."""

from collections.abc import Container, Sequence
from itertools import groupby
from operator import itemgetter
from typing import cast

from sqlalchemy import func, select

from ming.ledger import ENTITY_COLUMNS as E, FACT_COLUMNS as F, FACT_ROWS, Entity, Item, Ledger
from ming.middle.view import EntityView
from ming.middle.declaration import EntityRef
from ming.middle.queries import FUNDED_AFFAIRS
from ming.middle.fields import FIELDS, RIGID_ITEMS
from ming.middle.money import (
    POOLS, remitting_region, WAN, SETTLEMENT, RegionFiscal, Parameters, central_loss, monthly_payment, obligation as obligation,
    paid_in, payable_army as payable_army, Payment, allocate, active_policy,
)

# Building output goes to an account or a 0-100 world scale; "" yields nothing.
OUTPUT_SCALES = {"皇威": "imperial_prestige", "民心": "public_support"}
OUTPUT_METRICS = ["国库", "内库", *OUTPUT_SCALES, ""]
# Provincial taxes collected at a national rate, and the estate's own route.
REGION_TAXES = {"salt_tax": "盐税", "commerce_tax": "商税"}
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
    opening = float(region.data.get("opening_hidden_land", region.data.get("hidden_land", 0.0)))
    cleared = max(0.0, opening - float(region.data.get("hidden_land", opening)))
    reg = float(region.data.get("opening_registered_land") or region.data.get("registered_land") or 0)
    rate = (p.正赋应征 / reg) if reg > 0 and p.正赋应征 > 0 else 0.0
    hidden_revenue = cleared * rate
    surcharge = float(region.data.get("fiscal_surcharge", 0))
    base_assessed = p.正赋应征 + p.三饷应征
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
        *(f"{category}_rate" for category in REGION_TAXES.values()),
        "central_taicang_human_loss_rate",
        "central_jingyun_human_loss_rate",
        f"{ESTATE}_base",
        f"{ESTATE}_rate",
    ]


class Accounts:
    def __init__(self, ledger: Ledger, date: Item | None = None) -> None:
        self.ledger = ledger
        self.changed: dict[tuple[str, str], Entity] = {}
        self.rows = [
            EntityView.model_validate(row)
            for row in [*ledger.entities(query=FUNDED_AFFAIRS), *ledger.entities(
                kind=(
                    "calendar",
                    "account",
                    "fiscal",
                    "army",
                    "region",
                    "building",
                    "world",
                    "historical_event",
                ),
            )]
        ]
        self.calendar = next(e for e in self.rows if e.kind == "calendar")
        self.date = self.calendar.data if date is None else date
        self._retentions = self._closing_retentions()
        self.accounts = {e.key: e for e in self.rows if e.kind == "account"}
        self.config = {e.key: e for e in self.rows if e.kind == "fiscal"}
        self.regions_by_key = {e.key: e for e in self.rows if e.kind == "region"}
        self.buildings = [e for e in self.rows if e.kind == "building"]
        self.existing = {(e.kind, e.key): e.model_dump() for e in self.rows}
        self.existing["calendar", "world"]["data"] = self.date

    def _closing_retentions(self) -> dict[str, float]:
        """Works may have already changed next month's rates on the live regions."""
        month = itemgetter("year", "month")
        closing = month(self.date)
        if closing >= month(self.calendar.data):
            return {}

        rate = F.detail["changes"]["remittance_retention"].as_float()
        month_no = F.date["year"].as_integer() * 12 + F.date["month"].as_integer()
        closing_no = closing[0] * 12 + closing[1]
        changes = FACT_ROWS.with_only_columns(E.key).order_by(None).where(
            E.kind == "region", F.kind == "changed", rate.is_not(None),
        )
        changed_later = [
            row["key"] for row in self.ledger.scan(changes.where(month_no > closing_no).distinct())
        ]
        if not changed_later:
            return {}

        ranked = changes.add_columns(
            rate.label("rate"),
            func.row_number().over(partition_by=E.key, order_by=F.position.desc()).label("rn"),
        ).where(E.key.in_(changed_later), month_no <= closing_no).subquery()
        latest = select(ranked.c.key, ranked.c.rate).where(ranked.c.rn == 1)
        rates = dict.fromkeys(changed_later, 0.0)
        rates.update((row["key"], row["rate"]) for row in self.ledger.scan(latest))
        return rates

    def record(self, row: EntityView, kind: str, detail: Item, changes: Item | None = None) -> None:
        pair = row.kind, row.key
        if pair not in self.changed:
            self.changed[pair] = self.ledger.get(row.id)
        entity = self.changed[pair]
        entity.record(kind, "", detail, changes)
        # Later fiscal steps consume this entity's uncommitted state, not the read table.
        row.data = entity.data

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
        events = {
            e.key: e.data.get("terminal_reason") for e in self.rows if e.kind == "historical_event"
        }
        regions = [
            (e, RegionFiscal.read(e))
            for e in self.rows
            if e.kind == "region" and settling(e.data.get("fiscal", {}))
        ]
        # Pre-migration saves may still have toy-scale registered_land.
        areas: dict[str, float] = {}
        if any(row.meta.剿饷基线 is None or row.meta.练饷基线 is None for _, row in regions):
            areas = {
                r.key: float(
                    r.data.get("opening_registered_land")
                    or (row.st.model_extra or {}).get("官民田")
                    or r.data.get("registered_land")
                    or 0
                )
                for r, row in regions if row.p.正赋应征 > 0
            }
        land = sum(areas.values())
        jiao = events["剿饷开征"] == "已准" and events["剿饷议停"] != "已停"
        lian = events["练饷开征"] == "已准"
        liao_rate = 4 / 3 if events["辽饷升至一分二厘"] == "已准" else 1
        for region, row in regions:
            settle, components = row.assess(areas.get(region.key, 0) / land if land > 0 else 0, liao_rate, jiao, lian)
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
        uncollected = max(0.0, assessed - collected)
        meltage = assessed * min(1.0, max(0.0, region.data.get("meltage_rate", p.火耗率))) * (1 - arrears_rate)
        retention = min(1.0, max(0.0, self._retentions.get(region.key, float(region.data.get("remittance_retention", 0)))))
        pool = min(collected, gross * (1 - retention))
        retained = max(0.0, collected - pool)
        arrived = pool * (1 - transit_rate)
        net = arrived * (1 - central_loss)
        self._record_income(region, "国库", net, {
            "category": "起运", "gross": gross,
            "collected": collected, "pool": pool,
            "transit_loss": pool - arrived, "central_loss": arrived - net,
        })

        if assessed > 0 or p.正赋应征 > 0:
            updated = fiscal.with_store(省库库银=fiscal.st.省库库银 + retained,
                                        C_地方截留=fiscal.st.C_地方截留 + meltage,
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
            for key, category, withheld in stipends:
                due = row.p.Due.get(key, 0)
                if due <= 0:
                    continue
                payment = Payment(region, self.date, due, 0, due, due * (1 - withheld), 0)
                detail, _ = payment.flow(region.key, category, row.st.省库库银)
                debt = key + "欠"
                row = row.with_store(省库库银=row.st.省库库银 - detail["paid"],
                                     **{debt: getattr(row.st, debt) + detail["unpaid"]})
                self.record(region, "monthly_payment", detail, row.changes(region))

            for key, category, withheld in stipends:
                if row.st.省库库银 <= 0:
                    break
                debt = key + "欠"
                due = getattr(row.st, debt)
                if withheld > 0 or due <= 0:
                    continue
                payment = Payment(region, self.date, due, 0, due, due, 0)
                detail, repaid = payment.flow(region.key, "补发" + category, row.st.省库库银)
                detail["purpose"] = "补欠"
                row = row.with_store(省库库银=row.st.省库库银 - repaid, **{debt: due - repaid})
                self.record(region, "monthly_payment", detail, row.changes(region))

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
        detail, spent, received = monthly_payment(target, account, category, self.existing)
        self.record(account, "monthly_payment", detail, spent)
        self.record(target, "monthly_payment", detail, received)
