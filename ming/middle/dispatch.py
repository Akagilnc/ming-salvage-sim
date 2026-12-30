"""Prepare a declaration's aggregates and events for Court.land."""

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import cast
from uuid import UUID

from sqlalchemy import case, func, select

from ming.ledger import Entity, Item, Ledger
from ming.ledger import ENTITY_COLUMNS as E, FACT_COLUMNS as F, ENTITY_ROWS
from ming.middle.declaration import (
    Declaration,
    DecreeEvent,
    EntityRef,
    Fact,
    NightDeclaration,
    Unhandled,
    changed_entities,
)
from ming.middle.night import NightView
from ming.middle.rules import check_chief, check_journey, fail, field_values, money_amounts, owned, require_reference
from ming.middle.fiscal import WAN, expense_rate, monthly_payment, obligation, paid_in
from ming.middle.appointments import APPOINTMENT_ROLES, OFFICE_ROWS, cabinet_members, cabinet_office, incumbency_record, missing_seats
from ming.middle.travel import journey_distances, journey_route, move_person


@dataclass
class Translation:
    """Output-function return value: the declaration and its native working objects."""
    snapshot: Item
    unhandled: bool
    owner: Entity
    targets: dict[tuple[str, str], Entity]
    words: str
    date: Item
    owner_events: list[tuple[str, Item, Item | None]]


HANDLER_ACTION = "密令须声明唯一承办人，用人物目录正名或所列别名；照整夜戏文记录领旨去办者，重交整份。"
DELIBERATOR_ACTION = "明旨须点定一名负责议处的外廷官员，用人物目录正名或所列别名，重交整份。"
ENDORSER_ACTION = "参照 expected 的正名清单或用 read_records 查 person 核对 endorser，重交整份。"


def check_decree_links(out: Declaration, count: int) -> None:
    if isinstance(out, NightDeclaration):
        count = len(out.decrees)
        for i, decree in enumerate(out.decrees):
            if decree.secret and decree.handler is None:
                fail(f"decrees[{i}].handler", None, owned("person", {}), HANDLER_ACTION)
            if not decree.secret and decree.deliberator is None:
                fail(f"decrees[{i}].deliberator", None, owned("person", {}), DELIBERATOR_ACTION)
            for j, endorsement in enumerate(decree.endorsements):
                if endorsement.form == "御笔手敕" and endorsement.endorser != "御笔":
                    fail(f"decrees[{i}].endorsements[{j}].endorser", endorsement.endorser, ["御笔"], ENDORSER_ACTION)
    for label, items in (("facts", out.facts), ("decree_events", out.decree_events)):
        for i, item in enumerate(items):
            ref = item.decree
            path = f"{label}[{i}].decree"
            if (ref is None and (isinstance(item, DecreeEvent) or item.discovered)) or (ref is not None and not 0 <= ref < count):
                fail(path, ref, f"0 到 {count - 1} 的旨意编号" if count else "没有旨意可归", "办本件时省略编号；转译整夜时填所属旨意在本份 decrees 里的下标。")


def check_decrees(ledger: Ledger, out: Declaration | Unhandled, origin: UUID | NightView) -> str:
    turns = origin.turns if isinstance(origin, NightView) else ()
    if isinstance(out, NightDeclaration) and out.decrees:
        turn_ids = {turn.id for turn in turns}
        for i, decree in enumerate(out.decrees):
            if decree.secret and decree.handler is not None:
                decree.handler = require_reference(ledger, ("person", decree.handler), f"decrees[{i}].handler", HANDLER_ACTION, out.facts)
            elif not decree.secret and decree.deliberator is not None:
                decree.deliberator = require_reference(
                    ledger, ("person", decree.deliberator), f"decrees[{i}].deliberator", DELIBERATOR_ACTION, out.facts,
                )
            if decree.turn > len(turns):
                fail(
                    f"decrees[{i}].turn",
                    decree.turn,
                    list(range(1, len(turns) + 1)),
                    "turn 改成 expected 里的本夜轮次，重交整份。",
                )
            for j, endorsement in enumerate(decree.endorsements):
                if endorsement.source_chat_turn_id not in turn_ids:
                    fail(
                        f"decrees[{i}].endorsements[{j}].source_chat_turn_id",
                        endorsement.source_chat_turn_id,
                        sorted(turn_ids),
                        "source_chat_turn_id 改成 expected 里的本夜轮次 id，重交整份。",
                    )
                if endorsement.form != "御笔手敕":
                    endorsement.endorser = require_reference(ledger, ("person", endorsement.endorser),
                                                             f"decrees[{i}].endorsements[{j}].endorser", ENDORSER_ACTION, out.facts)
    return "\n".join(turn.emperor_words for turn in turns)


def find_entity(ledger: Ledger, kind: str, key: str) -> Entity | None:
    rows = ledger.entities(kind=kind, key=key, query=ENTITY_ROWS.with_only_columns(E.id))
    return ledger.get(rows[0]["id"]) if rows else None


def prepare(
    ledger: Ledger, result: Declaration | Unhandled, origin: UUID | NightView, decrees: Sequence[Item] = (), item: UUID | None = None,
) -> Translation:
    """The caller's decrees are the ones the declaration numbers; a night numbers its own."""
    owner = ledger.get(origin.id if isinstance(origin, NightView) else origin)
    existing = {(owner.kind, owner.key): owner.snapshot()}
    fact_origin: Item = {}
    work = Translation(
        # First: it writes the full names of the people a decree names into what the snapshot keeps.
        words=check_decrees(ledger, result, origin),
        snapshot=result.model_dump(mode="json"),
        unhandled=isinstance(result, Unhandled), owner=owner, targets={(owner.kind, owner.key): owner},
        owner_events=[],
        date=owner.data if owner.kind == "calendar" else ledger.entities(kind="calendar", key="world")[0]["data"],
    )
    existing["calendar", "world"] = {"data": work.date}

    def known(kind: str, key: str, entity_id: UUID | None = None) -> Entity:
        pair = kind, key
        if pair not in work.targets:
            target = ledger.get(entity_id) if entity_id is not None else find_entity(ledger, kind, key)
            if target is None:
                data: Item = {}
                if kind == "incumbency" and isinstance(result, Declaration):
                    # A report or payment may load the seat before its first appointment or local rule.
                    i, first = next((i, f) for i, f in enumerate(result.facts) if (f.entity_type, f.entity) == pair)
                    if not any(change.field == "multiple" or change.value for change in first.changes):
                        fail(f"facts[{i}].entity", key, {"status": "vacant"},
                             "此处尚无在任记录。首次须有正任、暂署或单地定额，纯记事请指向已有实体，重交整份。")
                    data = incumbency_record(key, [])[1]
                target = Entity(*pair, "", data)
            work.targets[pair] = target
            existing[pair] = target.snapshot()
        return work.targets[pair]

    def record(
        entity: Entity,
        kind: str,
        detail: dict[str, object],
        changes: dict[str, object] | None = None,
    ) -> None:
        detail = {"origin_ref": str(decrees[0]["id"] if item and decrees else item or owner.id),
                  **({"item_id": str(item)} if item else {}), "date": work.date, **fact_origin, **detail}
        # The intervening declaration commit must see a clean owner aggregate.
        if entity is owner:
            work.owner_events.append((kind, detail, changes))
            return
        entity.record(kind, work.words, detail, changes)
        work.targets[(entity.kind, entity.key)] = entity
        existing[(entity.kind, entity.key)] = entity.snapshot()

    def change_seat(row: Item, changes: Item, association: Item) -> None:
        seat = known("incumbency", row["key"], row["id"])
        displace(seat, changes, known, record, association)
        record(seat, "changed", {**association, "changes": changes}, changes)

    def update_chief(fact: Fact, index: int, before: Item, association: Item) -> None:
        after = existing[fact.entity_type, fact.entity]["data"]
        appointment = fact.entity_type == "incumbency" and after["office"] == "内阁首辅"
        if appointment:
            if not any(c.value for c in fact.changes):
                return
        elif fact.entity_type == "office":
            if cabinet_office(fact.entity, before) == cabinet_office(fact.entity, after):
                return
        else:
            if before == after:
                return
            office = office_rules(ledger, existing, after["office"])
            if not cabinet_office(after["office"], office):
                return
        chief_key, eligible = appointment_context(ledger, existing)
        if appointment:
            check_chief(fact, index, eligible)
            return
        if chief_key is None:
            return
        chief = existing["incumbency", chief_key]
        changes: Item = {role: [] for role in APPOINTMENT_ROLES
                         if chief["data"][role] and chief["data"][role][0] not in eligible}
        if changes:
            change_seat(chief, changes, association)

    decrees = [*(decree.snapshot() for decree in record_decrees(work, known, record)), *decrees]
    if isinstance(result, Declaration):
        entries = list(landing_facts(result.facts))
        values, projected = calculated_values(ledger, result, entries, existing, known)
        regions = journey_distances(ledger, result.facts, existing)
        for i, payment, fact in entries:
            entity = known(fact.entity_type, fact.entity)
            association = (
                {"affair_id": str(entity.id)} if payment and entity.kind == "affair"
                else {"affair_id": str(known("affair", fact.affair).id)} if fact.affair is not None
                else {}
            )
            detail, receipt = money_amounts(fact, entity, projected) if payment else (values[i][0], {})
            detail.update(association)
            fact_origin = {
                "discovered": fact.discovered,
                **({"origin_ref": str(decrees[fact.decree]["id"])} if fact.decree is not None else {}),
            }
            if entity.kind == "person":
                move_person(entity, detail["changes"], check_journey(
                    journey_route(existing, regions, entity.data, detail["nominal"]), fact, f"facts[{i}]", entity, detail["nominal"],
                ), record, work.date)
            association["text"] = fact.text
            appointment = entity.kind == "incumbency" and not detail["changes"].keys().isdisjoint(APPOINTMENT_ROLES)
            if appointment:
                displace(entity, detail["changes"], known, record, association)
            before = entity.data
            record(entity, "changed", detail, detail["changes"])
            if appointment or (entity.kind == "office" and "department" in detail["changes"]):
                update_chief(fact, i, before, association)
            if payment:
                record_receipts(fact, detail, receipt, known, record)
                continue
            for row in values[i][1]:
                change_seat(row, {"multiple": detail["changes"]["multiple"]}, association)
        fact_origin = {}
        register_funding(ledger, result.facts, known, record)
        if owner.kind == "calendar":
            pay_first_month(ledger, result.facts, existing, known, record)
        for event in result.decree_events:
            entity = known("decree", *(decrees[cast(int, event.decree)][field] for field in ("key", "id")))
            fact_origin = {"origin_ref": str(entity.id)}
            record(entity, event.kind, {"text": event.text})
        fact_origin = {}
    for report in work.snapshot.get("reports", ()):
        record(known(report["entity_type"], report["entity"]), "reported", report)
    return work


# Per fact: its own field changes and any local rules superseded by it.
type FactValues = dict[int, tuple[Item, list[Item]]]


def calculated_values(
    ledger: Ledger, result: Declaration, entries: list[tuple[int, bool, Fact]], existing: dict[tuple[str, str], Item],
    known: Callable[[str, str], Entity],
) -> tuple[FactValues, dict[tuple[str, str], Item]]:
    """Local arithmetic only; the handoff contains aggregates, not these intermediates."""
    expenses: set[str] = set()
    rates: set[str] = set()
    remittances: set[str] = set()
    for report in (r for r in result.reports if r.entity_type == "incumbency"):
        known("incumbency", report.entity)
    for _, payment, fact in entries:
        entity = known(fact.entity_type, fact.entity)
        if payment:
            if entity.kind == "affair":
                remittances.add(entity.key)
            change = fact.changes[0]
            if change.counterpart is not None:
                recipient = known(change.counterpart.entity_type, change.counterpart.entity)
                if recipient.kind == "fiscal" and change.purpose == "当月饷":
                    expenses.add(recipient.key)
                if entity.kind == "account" and entity.key == "国库" and recipient.kind == "army":
                    rates.update(("central_jingyun_sink_rate", "central_jingyun_sink_loss_rate", "central_jingyun_human_loss_rate"))
    rates.update(expense_rate(key) for key in expenses if key != "建筑维护_base")
    rates -= {key for kind, key in existing if kind == "fiscal"}
    if rates:
        for row in ledger.entities(kind="fiscal", query=ENTITY_ROWS.where(E.key.in_(rates))):
            existing[row["kind"], row["key"]] = row
    if "建筑维护_base" in expenses:
        for row in ledger.entities(kind="building"):
            existing.setdefault((row["kind"], row["key"]), row)
    projected = {pair: {**row, "data": dict(row["data"])} for pair, row in existing.items()}
    if remittances:
        affair_funds(ledger, remittances, projected, entries)
    return project_facts(ledger, result, entries, projected), projected


def project_facts(
    ledger: Ledger, result: Declaration, entries: list[tuple[int, bool, Fact]], projected: dict[tuple[str, str], Item],
) -> FactValues:
    """Apply facts in declaration order; every seat reference meets the office rules in force at that point."""
    values: FactValues = {}
    seats = reformed_seats(ledger, result.facts, projected)
    for i, payment, fact in entries:
        if payment:
            target = fact.changes[0].counterpart
            if target is not None and target.entity_type == "incumbency":
                j = next(j for j, c in enumerate(result.facts[i].changes) if c is fact.changes[0])
                seat = projected["incumbency", target.entity]["data"]
                check_seat(office_rules(ledger, projected, seat["office"]), seat, {}, f"facts[{i}].changes[{j}].counterpart")
            continue
        data = projected[fact.entity_type, fact.entity]["data"]
        detail = field_values(fact, data, None)
        data.update(detail["changes"])
        overridden: list[Item] = []
        if fact.entity_type == "incumbency":
            check_seat(office_rules(ledger, projected, data["office"]), data, detail["nominal"], f"facts[{i}]")
        elif fact.entity_type == "office" and data["external"] and "multiple" in detail["changes"]:
            for row in seats:
                seat = row["data"]
                if seat["office"] == fact.entity and "multiple" in seat and seat["multiple"] != data["multiple"]:
                    seat["multiple"] = data["multiple"]
                    overridden.append(row)
        values[i] = detail, overridden
    for i, report in enumerate(result.reports):
        if report.entity_type == "incumbency":
            seat = projected["incumbency", report.entity]["data"]
            check_seat(office_rules(ledger, projected, seat["office"]), seat, {}, f"reports[{i}]")
    # At settlement only occupied roles of reformed offices matter.
    for row in seats:
        seat = row["data"]
        if occupied := {role: seat[role] for role in APPOINTMENT_ROLES if seat[role]}:
            check_seat(office_rules(ledger, projected, seat["office"]), seat, occupied, f"incumbency{row['key']}", settlement=True)
    return values


SEAT_TERRITORY = "外官用属地加官名，京官只写官名。京外互改时，改制前只用空名单腾空将失效的原席（京改外为京席，外改京为各属地席），改制后再迁入新席或任命新人。"
SEAT_CAPACITY = "只改员额（一员／多员）时，先改制，再在同单明确留谁。"
SEAT_INTENT = "照皇帝原意交代旧任去留和属地；原意未定则原样保留冲突，不得擅免、擅迁。"
SEAT_RETRY = SEAT_INTENT + "重交整份，不得删去改制或只记文字。"


def office_rules(ledger: Ledger, rows: dict[tuple[str, str], Item], title: str) -> Item:
    """Read the office at the caller's current step, falling back to the ledger."""
    row = rows.get(("office", title)) or ledger.entities(kind="office", key=title, query=OFFICE_ROWS)[0]
    return row["data"]


def check_seat(office: Item, seat: Item, roles: Item, path: str, *, settlement: bool = False) -> None:
    """Compare a seat with its office's current rules directly at each reference."""
    external = bool(office.get("external"))
    if bool(seat["territory"]) != external:
        fail(path + ".entity", {"office": seat["office"], "territory": seat["territory"], **roles},
             {"territory": "required" if external else ""},
             SEAT_TERRITORY + SEAT_RETRY)
    if not seat.get("multiple", office.get("multiple")):
        for j, (role, holders) in enumerate(roles.items()):
            if role in APPOINTMENT_ROLES and len(holders) > 1:
                field = f"{path}.{role}" if settlement else f"{path}.changes[{j}].value"
                fail(field, holders, {"maxItems": 1}, "一员只能任一人。" + SEAT_CAPACITY + SEAT_RETRY)


def reformed_seats(ledger: Ledger, facts: list[Fact], projected: dict[tuple[str, str], Item]) -> list[Item]:
    """Local rules already have a projected seat. Only office reforms reach unmentioned seats."""
    offices = changed_entities(facts, "office", "multiple", "external") - {"内阁首辅"}
    local = changed_entities(facts, "incumbency", "multiple")
    if not offices:
        return [projected["incumbency", key] for key in local]
    seats = [row for (kind, key), row in projected.items()
             if kind == "incumbency" and (key in local or row["data"]["office"] in offices)]
    seats.extend(ledger.entities(kind="incumbency", query=missing_seats(offices, (row["key"] for row in seats))))
    return seats


def affair_funds(
    ledger: Ledger, remittances: set[str], projected: dict[tuple[str, str], Item], entries: list[tuple[int, bool, Fact]],
) -> None:
    """Only the affair side: one-off and monthly receipts less actual distributions, in taels."""
    for key in remittances:
        projected["affair", key]["funds"] = Decimal(0)
    existing = remittances.difference(f.entity for _, _, f in entries if f.create and f.entity_type == "affair")
    if not existing:
        return
    prior = {projected["affair", key]["id"]: key for key in existing}
    amount = case(
        (F.kind == "received", F.detail["actual"].as_float()),
        (F.kind == "monthly_payment", F.detail["paid"].as_float()),
        else_=F.detail["actual"]["taels"].as_float(),
    )
    # SQLite SUM switches to binary floats for fractional amounts. Stream only
    # the involved cash columns, keeping one running decimal balance per affair.
    for row in ledger.scan(select(F.entity_id, F.kind, amount.label("amount")).where(
        F.entity_id.in_(prior), F.kind.in_(("received", "monthly_payment", "changed")),
    )):
        if row["amount"] is not None:
            unit = WAN if row["kind"] == "monthly_payment" else 1
            projected["affair", prior[row["entity_id"]]]["funds"] += Decimal(str(row["amount"])) * unit


def funding_recipient(name: str) -> Item:
    return EntityRef(entity_type="affair", entity=name).model_dump()


def register_funding(
    ledger: Ledger,
    facts: list[Fact],
    known: Callable[[str, str], Entity],
    record: Callable[..., None],
) -> None:
    """Keep a funded affair in its source account's order, retaining explicit order."""
    grants = {name: known("affair", name).data["monthly_funding"]["account"]
              for name in changed_entities(facts, "affair", "monthly_funding")}
    if not grants:
        return
    orders = func.json_each(E.data["payment_order"]).table_valued("value", "type")
    order_value = case((orders.c.type == "object", orders.c.value), else_="{}")
    accounts = set(grants.values())
    for row in ledger.entities(kind="account", query=ENTITY_ROWS.with_only_columns(E.key).where(
        select(orders.c.value).where(func.json_extract(order_value, "$.entity_type") == "affair",
                                    func.json_extract(order_value, "$.entity").in_(grants)).exists(),
    )):
        accounts.add(row["key"])
    for key in sorted(accounts):
        account = known("account", key)
        for name, source in grants.items():
            order: list[str | Item] = account.data.get("payment_order", [])
            position = next((i for i, item in enumerate(order) if isinstance(item, dict)
                             and item["entity_type"] == "affair" and item["entity"] == name), None)
            if account.key == source and position is None:
                updated = [*order, funding_recipient(name)]
            elif account.key != source and position is not None:
                updated = order.copy()
                updated.pop(position)
            else:
                continue
            record(account, "payment_order", {"recipient": name}, {"payment_order": updated})


def pay_first_month(
    ledger: Ledger, facts: list[Fact], existing: dict[tuple[str, str], Item],
    known: Callable[[str, str], Entity], record: Callable[..., None],
) -> None:
    """A fund an item starts, or starts again, is paid as it lands, for the month it lands in; the settlement pays the rest.
    Several are paid in the order their account now pays in."""
    funds = sorted(
        (known("affair", name) for name in changed_entities(facts, "affair", "monthly_funding")),
        key=lambda f: known("account", f.data["monthly_funding"]["account"]).data["payment_order"].index(funding_recipient(f.key)),
    )
    if not funds:
        return
    # As the ledger stood before this item: one still running is left to the month's own settlement.
    before = {row["id"]: row for row in ledger.entities(entity_id=[f.id for f in funds])}
    for affair in funds:
        pair, stood = ("affair", affair.key), before.get(affair.id)
        if paid_in(affair.data, existing["calendar", "world"]["data"]) or (
                stood and "monthly_funding" in stood["data"] and obligation(pair, {**existing, pair: stood})):
            continue
        account = known("account", affair.data["monthly_funding"]["account"])
        detail, spent, received = monthly_payment(affair, account, affair.key, existing)
        if detail["due"]:
            record(account, "monthly_payment", detail, spent)
            record(affair, "monthly_payment", detail, received)


def landing_facts(facts: list[Fact]) -> Iterator[tuple[int, bool, Fact]]:
    """Keep ordinary fields together and process each payment in declaration order."""
    for i, fact in enumerate(facts):
        fields = [c for c in fact.changes if c.field != "taels"]
        if len(fields) == len(fact.changes):
            yield i, False, fact
            continue
        if fields:
            yield i, False, fact.model_copy(update={"changes": fields})
        for change in fact.changes:
            if change.field == "taels":
                yield i, True, fact.model_copy(update={"changes": [change]})


def record_decrees(
    work: Translation,
    known: Callable[[str, str], Entity],
    record: Callable[..., None],
) -> list[Entity]:
    decrees: list[Entity] = []
    for decree in work.snapshot.get("decrees", ()):
        data = {**decree, "night_id": str(work.owner.id)}
        entity = Entity("decree", "", "", data)
        record(entity, "decreed", data)
        decrees.append(entity)
        for endorsement in decree["endorsements"]:
            if endorsement["endorser"] != "御笔":
                record(known("person", endorsement["endorser"]), "endorsed", {
                    "decree_id": str(entity.id), **endorsement,
                })
        for person in decree["people"]:
            record(known("person", person), "decreed", {"decree_id": str(entity.id)})
    return decrees


def record_receipts(
    fact: Fact,
    detail: Item,
    changes: Item,
    known: Callable[[str, str], Entity],
    record: Callable[..., None],
) -> None:
    change = fact.changes[0]
    if not change.counterpart:
        return
    amount = detail["actual"]["taels"]
    recipient = known(change.counterpart.entity_type, change.counterpart.entity)
    if recipient.kind in ("account", "person"):
        changes["taels"] = recipient.data.get("taels", 0) - amount
    received = detail.get("received", -amount)
    record(recipient, "received", {
        "nominal": -change.value,
        "actual": received,
        **({"loss": -amount - received} if -amount > received else {}),
        "source": fact.entity,
        "purpose": change.purpose,
        "limit_reason": detail["limit_reason"],
        "affair_id": detail.get("affair_id"),
        "audience": "world",
    }, changes)


def appointment_context(ledger: Ledger, existing: dict[tuple[str, str], Item]) -> tuple[str | None, set[str]]:
    """Fill in missing cabinet rows without overwriting changes already applied."""
    offices = {key: row["data"] for (kind, key), row in existing.items() if kind == "office"}
    cabinet = {key for key, data in offices.items() if cabinet_office(key, data)}
    for row in ledger.entities(kind="office", query=OFFICE_ROWS.where(
        cabinet_office(E.key, {"department": E.data["department"].as_string()}), E.key.not_in(offices.keys()),
    )):
        existing["office", row["key"]] = row
        cabinet.add(row["key"])
    seats = missing_seats(cabinet | {"内阁首辅"}, (key for kind, key in existing if kind == "incumbency"))
    for row in ledger.entities(kind="incumbency", query=seats):
        existing["incumbency", row["key"]] = row
    chief = next((key for (kind, key), row in existing.items()
                  if kind == "incumbency" and row["data"]["office"] == "内阁首辅"), None)
    return chief, cabinet_members(existing, cabinet)


# Night facts and month items share this rule, not a second dispatch path.
def displace(
    appointment: Entity,
    changes: Item,
    known: Callable[[str, str], Entity],
    record: Callable[[Entity, str, Item, Item], None],
    association: Item,
) -> None:
    for field in APPOINTMENT_ROLES:
        if field not in changes:
            continue
        previous = appointment.data[field]
        holders = changes[field]
        for person in dict.fromkeys([*previous, *holders]):
            if (person in previous) != (person in holders):
                record(known("person", person), "appointed" if person in holders else "displaced", {
                    "incumbency_id": str(appointment.id),
                    "office": appointment.data["office"],
                    "territory": appointment.data["territory"],
                    field: holders,
                    "role": field,
                    **association,
                }, {})
