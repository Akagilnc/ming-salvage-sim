"""Deterministic monthly obligations and cash flows, in the ledger transaction."""

from collections import defaultdict
from collections.abc import Container, Mapping, Sequence
from operator import itemgetter
from typing import cast

from sqlalchemy import func, select

from ming.ledger import ENTITY_COLUMNS as E, FACT_COLUMNS as F, FACT_ROWS, Entity, Item, Ledger
from ming.middle.view import EntityView
from ming.middle.declaration import EntityRef
from ming.middle.queries import FUNDED_AFFAIRS
from ming.middle.fields import FIELDS, LEVIES, RIGID_ITEMS
from ming.middle.money import (
    GRANT, POOLS, grant_delivery, remitting_region, ministry_loss, WAN, SETTLEMENT, RegionFiscal, Parameters, obligation as obligation,
    paid_in, payable_army as payable_army, Payment, hand_over, active_policy,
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


def paying_account(army: EntityView, regions: Mapping[str, EntityView]) -> str:
    """The treasury an army's pay falls to, or none where its province's own store pays."""
    region = regions.get(army.data.get("station_region", ""))
    provincial = region is not None and _has_provincial_store(region)
    return army.data.get("pay_account") or ("" if provincial else "国库")


def _arrears_rate(region: EntityView, p: Parameters) -> float:
    return min(1.0, max(0.0, region.data.get("arrears_rate", p.逋赋率)))


def _land_tax(region: EntityView, p: Parameters, arrears_rate: float) -> tuple[float, float, float]:
    """Monthly assessment, gross remittance before arrears and retention, and the silver that comes in."""
    cleared = max(0.0, region.data["opening_hidden_land"] - region.data["hidden_land"])
    reg = region.data["opening_registered_land"]
    base_assessed = p.正赋应征 + p.三饷应征
    rate = base_assessed / reg if reg > 0 and base_assessed > 0 else 0.0
    hidden_revenue = cleared * rate
    surcharge = float(region.data.get("fiscal_surcharge", 0))
    remit_share = min(1.0, p.起运定额 / base_assessed) if base_assessed > 0 else 0.0
    assessed = max(p.三饷应征, base_assessed + surcharge + hidden_revenue)
    gross = max(p.三饷应征, p.起运定额 + surcharge + hidden_revenue * remit_share)
    # A remission comes off the land tax alone: the surtaxes still get what they would have got without it.
    spared = min(p.三饷应征, (base_assessed + hidden_revenue) * (1 - arrears_rate))
    return assessed, gross, max(spared, assessed * (1 - arrears_rate))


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
        self._retentions = self._closing_retentions()
        self.levies: dict[str, dict[str, float]] = {}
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

    def record(self, row: EntityView | Entity, kind: str, detail: Item, changes: Item | None = None) -> None:
        pair = row.kind, row.key
        if pair not in self.changed:
            self.changed[pair] = row if isinstance(row, Entity) else self.ledger.get(row.id)
        entity = self.changed[pair]
        if "affair_id" in detail:
            detail["origin_ref"] = self.origins[detail["affair_id"]]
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
            settle, components = RegionFiscal.read(region).assess(rates, region.data)
            self.levies[region.key] = components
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

    def remittance(self, region: EntityView, fiscal: RegionFiscal) -> None:
        p = fiscal.p
        transit_rate = min(1.0, max(0.0, region.data.get("transit_loss_rate", p.漂没率)))
        arrears_rate = _arrears_rate(region, p)
        assessed, gross, collected = _land_tax(region, p, arrears_rate)
        uncollected = assessed - collected
        meltage = collected * min(1.0, max(0.0, region.data.get("meltage_rate", p.火耗率)))
        retention = min(1.0, max(0.0, self._retentions.get(region.key, float(region.data.get("remittance_retention", 0)))))
        sent: dict[str, float] = {}
        # 「既完新餉，頓逋舊餉」: the surtaxes are filled first, the capital's land tax next, and only it bears the arrears.
        for name, quota in {**self.levies[region.key], "起运": (gross - p.三饷应征) * (1 - arrears_rate)}.items():
            sent[name] = min(quota, collected - sum(sent.values()))
        pool = sum(sent.values()) * (1 - retention)
        retained = max(0.0, collected - pool)
        self.ship(region, {name: amount * (1 - retention) for name, amount in sent.items()}, transit_rate)

        if assessed > 0 or p.正赋应征 > 0:
            updated = fiscal.with_store(省库库银=fiscal.st.省库库银 + retained,
                                        民欠旧赋=fiscal.st.民欠旧赋 + uncollected)
            self.record(region, "monthly_retention", {
                "date": self.date, "gross": gross, "collected": collected, "remittance_pool": pool,
                "retained": retained, "meltage": meltage, "uncollected": uncollected,
                "treasury": updated.st.省库库银, "unit": "万两",
            }, updated.changes(region))

    def ship(self, region: EntityView, pools: dict[str, float], transit: float) -> None:
        """Each surtax goes to its own account, the land tax to the ministry, all over the same road."""
        for category, pool in pools.items():
            if pool > 0 or category == "起运":
                arrived = pool * (1 - transit)
                account = "国库" if category == "起运" else self.config[f"{category}_rate"].data["account"]
                central = ministry_loss("taicang", self.accounts[account].data, self.existing)
                self._record_income(region, account, arrived * (1 - central), {
                    "category": category, "pool": pool, "transit_loss": pool - arrived, "central_loss": arrived * central,
                })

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
        for region in regions:
            fiscal = region.data.get("fiscal", {})
            if not remitting_region(region.data):
                if settling(fiscal):
                    self.lose_province(region)
                continue
            remitting.append(region)
            if settling(fiscal):
                self.remittance(region, RegionFiscal.read(region))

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

    def pay_provincial_armies(self, armies: list[EntityView]) -> None:
        for army in armies:
            region = self.regions_by_key[army.data["station_region"]]
            fiscal = RegionFiscal.read(region)
            available = fiscal.st.省库库银
            detail, received = Payment.prepare(army, region.key, self.existing).settle(region.key, "军饷", available)
            self.record(region, "monthly_payment", detail, fiscal.with_store(省库库银=available - detail["paid"]).changes(region))
            self.record(army, "monthly_payment", detail, received)

    def expenses(self) -> None:
        armies = {e.key: e for e in self.rows if e.kind == "army" and payable_army(e.data)}
        payers: dict[str, list[EntityView]] = defaultdict(list)
        for key in dict.fromkeys([*self.accounts["国库"].data["army_order"], *armies]):
            if key in armies:
                payers[paying_account(armies[key], self.regions_by_key)].append(armies[key])
        recipients = {(e.kind, e.key): e for e in self.rows}
        # A treasury that another sends to pays last, with what was sent in hand.
        sent_to = {item.data["to_account"] for item in self.config.values() if "to_account" in item.data}
        for account in sorted(self.accounts.values(), key=lambda account: account.key in sent_to):
            order: list[str | Item] = account.data.get("payment_order", [])
            for item in order:
                if item == "军饷":
                    for army in payers[account.key]:
                        self.pay(army, account, "军饷")
                elif isinstance(item, str):
                    self.pay_item(self.config[item], account)
                else:
                    ref = EntityRef.model_validate(item)
                    target = recipients[ref.entity_type, ref.entity]
                    # The first month was already paid on landing, either side of the advance.
                    if not (paid_in(target.data, self.date) or paid_in(target.data, self.calendar.data)):
                        self.pay(target, account, ref.entity)
        # A province pays out of its store only after the month's grants have reached it.
        self.pay_provincial_armies(payers[""])
        self.pay_provincial_stipends()

    def pay_item(self, item: EntityView, account: EntityView) -> None:
        region = self.regions_by_key.get(item.data.get("region", ""))
        if region is None:
            paid = self.pay(item, account, item.key)["paid"]
            if "to_account" in item.data:  # What one treasury gives another every month.
                self.income(item, item.data["to_account"], paid, item.key)
        elif settling_province(region):  # A lost province is sent nothing, and nothing falls due to it.
            taels = account.data["taels"]
            detail, received = Payment.prepare(item, account.key, self.existing).settle(account.key, GRANT, taels / WAN)
            losses, store = grant_delivery(region, detail["paid"], ministry_loss("jingyun", account.data, self.existing))
            detail |= losses
            self.record(region, "monthly_payment", detail, store)
            self.record(account, "monthly_payment", detail, {"taels": max(0, taels - detail["paid"] * WAN)})
            self.record(item, "monthly_payment", detail, received)

    def pay(self, target: EntityView, account: EntityView, category: str) -> Item:
        return Payment.prepare(target, account.key, self.existing).pay(account, category, self.record)
