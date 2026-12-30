"""Deterministic monthly obligations and cash flows, in the ledger transaction."""

from copy import deepcopy
from collections.abc import Container, Sequence
from typing import cast

from ming.ledger import Entity, Item, Ledger
from ming.middle.view import EntityView
from ming.middle.declaration import EntityRef, FiscalEnd, MonthlyFunding, PaymentPolicy
from ming.middle.queries import FUNDED_AFFAIRS
from ming.middle.fields import FIELDS

WAN = 10_000
# Building output goes to an account or a 0-100 world scale; "" yields nothing.
OUTPUT_SCALES = {"皇威": "imperial_prestige", "民心": "public_support"}
OUTPUT_METRICS = ["国库", "内库", *OUTPUT_SCALES, ""]
# Provincial taxes collected at a national rate, and the estate's own route.
REGION_TAXES = {"salt_tax": "盐税", "commerce_tax": "商税"}
ESTATE = "皇庄"
# Imported power name. The content id "ming" is rewritten at import and never stored.
MING = "大明"
SETTLEMENT = "settle"


def remitting_region(data: Item) -> bool:
    """Land, salt and commerce remit only from a region 大明 still holds."""
    return data.get("controlled_by") == MING


def settling(fiscal_keys: Container[str]) -> bool:
    """A region the month accounts settle, not every region row."""
    return SETTLEMENT in fiscal_keys


def _has_provincial_store(region: EntityView) -> bool:
    return (
        remitting_region(region.data) and settling(region.data.get("fiscal", {}))
        and region.data["fiscal"][SETTLEMENT]["p"].get("正赋应征", 0) > 0
    )


def _province_treasury(region: EntityView) -> float:
    return float(region.data["fiscal"][SETTLEMENT]["st"].get("省库库银", 0))


def _arrears_rate(region: EntityView, p: Item) -> float:
    return min(1.0, max(0.0, region.data.get("arrears_rate", p.get("逋赋率", 0))))


def _land_tax(region: EntityView, p: Item) -> tuple[float, float]:
    """Monthly assessment and gross remittance before arrears and retention."""
    opening = float(region.data.get("opening_hidden_land", region.data.get("hidden_land", 0.0)))
    cleared = max(0.0, opening - float(region.data.get("hidden_land", opening)))
    hidden_revenue = cleared * 0.005  # 游戏设定：每亩每年折银 0.06 两
    surcharge = float(region.data.get("fiscal_surcharge", 0))
    base_assessed = p.get("正赋应征", 0) + p.get("三饷应征", 0)
    remit_share = min(1.0, p["起运定额"] / base_assessed) if base_assessed > 0 else 0.0
    return max(0.0, base_assessed + surcharge + hidden_revenue), max(0.0, p["起运定额"] + surcharge + hidden_revenue * remit_share)


def _region_health(region: EntityView) -> float:
    if not remitting_region(region.data):
        return 0.0
    p = region.data.get("fiscal", {}).get(SETTLEMENT, {}).get("p", {})
    return 1.0 - _arrears_rate(region, p)


def _average_health(regions: list[EntityView]) -> float:
    return sum(map(_region_health, regions)) / len(regions) if regions else 1.0


def central_loss(route: str, existing: dict[tuple[str, str], Item]) -> float:
    rates = (
        existing.get(("fiscal", f"central_{route}_{part}_loss_rate"), {}).get("data", {}).get("value", 0)
        for part in ("human", "sink")
    )
    return min(1.0, sum(max(0.0, rate) for rate in rates) / 100)


def payable_army(data: Item) -> bool:
    """Pay an army only when 大明 owns it and it already has a salary rate."""
    return data.get("owner_power") == MING and "salary_rate" in data


def has_obligation(purpose: str, kind: str, data: Item) -> bool:
    """Whether this recipient actually carries the named obligation."""
    if purpose == "补欠":
        return "arrears" in data
    if purpose == "当月饷" and kind == "army":
        return payable_army(data)
    return purpose == "当月饷" and kind == "fiscal" and data.get("direction") == "expense"


def levers(config: Sequence[Item]) -> list[str]:
    """Fiscal values the month accounts read; no other value is a decree lever."""
    return [
        *(row["key"] for row in config if row["budget_role"] == "fixed"),
        *(f"{category}_base" for category in REGION_TAXES.values()),
        *(f"{category}_rate" for category in REGION_TAXES.values()),
        "central_taicang_human_loss_rate",
        "central_jingyun_human_loss_rate",
        f"{ESTATE}_base",
        f"{ESTATE}_rate",
    ]


def past_end(date: Item, until: FiscalEnd | None) -> bool:
    return until is not None and (date["year"], date["month"]) > (until.year, until.month)


def active_policy(data: Item, date: Item) -> PaymentPolicy:
    policy = PaymentPolicy.model_validate(data.get("payment_policy", {}))
    if past_end(date, policy.until):
        return PaymentPolicy()
    return policy


def paid_in(data: Item, date: Item) -> bool:
    return data.get("month_paid", {}).get("date") == date


def current_paid(data: Item, date: Item) -> float:
    return data["month_paid"]["amount"] if paid_in(data, date) else 0


def expense_rate(key: str) -> str:
    """The rate paired with a fixed fiscal base, for reading and calculation."""
    return key.removesuffix("_base") + "_rate"


def obligation(pair: tuple[str, str], existing: dict[tuple[str, str], Item]) -> float:
    """The same monthly obligation caps appropriations and monthly payment."""
    data = existing[pair]["data"]
    if pair[0] == "army":
        if not payable_army(data):
            return 0
        base = data.get("manpower", 0) * data.get("salary_rate", 0) / WAN
    elif pair[0] == "affair":
        funding = MonthlyFunding.model_validate(data["monthly_funding"])
        date = existing[("calendar", "world")]["data"]
        if past_end(date, funding.until):
            return 0
        base = funding.amount / WAN
    elif pair[1] == "建筑维护_base":
        base = sum(
            row["data"].get("maintenance", 0)
            for (kind, _), row in existing.items()
            if kind == "building"
        )
    else:
        rate = existing[("fiscal", expense_rate(pair[1]))]["data"][
            "value"
        ]
        base = data["value"] * rate / 100
    return base * active_policy(data, existing[("calendar", "world")]["data"]).factor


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
        self.accounts = {e.key: e for e in self.rows if e.kind == "account"}
        self.config = {e.key: e for e in self.rows if e.kind == "fiscal"}
        self.regions_by_key = {e.key: e for e in self.rows if e.kind == "region"}
        self.buildings = [e for e in self.rows if e.kind == "building"]
        self.existing = {(e.kind, e.key): e.model_dump() for e in self.rows}
        self.existing["calendar", "world"]["data"] = self.date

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
            e
            for e in self.rows
            if e.kind == "region" and settling(e.data.get("fiscal", {}))
        ]
        land = sum(e.data["fiscal"][SETTLEMENT]["st"]["官民田"] for e in regions)
        jiao = events["剿饷开征"] == "已准" and events["剿饷议停"] != "已停"
        lian = events["练饷开征"] == "已准"
        liao_rate = 4 / 3 if events["辽饷升至一分二厘"] == "已准" else 1
        for region in regions:
            fiscal = deepcopy(region.data["fiscal"])
            settle = fiscal[SETTLEMENT]
            settle["_meta"].setdefault(
                "正赋起运基线",
                max(0, settle["p"]["起运定额"] - settle["p"]["三饷应征"]),
            )
            settle["_meta"].setdefault("辽饷九厘基线", settle["p"]["三饷应征"])
            if "剿饷基线" not in settle["_meta"]:
                settle["_meta"].update(
                    {
                        "剿饷基线": settle["st"]["官民田"] / land * 280 / 12,
                        "练饷基线": settle["st"]["官民田"] / land * 730 / 12,
                    }
                )
            components = {
                "辽饷": settle["_meta"]["辽饷九厘基线"] * liao_rate,
                "剿饷": settle["_meta"]["剿饷基线"] if jiao else 0,
                "练饷": settle["_meta"]["练饷基线"] if lian else 0,
            }
            levies = sum(components.values())
            settle["p"].update(
                {
                    "三饷应征": levies,
                    "起运定额": max(0, settle["_meta"]["正赋起运基线"] + levies),
                }
            )
            self.record(
                region, "monthly_assessment",
                {
                    "date": self.date,
                    "levies": levies,
                    "components": components,
                    "surcharge": region.data.get("fiscal_surcharge", 0),
                    "remittance": settle["p"]["起运定额"],
                    "unit": "万两",
                },
                {"fiscal": fiscal},
            )

    def remittance(self, region: EntityView, p: Item, central_loss: float) -> None:
        transit_rate = min(1.0, max(0.0, region.data.get("transit_loss_rate", p.get("漂没率", 0))))
        assessed, gross = _land_tax(region, p)
        collected = assessed * (1 - _arrears_rate(region, p))
        retention = min(1.0, max(0.0, region.data.get("remittance_retention", 0)))
        quota = gross * (1 - retention)
        pool = min(collected, quota)
        retained = max(0.0, collected - pool)
        arrived = pool * (1 - transit_rate)
        net = arrived * (1 - central_loss)
        self._record_income(region, "国库", net, {
            "category": "起运", "gross": gross,
            "collected": collected, "pool": pool,
            "transit_loss": pool - arrived, "central_loss": arrived - net,
        })

        if retained > 0 or _has_provincial_store(region):
            new_balance = _province_treasury(region) + retained
            self._update_province_treasury(region, new_balance, "monthly_retention", {
                "date": self.date, "collected": collected, "remittance_pool": pool,
                "retained": retained, "treasury": new_balance, "unit": "万两",
            })

    def revenues(self) -> None:
        regions = self.regions_by_key.values()
        remitting: list[EntityView] = []
        taicang_loss = central_loss("taicang", self.existing)
        for region in regions:
            fiscal = region.data.get("fiscal", {})
            if not remitting_region(region.data):
                if settling(fiscal) and (lost := _province_treasury(region)) > 0:
                    self._update_province_treasury(region, 0.0, "province_lost", {
                        "date": self.date, "lost": lost, "unit": "万两",
                    })
                continue
            remitting.append(region)
            if settling(fiscal):
                self.remittance(region, fiscal[SETTLEMENT]["p"], taicang_loss)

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

    def _update_province_treasury(self, region: EntityView, balance: float, kind: str, detail: Item) -> None:
        fiscal = deepcopy(region.data["fiscal"])
        fiscal[SETTLEMENT]["st"]["省库库银"] = max(0.0, balance)
        self.record(region, kind, detail, {"fiscal": fiscal})

    def allocate_provinces(self, account: EntityView) -> None:
        recipients = [
            r for r in self.regions_by_key.values()
            if remitting_region(r.data) and settling(r.data.get("fiscal", {}))
            and r.data["fiscal"][SETTLEMENT]["p"].get("拨付gross", 0) > 0
        ]
        if not recipients:
            return
        total_due = sum(r.data["fiscal"][SETTLEMENT]["p"]["拨付gross"] for r in recipients)
        k = min(1.0, max(0.0, account.data["taels"] / WAN) / total_due)
        jingyun = central_loss("jingyun", self.existing)
        for region in recipients:
            p = region.data["fiscal"][SETTLEMENT]["p"]
            due = p["拨付gross"]
            paid = due * k
            after_jingyun = paid * (1 - jingyun)
            emb_rate = min(1.0, max(0.0, region.data.get("embezzlement_rate", p.get("中饱率", 0))))
            net = after_jingyun * (1 - emb_rate)
            detail: Item = {
                "date": self.date, "category": "京运补", "recipient": region.key, "account": account.key,
                "due": due, "prior_paid": 0, "paid": paid, "unpaid": due - paid,
                "jingyun_loss": paid - after_jingyun, "embezzlement_loss": after_jingyun - net,
                "net": net, "limit_reason": "balance" if k < 1 else None, "unit": "万两",
            }
            self.record(account, "monthly_payment", detail, {"taels": max(0, account.data["taels"] - paid * WAN)})
            self._update_province_treasury(region, _province_treasury(region) + net, "monthly_payment", detail)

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

    def pay_provincial_armies(self, provincial: dict[str, EntityView], order: Sequence[str]) -> None:
        for key in order:
            if key not in provincial:
                continue
            army = provincial[key]
            region = self.regions_by_key[army.data["station_region"]]
            available = _province_treasury(region)
            detail, received = _payment(army, region.key, "军饷", available, self.existing)
            self._update_province_treasury(region, available - detail["paid"], "monthly_payment", detail)
            self.record(army, "monthly_payment", detail, received)

    def expenses(self) -> None:
        armies = {
            e.key: e for e in self.rows if e.kind == "army" and payable_army(e.data)
        }
        recipients = {(e.kind, e.key): e for e in self.rows}
        for account in self.accounts.values():
            for item in account.data.get("payment_order", []):
                if isinstance(item, dict):
                    ref = EntityRef.model_validate(item)
                    category = ref.entity
                    targets = [recipients[ref.entity_type, ref.entity]]
                elif item == "军饷":
                    self.pay_armies(account, armies)
                    continue
                else:
                    category = item
                    targets = [self.config[category]]
                for target in targets:
                    # Funds started before or after the advance already settled their first month on landing.
                    if target.kind == "affair" and (paid_in(target.data, self.date) or paid_in(target.data, self.calendar.data)):
                        continue
                    self.pay(target, account, category)

    def pay(self, target: EntityView, account: EntityView, category: str) -> None:
        detail, spent, received = monthly_payment(target, account, category, self.existing)
        self.record(account, "monthly_payment", detail, spent)
        self.record(target, "monthly_payment", detail, received)


def monthly_payment(
    target: Entity | EntityView, account: Entity | EntityView, category: str, existing: dict[tuple[str, str], Item],
) -> tuple[Item, Item, Item]:
    """What is due for the calendar row's month, as far as the account goes: the receipt, and what it changes on either side."""
    detail, received = _payment(target, account.key, category, account.data["taels"] / WAN, existing)
    return detail, {"taels": max(0, account.data["taels"] - detail["paid"] * WAN)}, received


def _payment(
    target: Entity | EntityView, account: str, category: str, available: float, existing: dict[tuple[str, str], Item],
) -> tuple[Item, Item]:
    date = existing["calendar", "world"]["data"]
    due = obligation((target.kind, target.key), existing)
    prior = current_paid(target.data, date)
    remaining = max(0, due - prior)
    policy = active_policy(target.data, date)
    payable = max(0, due * (1 - policy.defer) - prior)
    paid = min(payable, available)
    net_paid = paid
    if account == "国库" and target.kind == "army":
        net_paid *= 1 - central_loss("jingyun", existing)
    unpaid = remaining - net_paid
    detail: Item = {
        "date": date,
        "category": category,
        "recipient": target.key,
        "account": account,
        "due": due,
        "prior_paid": prior,
        "paid": paid,
        "unpaid": unpaid,
        "limit_reason": "balance" if paid < payable else "policy" if payable < remaining else None,
        "unit": "万两",
    }
    if paid > net_paid:
        detail["loss"] = paid - net_paid
    return detail, _payment_credit(target.data, date, unpaid, prior + net_paid)


def _payment_credit(data: Item, date: Item, unpaid: float, amount: float) -> Item:
    received: Item = {"arrears": data.get("arrears", 0) + unpaid}
    # A decree can already have paid the new month before the old one closes.
    credited = data.get("month_paid", {}).get("date")
    if not credited or (credited["year"], credited["month"]) <= (date["year"], date["month"]):
        received["month_paid"] = {"date": date, "amount": amount}
    return received
