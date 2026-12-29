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


def _arrears_rate(region: EntityView, p: Item) -> float:
    return min(1.0, max(0.0, region.data.get("arrears_rate", p.get("逋赋率", 0))))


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
    def __init__(self, ledger: Ledger) -> None:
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
        self.date = self.calendar.data
        self.accounts = {e.key: e for e in self.rows if e.kind == "account"}
        self.config = {e.key: e for e in self.rows if e.kind == "fiscal"}
        self.regions_by_key = {e.key: e for e in self.rows if e.kind == "region"}
        self.buildings = [e for e in self.rows if e.kind == "building"]
        self.existing = {(e.kind, e.key): e.model_dump() for e in self.rows}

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
                    "起运定额": max(
                        0,
                        settle["_meta"]["正赋起运基线"]
                        + levies
                        + region.data.get("fiscal_surcharge", 0),
                    ),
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
        assessed = max(0, p.get("正赋应征", 0) + p.get("三饷应征", 0) + region.data.get("fiscal_surcharge", 0))
        collected = assessed * (1 - _arrears_rate(region, p))
        pool = min(collected, p["起运定额"])
        arrived = pool * (1 - transit_rate)
        net = arrived * (1 - central_loss)
        self._record_income(region, "国库", net, {
            "category": "起运", "gross": p["起运定额"],
            "collected": collected, "pool": pool,
            "transit_loss": pool - arrived, "central_loss": arrived - net,
        })

    def revenues(self) -> None:
        regions = self.regions_by_key.values()
        remitting = [r for r in regions if remitting_region(r.data)]
        taicang_loss = central_loss("taicang", self.existing)
        for region in remitting:
            fiscal = region.data.get("fiscal", {})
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
                    category = item
                    order = dict.fromkeys([*account.data["army_order"], *armies])
                    targets = [armies[name] for name in order if name in armies]
                else:
                    category = item
                    targets = [self.config[category]]
                for target in targets:
                    # A fund that started this month was paid, or put in arrears, as it landed.
                    if target.kind != "affair" or not paid_in(target.data, self.date):
                        self.pay(target, account, category)

    def pay(self, target: EntityView, account: EntityView, category: str) -> None:
        detail, spent, received = monthly_payment(target, account, category, self.existing)
        self.record(account, "monthly_payment", detail, spent)
        self.record(target, "monthly_payment", detail, received)


def monthly_payment(
    target: Entity | EntityView, account: Entity | EntityView, category: str, existing: dict[tuple[str, str], Item],
) -> tuple[Item, Item, Item]:
    """What is due for the calendar row's month, as far as the account goes: the receipt, and what it changes on either side."""
    date = existing["calendar", "world"]["data"]
    due = obligation((target.kind, target.key), existing)
    prior = current_paid(target.data, date)
    remaining = max(0, due - prior)
    policy = active_policy(target.data, date)
    payable = max(0, due * (1 - policy.defer) - prior)
    paid = min(payable, account.data["taels"] / WAN)
    net_paid = paid
    if account.key == "国库" and target.kind == "army":
        net_paid *= 1 - central_loss("jingyun", existing)
    unpaid = remaining - net_paid
    detail: Item = {
        "date": date,
        "category": category,
        "recipient": target.key,
        "account": account.key,
        "due": due,
        "prior_paid": prior,
        "paid": paid,
        "unpaid": unpaid,
        "limit_reason": "balance" if paid < payable else "policy" if payable < remaining else None,
        "unit": "万两",
    }
    if paid > net_paid:
        detail["loss"] = paid - net_paid
    return detail, {"taels": max(0, account.data["taels"] - paid * WAN)}, {
        "arrears": target.data.get("arrears", 0) + unpaid,
        "month_paid": {"date": date, "amount": prior + net_paid},
    }
