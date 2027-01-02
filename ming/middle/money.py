"""Payment terms, transfers and provincial fiscal data at the ledger boundary."""

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from ming.ledger import ENTITY_COLUMNS as E, ENTITY_ROWS, Entity, Item, Ledger
from ming.middle.calendar import CAPITAL, CAPITAL_REGION
from ming.middle.declaration import changed_entities, Change, Fact, FiscalEnd, MonthlyFunding, PaymentPolicy
from ming.middle.fields import FIELDS_BY_KIND, fail, field_values
from ming.middle.travel import load_distances, silver_journey
from ming.middle.view import DEBT_PREFIX, EntityView, WAN as WAN

MING = "大明"
SETTLEMENT = "settle"
MINISTRY = "户部"
GRANT = "京运补"


class FiscalData(BaseModel):
    # Keep opening annotations and unrelated ledger fields on every write.
    model_config = ConfigDict(frozen=True, extra="allow")


class Parameters(FiscalData):
    正赋应征: float = 0
    三饷应征: float = 0
    起运定额: float = 0
    火耗率: float = 0
    Due: dict[str, float] = Field(default_factory=dict)
    逋赋率: float = 0
    漂没率: float = 0
    中饱率: float = 0


class Store(FiscalData):
    省库库银: float = 0
    C_中饱: float = 0
    官俸欠: float = 0
    宗禄欠: float = 0
    民欠旧赋: float = 0


class Baselines(FiscalData):
    正赋起运基线: float = 0
    辽饷九厘基线: float
    剿饷基线: float
    练饷基线: float


class RegionFiscal(FiscalData):
    p: Parameters
    st: Store
    meta: Baselines = Field(alias="_meta")

    @classmethod
    def read(cls, region: EntityView | Entity) -> "RegionFiscal":
        return cls.model_validate(region.data["fiscal"][SETTLEMENT])

    def changes(self, region: EntityView | Entity) -> Item:
        return {"fiscal": {**region.data["fiscal"], SETTLEMENT: self.model_dump(by_alias=True, exclude_unset=True)}}

    def with_store(self, **balances: float) -> "RegionFiscal":
        return self.model_copy(update={"st": self.st.model_copy(update=balances)})

    def assess(self, rates: dict[str, float]) -> tuple["RegionFiscal", dict[str, float]]:
        base = self.meta.正赋起运基线
        components = {
            "辽饷": self.meta.辽饷九厘基线 * rates["辽饷"],
            "剿饷": self.meta.剿饷基线 * rates["剿饷"],
            "练饷": self.meta.练饷基线 * rates["练饷"],
        }
        levies = sum(components.values())
        params = self.p.model_copy(update={"三饷应征": levies, "起运定额": max(0.0, base + levies)})
        return self.model_copy(update={"p": params}), components


def loss_keys(route: str) -> tuple[str, str]:
    return f"central_{route}_human_loss_rate", f"central_{route}_sink_loss_rate"


def central_loss(route: str, existing: dict[tuple[str, str], Item]) -> float:
    rates = (
        existing.get(("fiscal", key), {}).get("data", {}).get("value", 0)
        for key in loss_keys(route)
    )
    return min(1.0, sum(max(0.0, rate) for rate in rates) / 100)


def remitting_region(data: Item) -> bool:
    """Land, salt and commerce remit only from a region 大明 still holds."""
    return data.get("controlled_by") == MING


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


def obligation(
    pair: tuple[str, str], existing: dict[tuple[str, str], Item], policy: PaymentPolicy | None = None,
) -> float:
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
        rate = existing["fiscal", expense_rate(pair[1])]["data"]["value"]
        base = data["value"] * rate / 100
    if policy is None:
        policy = active_policy(data, existing["calendar", "world"]["data"])
    return base * policy.factor


def ships_silver(payer: Item) -> bool:
    """The ministry sends silver out by road; the other treasuries hand it over in the capital."""
    return payer.get("department") == MINISTRY


def ministry_loss(route: str, account: Item, existing: dict[tuple[str, str], Item]) -> float:
    """What the ministry's own vaults lose, taking silver in or sending it out; no other treasury bears it."""
    return central_loss(route, existing) if ships_silver(account) else 0.0


def _via_jingyun(payer: Item, kind: str, recipient: Item) -> bool:
    """An army's pay from the ministry goes out by road; the garrison of the capital draws it at the vault."""
    # The region is the recorded fact; the written station only tells the capital from the rest of its own region.
    in_capital = (recipient.get("station_region") or CAPITAL_REGION) == CAPITAL_REGION and CAPITAL in str(recipient.get("station"))
    return ships_silver(payer) and kind == "army" and not in_capital


def grant_delivery(region: Entity | EntityView, paid: float, loss: float) -> tuple[Item, Item]:
    """What a grant loses on the road and to embezzlement, and the province's store once the rest arrives."""
    if not remitting_region(region.data):
        fail("counterpart", region.key, "大明控制的省", "该省已失，银无处交割，删去这笔拨款。")
    row = RegionFiscal.read(region)
    shipped = paid * (1 - loss)
    net = shipped * (1 - min(1.0, max(0.0, region.data.get("embezzlement_rate", row.p.中饱率))))
    return {"jingyun_loss": paid - shipped, "embezzlement_loss": shipped - net}, row.with_store(
        省库库银=row.st.省库库银 + net, C_中饱=row.st.C_中饱 + shipped - net).changes(region)


def load_payment_context(
    ledger: Ledger, entries: list[tuple[int, bool, Fact]], existing: dict[tuple[str, str], Item],
    known: Callable[[str, str], Entity],
) -> dict[tuple[str, str], Item]:
    expenses: set[str] = set()
    rates: set[str] = set()
    remittances: set[str] = set()
    origins: set[str] = set()
    for _, payment, fact in entries:
        entity = known(fact.entity_type, fact.entity)
        if payment:
            if entity.kind == "affair":
                remittances.add(entity.key)
            change = fact.changes[0]
            if change.counterpart is not None:
                recipient = known(change.counterpart.entity_type, change.counterpart.entity)
                if recipient.kind == "affair" or (fact.affair and change.purpose == "归还"):
                    origins.add(CAPITAL_REGION)
                if recipient.kind == "fiscal" and change.purpose == "当月饷":
                    expenses.add(recipient.key)
                if ships_silver(entity.data) and recipient.kind == "army" or "region" in recipient.data and recipient.kind == "fiscal":
                    rates.update(loss_keys("jingyun"))
    origins.update(changed_entities((f for _, _, f in entries), "region", "fund_transfer"))
    load_distances(ledger, origins, existing)
    rates.update(expense_rate(key) for key in expenses if key != "建筑维护_base")
    rates -= {key for kind, key in existing if kind == "fiscal"}
    if rates:
        for row in ledger.entities(kind="fiscal", query=ENTITY_ROWS.where(E.key.in_(rates))):
            existing[row["kind"], row["key"]] = row
    if "建筑维护_base" in expenses:
        for row in ledger.entities(kind="building"):
            existing.setdefault((row["kind"], row["key"]), row)
    projected: dict[tuple[str, str], Item] = {pair: {**row, "data": dict(row["data"])} for pair, row in existing.items()}
    regions = changed_entities((f for _, _, f in entries), "region", "controlled_by")
    affair_funds(ledger, {str(projected["affair", k]["id"]): projected["affair", k] for k in remittances},
                 {k: projected["region", k] for k in regions})
    return projected


def affair_funds(ledger: Ledger, rows: dict[str, Item], regions: dict[str, Item]) -> None:
    """Load arrived parcels once for all disbursing affairs and changing provinces."""
    if not rows and not regions:
        return
    for row in rows.values():
        row.update(funds=Decimal(0), parcels={})
    for region in regions.values():
        region["local"] = []
    held = ENTITY_ROWS.where(
        E.data["taels"].as_float() > 0, E.data["transit_to"].as_string() == "",
        E.data["target_id"].as_string().in_(rows) | E.data["location"].as_string().in_(regions),
    )
    for cargo in ledger.entities(kind="transfer", query=held):
        data = cargo["data"]
        index_parcel(cargo, rows.get(data["target_id"]), regions.get(data["location"]))


def index_parcel(cargo: Item, case: Item | None, region: Item | None) -> None:
    if region is not None and "local" in region:
        region["local"].append((cargo, case))
    if case is not None and "funds" in case and remitting_region(cargo["data"]):
        case["funds"] += Decimal(str(cargo["data"]["taels"]))
        case["parcels"][cargo["id"]] = cargo


def hand_over(cargo: Entity, owner: str | None, record: Callable[[Entity, str, Item, Item], None]) -> bool:
    data = cargo.data
    if not owner or not data["taels"] or data["controlled_by"] == owner:
        return False
    record(cargo, "possession_changed", {"from": data["controlled_by"], "to": owner, "taels": data["taels"],
                                          "location": data["location"]}, {"controlled_by": owner})
    return True


def change_possession(region: Entity, projected: dict[tuple[str, str], Item], known: Callable[..., Entity],
                      record: Callable[..., None]) -> None:
    owner = region.data["controlled_by"]
    for row, case in projected["region", region.key]["local"]:
        cargo = known("transfer", row["key"], row["id"])
        data = cargo.data
        if not hand_over(cargo, owner, record):
            continue
        if case is not None and "funds" in case and data["controlled_by"] == MING:
            case["funds"] -= Decimal(str(data["taels"]))
            del case["parcels"][cargo.id]
        index_parcel(cargo.snapshot(), case, None)


def distribute(row: Item, amount: Decimal, recipient: Entity, known: Callable[..., Entity], record: Callable[..., None]) -> None:
    while amount > 0:
        parcel = next(iter(row["parcels"].values()))
        cargo = known("transfer", parcel["key"], parcel["id"])
        balance = Decimal(str(cargo.data["taels"]))
        paid = min(amount, balance)
        remaining = float(balance - paid)
        record(cargo, "distributed", {"target_id": str(recipient.id), "actual": float(paid)}, {"taels": remaining})
        row["funds"] += Decimal(str(remaining)) - balance
        if paid == balance:
            del row["parcels"][cargo.id]
        amount -= paid


MONEY_FIELDS = {"taels", "forgiven_taels"}


def is_loan(change: Change) -> bool:
    return change.field == "forgiven_taels" or change.purpose in {"借支", "归还"}


def check_money(fact: Fact, change: Change, path: str) -> None:
    if change.purpose == "官俸" and (change.field != "taels" or not change.counterpart or change.counterpart.entity_type != "region"):
        fail(path, change.model_dump(), "taels、counterpart 为 region", "补发外官旧俸须指明所属省。")
    if is_loan(change) and (fact.entity_type != "account" or change.field not in MONEY_FIELDS or change.counterpart is None
                            or change.counterpart.entity_type != "account"
                            or (change.field == "forgiven_taels" and change.purpose is not None)):
        fail(path, change.model_dump(), "两库间的借还或豁免", "核对账户与 counterpart。")
    if change.field != "taels":
        if change.counterpart is not None and change.field != "forgiven_taels":
            fail(path + ".counterpart", change.counterpart.model_dump(), "省略",
                 "删掉 counterpart。它只属于钱粮往来，重交整份。")
        return
    if fact.entity_type == "affair" and (change.counterpart is None or change.counterpart.entity_type == "affair"):
        fail(path + ".counterpart", change.model_dump()["counterpart"],
             {"entity_type": [kind for kind in FIELDS_BY_KIND if kind != "affair"], "entity": "收方正名"},
             "事务给散须填实际收银的军队、财政科目、地区、属地或阶级等，不转给另一桩事务；改解的银由原事务直接散给新收方。用 read_records 核对正名，重交整份。")
    if change.counterpart is None:
        if change.value < 0:
            fail(path + ".counterpart", None, {"entity_type": list(FIELDS_BY_KIND), "entity": "收方正名"}, "支出补上 counterpart 收方，重交整份。")
        return
    kind = change.counterpart.entity_type
    # The imported calendar is addressable even though it has no writable fields.
    if kind not in FIELDS_BY_KIND and kind != "calendar":
        fail(path + ".counterpart.entity_type", kind, list(FIELDS_BY_KIND), "收方类型改成 expected，重交整份。")
    if kind in {"army", "fiscal"} and change.purpose is None:
        fail(path + ".purpose", None, ["补欠", "当月饷", "犒赏", "专项"],
             "付给军队或财政科目的款补上 purpose，重交整份。")
    if kind == "region" and change.purpose == "补欠":
        fail(path + ".purpose", change.purpose, ["官俸", None], "外官实领旧俸填官俸，普通地区收款省略 purpose，重交整份。")
    if fact.entity_type == "affair" and kind not in {"army", "fiscal", "region"}:
        change.purpose = None
    if change.value > 0:
        fail(path + ".value", change.value, "付方负数增减，加 counterpart 收方",
             "有往来方的款改写到付方去；账外进项用正数且省略 counterpart。重交整份。")


def arrears_taels(row: Item) -> Decimal:
    if "arrears_taels" not in row:
        data = row["data"]
        if row["kind"] == "region" and SETTLEMENT not in data.get("fiscal", {}):
            fail("counterpart", row["key"], "有官俸账的省份", "核对外官所属省。")
        owed = data["fiscal"][SETTLEMENT]["st"].get("官俸欠", 0) if row["kind"] == "region" else data.get("arrears", 0)
        row["arrears_taels"] = Decimal(str(max(0, owed))) * WAN
    return row["arrears_taels"]


def remaining_arrears(owed: float, taels: float) -> float:
    # Reserved silver limits subsequent payments, but only delivered silver clears debt.
    return max(0.0, owed - taels / WAN)


def against_obligation(sent: Decimal, due: Decimal, rate: Decimal = Decimal(0)) -> tuple[Decimal, Decimal]:
    """Gross silver spent and net silver received, capped by the outstanding obligation."""
    if rate >= 1:
        return min(sent, due), Decimal(0)
    net = sent * (1 - rate)
    return (due / (1 - rate), due) if net > due else (sent, net)


def debt_balance(borrower: Entity, creditor: str) -> Decimal:
    return Decimal(str(borrower.data.get(DEBT_PREFIX + creditor, 0)))


def reduce_debt(
    fact: Fact, payer: Entity, amount: Decimal, reason: str | None,
) -> Item:
    change = fact.changes[0]
    assert change.counterpart is not None
    creditor = change.counterpart.entity
    owed = debt_balance(payer, creditor)
    if change.field == "forgiven_taels":
        detail = field_values(fact, payer.data, None)
        paid = min(owed, max(Decimal(0), Decimal(str(change.value))))
        detail["actual"][change.field] = float(paid)
        detail["changes"] = {}
    else:
        spent, paid = against_obligation(-amount, owed)
        surplus = -amount - spent
        if surplus:
            reason = "obligation"
            if fact.affair is None:
                amount = -spent
        detail = field_values(fact, payer.data, float(amount))
        detail["limit_reason"] = reason
        if surplus and fact.affair is not None:
            detail.update(received=float(paid), surplus=float(surplus))
    detail["changes"][DEBT_PREFIX + creditor] = float(owed - paid)
    return detail


def money_amounts(
    fact: Fact, payer: Entity, projected: dict[tuple[str, str], Item],
) -> tuple[Item, Item, Decimal]:
    """Every payment in decimal taels, capped by the payer's balance and by the named obligation."""
    change = fact.changes[0]
    balance = projected[payer.kind, payer.key]["funds"] if payer.kind == "affair" else Decimal(str(payer.data.get("taels", 0)))
    requested = Decimal(str(change.value))
    amount = max(requested, -max(Decimal(0), balance))
    reason = "balance" if amount != requested else None
    if change.field == "forgiven_taels" or change.purpose == "归还":
        return reduce_debt(fact, payer, amount, reason), {}, amount
    receipt: Item = {}
    recipient = (change.counterpart.entity_type, change.counterpart.entity) if change.counterpart else None
    rate = Decimal(0)
    row = projected.get(recipient) if recipient else None
    if recipient is not None and row is not None and _via_jingyun(payer.data, recipient[0], row["data"]):
        rate = Decimal(str(central_loss("jingyun", projected)))
    delivered = None
    if recipient is not None and row is not None and (
        change.purpose == "官俸" or recipient[0] in {"army", "fiscal"} and change.purpose in {"补欠", "当月饷"}
    ):
        owes = change.purpose == "官俸" or has_obligation(change.purpose, recipient[0], row["data"])
        if owes or payer.kind == "affair":
            limit = "month_remaining" if change.purpose == "当月饷" else "arrears_taels"
            date = projected["calendar", "world"]["data"]
            prior = current_paid(row["data"], date) if change.purpose == "当月饷" else 0
            if limit == "arrears_taels":
                arrears_taels(row)
            elif limit not in row:
                row[limit] = Decimal(str(max(0, obligation(recipient, projected) - prior))) * WAN if owes else Decimal(0)
            spent, delivered = against_obligation(-amount, row[limit], rate)
            if spent < -amount:
                amount, reason = -spent, "obligation"
            row[limit] -= delivered
            if owes and change.purpose == "当月饷":
                receipt["month_paid"] = row["data"]["month_paid"] = {"date": date, "amount": prior + float(delivered) / WAN}
            elif owes and change.purpose == "补欠":
                receipt["arrears"] = remaining_arrears(row["data"]["arrears"], float(delivered))
    return {**field_values(fact, payer.data, float(amount)), "limit_reason": reason,
            **({"received": float(delivered if delivered is not None else -amount * (1 - rate))} if rate > 0 else {})}, receipt, amount


POOLS = {"省库": "省库库银", "中饱": "C_中饱"}


def credit_store(target: Entity, taels: float) -> Item:
    dest = RegionFiscal.read(target)
    return dest.with_store(省库库银=dest.st.省库库银 + taels / WAN).changes(target)


def affair_region(value: object) -> str:
    """A cross-region list describes a front, not a single place of delivery."""
    return value if isinstance(value, str) else ""


def transfer_destination(target: Entity, projected: dict[tuple[str, str], Item]) -> str:
    if target.kind == "affair":
        return affair_region(projected.get(("affair", target.key), {}).get("data", target.data).get("region"))
    if target.kind == "region":
        return target.key
    if target.kind == "account":
        return CAPITAL_REGION
    return target.data.get("station_region") or ""


def transfer_credit(target: Entity, taels: float) -> Item:
    if target.kind == "affair":
        return {}
    if target.kind == "region":
        return credit_store(target, taels)
    if target.kind in ("account", "person"):
        return {"taels": target.data.get("taels", 0) + taels}
    return {"arrears": remaining_arrears(target.data.get("arrears", 0), taels)}


def region_transfer(
    payer: Entity, detail: Item, projected: dict[tuple[str, str], Item],
    known: Callable[[str, str], Entity], record: Callable[..., None],
) -> None:
    changes = detail["changes"]
    req = changes.pop("fund_transfer")
    ref = req["target"]
    target = known(ref["entity_type"], ref["entity"])
    fiscal = changes.get("fiscal", payer.data.get("fiscal", {}))
    if SETTLEMENT not in fiscal or not remitting_region({**payer.data, **changes}):
        fail("region.fund_transfer", payer.key, "大明控制且有省库的地区", "核对出款省。")
    if not (target.kind == "affair" or (target.kind == "account" and target.key == "国库")
            or (target.kind == "region" and remitting_region(target.data) and SETTLEMENT in target.data.get("fiscal", {}))
            or (target.kind == "army" and payable_army(target.data))):
        fail("region.fund_transfer.target", ref, "代管事务、国库、大明控制且有省库的地区或可领饷的明军", "核对收方。")
    row = RegionFiscal.model_validate(fiscal[SETTLEMENT])
    pool = POOLS[req["source"]]
    balance = Decimal(str(max(0.0, getattr(row.st, pool)))) * WAN
    amount = Decimal(str(req["amount_wan"])) * WAN
    detail["limit_reason"] = None
    if amount > balance:
        amount = balance
        detail["limit_reason"] = "balance"
    pair = target.kind, target.key
    if pair not in projected:
        projected[pair] = {**target.snapshot(), "data": dict(target.data)}
    if target.kind == "army":
        due = arrears_taels(projected[pair])
        if amount > due:
            amount = due
            detail["limit_reason"] = "obligation"
        projected[pair]["arrears_taels"] = due - amount
    detail["actual"]["fund_transfer"] = {**req, "amount_wan": float(amount / WAN)}
    changes.update(row.with_store(**{pool: float((balance - amount) / WAN)}).changes(payer))
    record(payer, "changed", detail, changes)
    flow = {"nominal": req["amount_wan"] * WAN, "actual": float(amount), "source": payer.key, "pool": req["source"],
            "purpose": "补欠" if target.kind == "army" else "专项"}
    send(target, receipt_detail(flow, detail), projected, record)


def parcel(target: Entity | EntityView, receipt: Item, location: str, journey: Item) -> Entity:
    return Entity("transfer", "", "", {
        "location": location, "controlled_by": MING, "transit_to": "", **journey,
        "target_id": str(target.id), "receipt": receipt, "taels": receipt["actual"],
    })


def arrived(target: Entity, destination: str) -> Item:
    return {"location": destination, "transit_to": "", **({} if target.kind == "affair" else {"taels": 0})}


def send(target: Entity, receipt: Item, projected: dict[tuple[str, str], Item],
         record: Callable[..., None], changes: Item | None = None) -> None:
    regional = "pool" in receipt
    origin = receipt["source"] if regional else CAPITAL_REGION
    destination = transfer_destination(target, projected) or origin
    if target.kind == "affair":
        receipt["affair_id"] = str(target.id)
    if receipt["actual"] > 0:
        journey = silver_journey(origin, destination, projected) if regional or target.kind == "affair" else None
        cargo = parcel(target, receipt, origin, journey or {})
        if journey:
            record(cargo, "departed", {"destination": destination, **journey})
            return
        record(cargo, "arrived", {"destination": destination}, arrived(target, destination))
        receipt = {**receipt, "transfer_id": str(cargo.id)}
        if target.kind == "affair":
            index_parcel(cargo.snapshot(), projected.get(("affair", target.key)), projected.get(("region", destination)))
    receive(target, receipt, transfer_credit(target, receipt["actual"]) if changes is None else changes, record)


def receive(target: Entity, receipt: Item, changes: Item, record: Callable[..., None]) -> None:
    if target.kind == "region" and SETTLEMENT in target.data.get("fiscal", {}):
        fiscal = RegionFiscal.read(target)
        paid = receipt["actual"] if receipt["purpose"] == "官俸" else 0
        if paid:
            fiscal = fiscal.with_store(官俸欠=remaining_arrears(fiscal.st.官俸欠, paid))
            changes.update(fiscal.changes(target))
        receipt.update(salary_paid_taels=paid, salary_arrears_after_taels=fiscal.st.官俸欠 * WAN)
    record(target, "received", receipt, changes)


def receipt_detail(flow: Item, detail: Item) -> Item:
    return {**flow, "limit_reason": detail["limit_reason"], "affair_id": detail.get("affair_id"), "audience": "world"}


def record_receipts(
    fact: Fact,
    payment: tuple[Item, Item, Decimal],
    projected: dict[tuple[str, str], Item],
    known: Callable[..., Entity],
    record: Callable[..., None],
) -> None:
    detail, changes, debit = payment
    change = fact.changes[0]
    if not change.counterpart or change.field == "forgiven_taels":
        return
    amount = detail["actual"]["taels"]
    recipient = known(change.counterpart.entity_type, change.counterpart.entity)
    received = detail.get("received", -amount)
    if fact.affair and (surplus := detail.get("surplus")):
        send(known("affair", fact.affair), receipt_detail({
            "nominal": surplus, "actual": surplus, "source": fact.entity, "purpose": "余银",
        }, detail), projected, record)
        amount = -received
    if recipient.kind in ("account", "person"):
        changes.update(transfer_credit(recipient, received))
    if change.purpose == "借支":
        changes[DEBT_PREFIX + fact.entity] = float(debt_balance(recipient, fact.entity) + Decimal(str(received)))
    receipt = receipt_detail({
        "nominal": -change.value,
        "actual": received,
        **({"loss": -amount - received} if -amount > received else {}),
        "source": fact.entity,
        "purpose": change.purpose,
        **({"changes": changes} if change.purpose == "借支" else {}),
    }, detail)
    if fact.entity_type == "affair":
        distribute(projected["affair", fact.entity], -debit, recipient, known, record)
    if fact.entity_type == "affair" or is_loan(change):
        receive(recipient, receipt, changes, record)
    else:
        send(recipient, receipt, projected, record, changes)
    if recipient.kind == "fiscal" and "region" in recipient.data:
        region = known("region", recipient.data["region"])
        # Silver a decree pays a grant travels the same road as the monthly payment.
        losses, store = grant_delivery(region, received / WAN, ministry_loss("jingyun", known(fact.entity_type, fact.entity).data, projected))
        record(region, "received", {**receipt, **losses, "actual": received - sum(losses.values()) * WAN}, store)
    elif recipient.kind == "fiscal" and "to_account" in recipient.data:
        fund = known("account", recipient.data["to_account"])
        record(fund, "received", receipt, transfer_credit(fund, received))


@dataclass(frozen=True)
class Payment:
    target: Entity | EntityView
    date: Item
    due: float
    prior: float
    remaining: float
    payable: float
    loss: float

    @classmethod
    def prepare(cls, target: Entity | EntityView, account: str, existing: dict[tuple[str, str], Item]) -> "Payment":
        date = existing["calendar", "world"]["data"]
        policy = active_policy(target.data, date)
        due = obligation((target.kind, target.key), existing, policy)
        prior = current_paid(target.data, date)
        payer = existing.get(("account", account), {}).get("data", {})
        loss = central_loss("jingyun", existing) if _via_jingyun(payer, target.kind, target.data) else 0.0
        return cls(target, date, due, prior, max(0, due - prior), max(0, due * (1 - policy.defer) - prior), loss)

    def flow(self, account: str, category: str, available: float) -> tuple[Item, float]:
        paid = min(self.payable, max(0.0, available))
        net = paid * (1 - self.loss)
        unpaid = self.remaining - net
        detail: Item = {
            "date": self.date, "category": category, "recipient": self.target.key, "account": account,
            "due": self.due, "prior_paid": self.prior, "paid": paid, "unpaid": unpaid,
            "limit_reason": "balance" if paid < self.payable else "policy" if self.payable < self.remaining else None,
            "unit": "万两",
        }
        if paid > net:
            detail["loss"] = paid - net
        return detail, net

    def settle(self, account: str, category: str, available: float) -> tuple[Item, Item]:
        detail, net = self.flow(account, category, available)
        return detail, _payment_credit(self.target.data, self.date, detail["unpaid"], self.prior + net)

    def pay(self, account: Entity | EntityView, category: str, record: Callable[..., None]) -> Item:
        target = self.target
        detail, received = self.settle(account.key, category, account.data["taels"] / WAN)
        grant = {"affair_id": str(target.id)} if target.kind == "affair" else {}
        detail.update(grant)
        record(account, "monthly_payment", detail, {"taels": max(0, account.data["taels"] - detail["paid"] * WAN)})
        record(target, "monthly_payment", detail, received)
        if grant and detail["paid"]:
            location = affair_region(target.data.get("region")) or CAPITAL_REGION
            cargo = parcel(target, {"actual": detail["paid"] * WAN, "source": detail["account"],
                                    "purpose": "按月专款", **grant}, location, {})
            record(cargo, "arrived", {"date": detail["date"], "destination": location, **grant})
        return detail


def _payment_credit(data: Item, date: Item, unpaid: float, amount: float) -> Item:
    received: Item = {"arrears": data.get("arrears", 0) + unpaid}
    # A decree can already have paid the new month before the old one closes.
    credited = data.get("month_paid", {}).get("date")
    if not credited or (credited["year"], credited["month"]) <= (date["year"], date["month"]):
        received["month_paid"] = {"date": date, "amount": amount}
    return received
