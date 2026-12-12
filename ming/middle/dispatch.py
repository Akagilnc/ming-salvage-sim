"""Land a whole declaration, query rows and events in the same transaction."""

from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import cast

from sqlalchemy import case, func, select

from ming.ledger import Entity, Item, Ledger
from ming.ledger import ENTITY_COLUMNS as E, FACT_COLUMNS as F, ENTITY_ROWS, FACT_ROWS
from ming.middle.declaration import (
    Declaration,
    DecreeEvent,
    EntityRef,
    Fact,
    LandingMode,
    NightDeclaration,
    Unhandled,
)
from ming.middle.reading import LandingSource
from ming.middle.rules import check_chief, check_journey, fail, field_values, money_amounts, name_expected, owned
from ming.middle.fiscal import WAN, current_paid, expense_rate, has_obligation
from ming.middle.appointments import APPOINTMENT_ROLES, OFFICE_ROWS, SEAT_ROWS, References, cabinet_members, cabinet_office
from ming.middle.travel import journey_distances, move_person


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
ENDORSER_ACTION = "参照 expected 的正名清单或用 read_records 查 person 核对 endorser，重交整份。"


def check_decree_links(out: Declaration, count: int) -> None:
    if isinstance(out, NightDeclaration):
        count = len(out.decrees)
        for i, decree in enumerate(out.decrees):
            if decree.secret and decree.handler is None:
                fail(f"decrees[{i}].handler", None, owned("person", {}), HANDLER_ACTION)
            for j, endorsement in enumerate(decree.endorsements):
                if endorsement.form == "御笔手敕" and endorsement.endorser != "御笔":
                    fail(f"decrees[{i}].endorsements[{j}].endorser", endorsement.endorser, ["御笔"], ENDORSER_ACTION)
    for label, items in (("facts", out.facts), ("decree_events", out.decree_events)):
        for i, item in enumerate(items):
            ref = item.decree
            path = f"{label}[{i}].decree"
            if (ref is None and (isinstance(item, DecreeEvent) or item.discovered)) or (ref is not None and not 0 <= ref < count):
                fail(path, ref, "decrees 的零基下标", "使用所属旨意在 decrees 中的下标，重交整份。")


def check_decrees(ledger: Ledger, out: Declaration | Unhandled, owner: Entity, names: References) -> str:
    # One turn read supplies both validation IDs and the landing's emperor words.
    turns = ledger.facts(
        entity_id=owner.id,
        kind="turn", query=FACT_ROWS.with_only_columns(F.emperor_words, F.detail["id"].as_string().label("turn_id")),
    ) if owner.kind != "calendar" else ()
    if isinstance(out, NightDeclaration) and out.decrees:
        handlers = [d for d in out.decrees if d.secret]
        for decree, person in zip(handlers, names.resolve(("person", cast(str, d.handler)) for d in handlers)):
            decree.handler = person
        for i, decree in enumerate(out.decrees):
            if decree.secret and ("person", decree.handler) not in names.rows:
                fail(f"decrees[{i}].handler", decree.handler,
                     name_expected(names, "person", cast(str, decree.handler)), HANDLER_ACTION)
            if decree.turn > len(turns):
                fail(
                    f"decrees[{i}].turn",
                    decree.turn,
                    list(range(1, len(turns) + 1)),
                    "turn 改成 expected 里的本夜轮次，重交整份。",
                )
        check_endorsements(out, {row["turn_id"] for row in turns}, names)
    return "\n".join(row["emperor_words"] for row in turns)


def check_endorsements(
    out: NightDeclaration, turn_ids: set[str], names: References,
) -> None:
    signed = [e for d in out.decrees for e in d.endorsements if e.form != "御笔手敕"]
    for item, person in zip(signed, names.resolve(("person", e.endorser) for e in signed)):
        item.endorser = person
    for i, decree in enumerate(out.decrees):
        for j, endorsement in enumerate(decree.endorsements):
            path = f"decrees[{i}].endorsements[{j}]"
            if endorsement.source_chat_turn_id not in turn_ids:
                fail(
                    path + ".source_chat_turn_id",
                    endorsement.source_chat_turn_id,
                    sorted(turn_ids),
                    "source_chat_turn_id 改成 expected 里的本夜轮次 id，重交整份。",
                )
            if endorsement.form != "御笔手敕" and ("person", endorsement.endorser) not in names.rows:
                fail(path + ".endorser", endorsement.endorser,
                     name_expected(names, "person", endorsement.endorser), ENDORSER_ACTION)


def prepare(
    names: References, result: Declaration | Unhandled, owner: Entity, sources: Sequence[LandingSource],
    *, archived: Item | None = None,
) -> Translation:
    existing = {(owner.kind, owner.key): owner.snapshot()}
    fact_origin: Item = {}
    words = check_decrees(names.ledger, result, owner, names)
    work = Translation(
        snapshot=archived if archived is not None else result.model_dump(mode="json"),
        unhandled=isinstance(result, Unhandled), owner=owner, targets={(owner.kind, owner.key): owner},
        words=words, owner_events=[],
        date=owner.data if owner.kind == "calendar" else names.ledger.entities(kind="calendar", key="world")[0]["data"],
    )
    existing["calendar", "world"] = {"data": work.date}

    def known(kind: str, key: str) -> Entity:
        pair = kind, key
        if pair not in work.targets:
            if row := names.rows.get(pair):
                work.targets[pair] = names.ledger.get(row["id"])
            else:
                data: Item = {}
                if kind == "incumbency":
                    data = names.seats[key]
                work.targets[pair] = Entity(*pair, "", data)
            existing[pair] = work.targets[pair].snapshot()
        return work.targets[pair]

    def record(
        entity: Entity,
        kind: str,
        detail: dict[str, object],
        changes: dict[str, object] | None = None,
    ) -> None:
        detail = {"origin_ref": str(owner.id), "date": work.date, **fact_origin, **detail}
        # The intervening declaration commit must see a clean owner aggregate.
        if entity is owner:
            work.owner_events.append((kind, detail, changes))
            return
        entity.record(kind, words, detail, changes)
        work.targets[(entity.kind, entity.key)] = entity
        existing[(entity.kind, entity.key)] = entity.snapshot()

    def update_chief(fact: Fact, index: int, before: Item, association: Item) -> None:
        nonlocal chief_key, eligible
        after = existing[fact.entity_type, fact.entity]["data"]
        appointment = fact.entity_type == "incumbency" and after["office"] == "内阁首辅"
        if appointment:
            if not any(c.value for c in fact.changes):
                return
        elif fact.entity_type == "office":
            if cabinet_office(fact.entity, before) == cabinet_office(fact.entity, after):
                return
        else:
            office = "office", after["office"]
            if before == after or not cabinet_office(after["office"], (existing.get(office) or names.rows[office])["data"]):
                return
        if eligible is None:
            chief_key = appointment_context(names, existing, (f for j, _, f in entries if j > index))
        if eligible is None or not appointment:
            eligible = cabinet_members(existing)
        if appointment:
            check_chief(fact, index, eligible)
            return
        if chief_key is None:
            return
        chief = existing["incumbency", chief_key]
        changes: Item = {role: [] for role in APPOINTMENT_ROLES
                         if chief["data"][role] and chief["data"][role][0] not in eligible}
        if changes:
            names.resolve(("person", person) for role in changes for person in chief["data"][role])
            seat = known("incumbency", chief_key)
            displace(seat, changes, known, record, association)
            record(seat, "changed", {**association, "changes": changes}, changes)

    decrees = [(decree.id, decree.key) for decree in record_decrees(work, known, record)] + [
        (s.row["id"], s.row["key"]) for s in sources
    ]
    if isinstance(result, Declaration):
        entries = list(landing_facts(result.facts))
        values, projected = calculated_values(names, entries, existing, known)
        names.resolve(("person", person) for f in result.facts if f.entity_type == "incumbency"
                      for change in f.changes for person in existing["incumbency", f.entity]["data"][change.field])
        chief_key: str | None = None
        eligible: set[str] | None = None
        distances = journey_distances(names.ledger, result.facts, {key: row["data"] for (kind, key), row in existing.items() if kind == "person"})
        limits: dict[tuple[str, str, str], float] = {}
        for i, payment, fact in entries:
            entity = known(fact.entity_type, fact.entity)
            association = (
                {"affair_id": str(entity.id)} if payment and entity.kind == "affair"
                else {"affair_id": str(known("affair", fact.affair).id)} if fact.affair is not None
                else {}
            )
            detail = money_amounts(fact, entity, projected, limits) if payment else values[i]
            detail.update(association)
            fact_origin = {
                "discovered": fact.discovered,
                **({"origin_ref": str(decrees[fact.decree][0])} if fact.decree is not None else {}),
            }
            if entity.kind == "person":
                move_person(entity, detail["changes"], check_journey(distances, fact, f"facts[{i}]", entity), record, work.date)
            if entity.kind == "incumbency" and fact.changes:
                displace(entity, detail["changes"], known, record, {**association, "text": fact.text})
            before = entity.data
            record(entity, "changed", detail, detail["changes"])
            if (entity.kind == "incumbency" and fact.changes) or (entity.kind == "office" and "department" in detail["changes"]):
                update_chief(fact, i, before, {**association, "text": fact.text})
            if payment:
                record_receipts(fact, detail, work.date, known, record)
        fact_origin = {}
        register_funding(names, result.facts, known, record)
        for event in result.decree_events:
            entity = known("decree", decrees[cast(int, event.decree)][1])
            fact_origin = {"origin_ref": str(entity.id)}
            record(entity, event.kind, {"text": event.text})
        fact_origin = {}
    for source in sources:
        if source.mode is None:
            continue
        entity = known(source.row["kind"], source.row["key"])
        for kind, detail in decree_disposition(
            bool(source.prior), entity, source.mode, source.interim,
            not isinstance(result, Unhandled),
        ):
            record(entity, kind, detail)
    for report in work.snapshot.get("reports", ()):
        record(known(report["entity_type"], report["entity"]), "reported", report)
    return work


def dispatch(ledger: Ledger, work: Translation, monthly: LandingMode | None = None) -> None:
    for kind, detail, changes in work.owner_events:
        work.owner.record(kind, work.words, detail, changes)
    work.owner.record(
        "unhandled" if work.unhandled else (monthly or "translated"),
        work.words,
        {"origin_ref": str(work.owner.id), "date": work.date,
         "result": work.snapshot, "monthly": monthly},
    )
    ledger.commit(list(work.targets.values()))


def calculated_values(
    names: References, entries: list[tuple[int, bool, Fact]], existing: dict[tuple[str, str], Item],
    known: Callable[[str, str], Entity],
) -> tuple[dict[int, Item], dict[tuple[str, str], Item]]:
    """Local arithmetic only; the handoff contains aggregates, not these intermediates."""
    ledger = names.ledger
    expenses: set[str] = set()
    remittances: set[str] = set()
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
    rates = {expense_rate(key) for key in expenses if key != "建筑维护_base"} - {
        key for kind, key in existing if kind == "fiscal"
    }
    if rates:
        for row in ledger.entities(kind="fiscal", query=ENTITY_ROWS.where(E.key.in_(rates))):
            existing[row["kind"], row["key"]] = row
    if "建筑维护_base" in expenses:
        for row in ledger.entities(kind="building"):
            existing.setdefault((row["kind"], row["key"]), row)
    projected = {pair: {**row, "data": dict(row["data"])} for pair, row in existing.items()}
    if remittances:
        affair_funds(names, remittances, projected)
    values: dict[int, Item] = {}
    for i, payment, fact in entries:
        if not payment:
            data = projected[fact.entity_type, fact.entity]["data"]
            values[i] = field_values(fact, data, None)
            data.update(values[i]["changes"])
    return values, projected


def affair_funds(names: References, remittances: set[str], projected: dict[tuple[str, str], Item]) -> None:
    """Only the affair side: one-off and monthly receipts less actual distributions, in taels."""
    prior = {row["id"]: key for key in remittances if (row := names.rows.get(("affair", key)))}
    for key in remittances:
        projected["affair", key]["funds"] = 0
    if not prior:
        return
    amount = case(
        (F.kind == "received", F.detail["actual"].as_float()),
        (F.kind == "monthly_payment", F.detail["paid"].as_float() * WAN),
        else_=F.detail["actual"]["taels"].as_float(),
    )
    for row in names.ledger.facts(
        entity_id=list(prior), kind=("received", "monthly_payment", "changed"),
        query=select(F.entity_id, func.sum(amount).label("balance")).group_by(F.entity_id),
    ):
        projected["affair", prior[row["entity_id"]]]["funds"] = row["balance"] or 0


def funding_recipient(name: str) -> Item:
    return EntityRef(entity_type="affair", entity=name).model_dump()


def register_funding(
    names: References,
    facts: list[Fact],
    known: Callable[[str, str], Entity],
    record: Callable[..., None],
) -> None:
    """Keep a funded affair in its source account's order, retaining explicit order."""
    grants = {name: known("affair", name).data["monthly_funding"]["account"]
              for name in dict.fromkeys(f.entity for f in facts if f.entity_type == "affair"
                                       and any(c.field == "monthly_funding" for c in f.changes))}
    if not grants:
        return
    orders = func.json_each(E.data["payment_order"]).table_valued("value", "type")
    order_value = case((orders.c.type == "object", orders.c.value), else_="{}")
    accounts = set(names.resolve(("account", key) for key in grants.values()))
    for row in names.ledger.entities(kind="account", query=ENTITY_ROWS.with_only_columns(E.id, E.key).where(
        select(orders.c.value).where(func.json_extract(order_value, "$.entity_type") == "affair",
                                    func.json_extract(order_value, "$.entity").in_(grants)).exists(),
    )):
        names.rows["account", row["key"]] = row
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
    date: Item,
    known: Callable[[str, str], Entity],
    record: Callable[..., None],
) -> None:
    amount = detail["actual"]["taels"]
    for change in fact.changes:
        if change.counterpart:
            recipient = known(change.counterpart.entity_type, change.counterpart.entity)
            changes: Item = {}
            if recipient.kind == "account":
                changes["taels"] = recipient.data["taels"] - amount
            elif change.purpose == "补欠" and has_obligation(
                "补欠", recipient.kind, recipient.data
            ):
                changes["arrears"] = max(
                    0, recipient.data.get("arrears", 0) + amount / WAN
                )
            elif change.purpose == "当月饷" and has_obligation(
                "当月饷", recipient.kind, recipient.data
            ):
                changes["month_paid"] = {
                    "date": date,
                    "amount": current_paid(recipient.data, date) - amount / WAN,
                }
            record(
                recipient,
                "received",
                {
                    "nominal": -change.value,
                    "actual": -amount,
                    "source": fact.entity,
                    "purpose": change.purpose,
                    "limit_reason": detail["limit_reason"],
                    "affair_id": detail.get("affair_id"),
                    "audience": "world",
                },
                changes,
            )


def decree_disposition(
    prior_interim: bool, decree: Entity, mode: LandingMode, interim: bool, translated: bool,
) -> list[tuple[str, Item]]:
    return ([('interim', {"text": decree.data["text"]})]
            if interim and not prior_interim else []) + ([(mode, {"monthly": mode})] if translated else [])


def appointment_context(names: References, existing: dict[tuple[str, str], Item], facts: Iterable[Fact]) -> str | None:
    """Load the cabinet once, at the first eligibility check, including later entrants."""
    for pair, row in names.rows.items():
        if pair[0] in {"office", "incumbency"} and "data" in row:
            existing.setdefault(pair, row)
    offices = {key: row["data"] for (kind, key), row in existing.items() if kind == "office"}
    cabinet = {key for key, data in offices.items() if cabinet_office(key, data)} | {"内阁首辅"}
    cabinet.update(f.entity for f in facts if f.entity_type == "office"
                   and any(c.field == "department" and c.value == "内阁" for c in f.changes))
    for row in names.ledger.entities(kind="office", query=OFFICE_ROWS.where(
        E.data["department"].as_string() == "内阁", E.key.not_in(offices.keys() | {"内阁首辅"}),
    )):
        existing["office", row["key"]] = row
        cabinet.add(row["key"])
    for row in names.ledger.entities(kind="incumbency", query=SEAT_ROWS.where(
        E.data["office"].as_string().in_(cabinet), E.key.not_in([key for kind, key in existing if kind == "incumbency"]),
    )):
        names.rows["incumbency", row["key"]] = existing["incumbency", row["key"]] = row
    return next((key for (kind, key), row in existing.items()
                 if kind == "incumbency" and row["data"]["office"] == "内阁首辅"), None)


# This rule is shared by immediate and monthly landing, not a second dispatch path.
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
