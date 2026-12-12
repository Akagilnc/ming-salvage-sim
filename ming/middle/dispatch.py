"""Land a whole declaration, query rows and events in the same transaction."""

import json
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import cast
from uuid import UUID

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
from ming.middle.night import TurnView
from ming.middle.reading import Records
from ming.middle.rules import check_chief, check_journey, fail, field_values, money_amounts, owned
from ming.middle.fiscal import WAN, current_paid, expense_rate, has_obligation
from ming.middle.appointments import APPOINTMENT_ROLES, CHIEF, CHIEF_OFFICE, Resolved, Rows, cabinet_members, incumbency_record
from ming.middle.travel import journey_distances, move_person


@dataclass
class Translation:
    """Output-function return value: the declaration and its native working objects."""
    declaration: Declaration | Unhandled
    owner: Entity
    targets: dict[tuple[str, str], Entity]
    words: str
    date: Item


def check_decrees(
    out: Declaration | Unhandled, turns: tuple[TurnView, ...], rows: Rows, resolved: Resolved, count: int,
) -> str:
    count = len(out.decrees) if isinstance(out, NightDeclaration) else count
    labeled = (("facts", out.facts), ("decree_events", out.decree_events)) if isinstance(out, Declaration) else ()
    for label, items in labeled:
        for i, item in enumerate(items):
            ref = item.decree
            path = f"{label}[{i}].decree"
            if (ref is None and (isinstance(item, DecreeEvent) or item.discovered)) or (ref is not None and not 0 <= ref < count):
                fail(path, ref, "decrees 的零基下标", "使用所属旨意在 decrees 中的下标，重交整份。")
    if isinstance(out, NightDeclaration) and out.decrees:
        for i, decree in enumerate(out.decrees):
            if decree.secret:
                found = {}
                if decree.handler is not None:
                    decree.handler, found = resolved["person", decree.handler]
                if decree.handler not in rows.get("person", {}):
                    fail(
                        f"decrees[{i}].handler", decree.handler,
                        owned("person", found),
                        "密令须声明唯一承办人，用人物目录正名或所列别名；照整夜戏文记录领旨去办者，重交整份。",
                    )
            if decree.turn > len(turns):
                fail(
                    f"decrees[{i}].turn",
                    decree.turn,
                    list(range(1, len(turns) + 1)),
                    "turn 改成 expected 里的本夜轮次，重交整份。",
                )
        check_endorsements(out, {turn.id for turn in turns}, rows, resolved)
    return "\n".join(turn.emperor_words for turn in turns)


def check_endorsements(
    out: NightDeclaration,
    turn_ids: set[str],
    rows: Rows, resolved: Resolved,
) -> None:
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
            allowed: list[str] | dict[str, Item] = ["御笔"]
            found = {}
            if endorsement.form != "御笔手敕":
                endorsement.endorser, found = resolved["person", endorsement.endorser]
                allowed = rows.get("person", {})
            if endorsement.endorser not in allowed:
                fail(
                    path + ".endorser",
                    endorsement.endorser,
                    allowed if endorsement.form == "御笔手敕" else owned("person", found),
                    "参照 expected 的正名清单或用 read_records 查 person 核对 endorser，重交整份。",
                )


@dataclass
class DeclarationRecords:
    rows: Rows
    resolved: Resolved


def prepare(
    ledger: Ledger, result: Declaration | Unhandled, owner: Entity, records: DeclarationRecords, turns: tuple[TurnView, ...],
) -> Translation:
    sources = Records(ledger).landing_sources(owner.data) if owner.kind == "calendar" else []
    existing = {(owner.kind, owner.key): owner.snapshot()}
    records.rows.setdefault("decree", {}).update((row["key"], row) for row, _mode, _events, _interim in sources)
    changed = {(owner.kind, owner.key): owner}
    fact_origin: Item = {}
    date = owner.data if owner.kind == "calendar" else ledger.entities(kind="calendar", key="world")[0]["data"]
    existing["calendar", "world"] = {"data": date}
    words = check_decrees(result, turns, records.rows, records.resolved, len(sources))

    def known(kind: str, key: str) -> Entity:
        pair = kind, key
        if pair not in changed:
            row = records.rows[kind][key]
            if row:
                changed[pair] = ledger.get(row["id"])
            else:
                data: Item = incumbency_record(json.loads(key), [])[1] if kind == "incumbency" else {}
                changed[pair] = Entity(*pair, "", data)
            existing[pair] = changed[pair].snapshot()
        return changed[pair]

    def record(
        entity: Entity,
        kind: str,
        detail: dict[str, object],
        changes: dict[str, object] | None = None,
    ) -> None:
        entity.record(
            kind,
            words,
            {"origin_ref": str(owner.id), "date": date, **fact_origin, **detail},
            changes,
        )
        changed[(entity.kind, entity.key)] = entity
        existing[(entity.kind, entity.key)] = entity.snapshot()

    decrees = [(decree.id, decree.key) for decree in record_decrees(result, owner, known, record)] + [
        (row["id"], row["key"]) for row, _mode, _events, _interim in sources
    ]
    if isinstance(result, Declaration):
        values, projected, retirements = calculated_values(ledger, result.facts, existing, known, records.rows)
        distances = journey_distances(ledger, result.facts, {key: row["data"] for (kind, key), row in existing.items() if kind == "person"})
        limits: dict[tuple[str, str, str], float] = {}
        for i, j, fact in landing_facts(result.facts):
            entity = known(fact.entity_type, fact.entity)
            association = (
                {"affair_id": str(known("affair", fact.affair).id)}
                if fact.affair is not None
                else {}
            )
            if (i, j) in values:
                detail = values[i, j]
            else:
                detail = money_amounts(fact, entity, projected, limits)
            detail.update(association)
            fact_origin = {
                "discovered": fact.discovered,
                **({"origin_ref": str(decrees[fact.decree][0])} if fact.decree is not None else {}),
            }
            if entity.kind == "person":
                move_person(entity, detail["changes"], check_journey(distances, fact, f"facts[{i}]", entity), record, date)
            if entity.kind == "incumbency":
                displace(entity, detail["changes"], known, record, {**association, "text": fact.text})
            record(entity, "changed", detail, detail["changes"])
            if i in retirements:
                entity = known("incumbency", CHIEF)
                displace(entity, retirements[i], known, record, {**association, "text": fact.text})
                record(entity, "changed", {**association, "text": fact.text, "changes": retirements[i]}, retirements[i])
            if (i, j) not in values:
                record_receipts(fact, detail, date, known, record)
        fact_origin = {}
        register_funding(ledger, records.rows, result.facts, known, record)
        for report in result.reports:
            known(report.entity_type, report.entity)
        for event in result.decree_events:
            entity = known("decree", decrees[cast(int, event.decree)][1])
            fact_origin = {"origin_ref": str(entity.id)}
            record(entity, event.kind, {"text": event.text})
        fact_origin = {}
    sources = [source for source in sources if source[1] is not None]
    prior_interims: set[UUID] = {event["entity_id"] for event in ledger.facts(
        entity_id=[row["id"] for row, _mode, _events, _interim in sources], kind="interim",
        query=FACT_ROWS.with_only_columns(F.entity_id).order_by(None).distinct(),
    )} if sources else set()
    for source in sources:
        entity = known(source[0]["kind"], source[0]["key"])
        for kind, detail in decree_disposition(
            entity.id in prior_interims, entity, cast(LandingMode, source[1]), source[3],
            not isinstance(result, Unhandled),
        ):
            record(entity, kind, detail)
    return Translation(result, owner, changed, words, date)


def dispatch(ledger: Ledger, work: Translation, monthly: LandingMode | None = None) -> None:
    # Reports have no calculations; append them after any intervening source write.
    if isinstance(work.declaration, Declaration):
        for report in work.declaration.reports:
            work.targets[report.entity_type, report.entity].record(
                "reported", work.words,
                {"origin_ref": str(work.owner.id), "date": work.date, **report.model_dump()},
            )
    work.owner.record(
        "unhandled" if isinstance(work.declaration, Unhandled) else (monthly or "translated"),
        work.words,
        {"origin_ref": str(work.owner.id), "date": work.date,
         "result": work.declaration.model_dump(mode="json"), "monthly": monthly},
    )
    ledger.commit(list(work.targets.values()))


def calculated_values(
    ledger: Ledger, facts: list[Fact], existing: dict[tuple[str, str], Item],
    known: Callable[[str, str], Entity], rows: Rows,
) -> tuple[dict[tuple[int, int], Item], dict[tuple[str, str], Item], dict[int, Item]]:
    """Local arithmetic only; the handoff contains aggregates, not these intermediates."""
    expenses: set[str] = set()
    cabinet = {key for key, row in rows.get("office", {}).items() if key != CHIEF_OFFICE and row["department"] == "内阁"}
    incoming: set[str] = set()
    for fact in facts:
        entity = known(fact.entity_type, fact.entity)
        for change in fact.changes:
            if entity.kind == "office" and change.field == "department" and change.value == "内阁":
                incoming.add(entity.key)
            if change.counterpart is not None:
                recipient = known(change.counterpart.entity_type, change.counterpart.entity)
                if recipient.kind == "fiscal" and change.purpose == "当月饷":
                    expenses.add(recipient.key)
    rates = {expense_rate(key) for key in expenses if key != "建筑维护_base"} - {
        key for kind, key in existing if kind == "fiscal"
    }
    if rates:
        existing.update(((row["kind"], row["key"]), row) for row in ledger.entities(kind="fiscal", query=ENTITY_ROWS.where(E.key.in_(rates))))
    if "建筑维护_base" in expenses:
        for row in ledger.entities(kind="building"):
            existing.setdefault((row["kind"], row["key"]), row)
    projected = {pair: {**row, "data": dict(row["data"])} for pair, row in existing.items()}
    members: Counter[str] | None = None
    seats: dict[str, list[str]] = {}
    people: set[str] = set()
    retirements: dict[int, Item] = {}

    def update_cabinet(index: int, fact: Fact, data: Item, changes: Item) -> None:
        nonlocal members, seats
        roles: Item = {}
        appointing_chief = data.get("office") == CHIEF_OFFICE
        entering = changes.get("department") == "内阁"
        if fact.entity_type == "incumbency":
            roles = {role: names for role, names in changes.items() if data[role] != names}
            for role, names in roles.items():
                people.update(data[role])
                people.update(names)
            relevant = any(changes.values()) if appointing_chief else bool(roles) and data["office"] in cabinet
        else:
            relevant = fact.entity != CHIEF_OFFICE and "department" in changes and (fact.entity in cabinet) != entering
        if not relevant:
            return
        if members is None:
            members, seats = cabinet_members(ledger, rows, projected, cabinet, incoming)
        if appointing_chief:
            check_chief(fact, index, members)
            return
        chief = projected.get(("incumbency", CHIEF), {}).get("data", {})
        incumbents = {role: chief[role][0] for role in APPOINTMENT_ROLES if chief.get(role) and members[chief[role][0]]}
        if fact.entity_type == "office":
            adjust = members.update if entering else members.subtract
            adjust(p for key in seats[fact.entity] for role in APPOINTMENT_ROLES
                   for p in projected["incumbency", key]["data"][role])
            if entering:
                cabinet.add(fact.entity)
                return
            cabinet.remove(fact.entity)
        else:
            for role, names in roles.items():
                members.subtract(data[role])
                members.update(names)
        removed: Item = {role: [] for role, person in incumbents.items() if not members[person]}
        if removed:
            people.update(incumbents[role] for role in removed)
            chief.update(removed)
            retirements[index] = removed

    values: dict[tuple[int, int], Item] = {}
    for i, j, fact in landing_facts(facts):
        if fact.entity_type == "account" and any(c.field == "taels" for c in fact.changes):
            continue
        data = projected[fact.entity_type, fact.entity]["data"]
        values[i, j] = field_values(fact, data, None)
        changes = values[i, j]["changes"]
        if changes and fact.entity_type in {"incumbency", "office"}:
            update_cabinet(i, fact, data, changes)
        data.update(changes)
    people.difference_update(rows.get("person", {}))
    if people:
        rows["person"].update((row["key"], row) for row in ledger.entities(
            kind="person", query=ENTITY_ROWS.with_only_columns(E.id, E.key).where(E.key.in_(people)),
        ))
    return values, projected, retirements


def register_funding(
    ledger: Ledger, rows: Rows,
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
    sources = set(grants.values())
    accounts = ledger.entities(kind="account", query=ENTITY_ROWS.with_only_columns(E.id, E.key).where(
        E.key.not_in(sources & rows.get("account", {}).keys()),
        E.key.in_(sources) | select(orders.c.value).where(
            func.json_extract(order_value, "$.entity_type") == "affair",
            func.json_extract(order_value, "$.entity").in_(grants),
        ).exists(),
    ))
    rows.setdefault("account", {}).update((row["key"], row) for row in accounts)
    keys = sorted(sources | {row["key"] for row in accounts})
    for name, source in grants.items():
        recipient = EntityRef(entity_type="affair", entity=name).model_dump()
        for key in keys:
            account = known("account", key)
            payment_order = list(account.data.get("payment_order", []))
            if account.key == source:
                if recipient not in payment_order:
                    payment_order.append(recipient)
            elif recipient in payment_order:
                payment_order.remove(recipient)
            if payment_order != account.data.get("payment_order", []):
                record(account, "payment_order", {"recipient": name}, {"payment_order": payment_order})


def landing_facts(facts: list[Fact]) -> Iterator[tuple[int, int, Fact]]:
    """Account deltas retain their original (fact, change) indices and order."""
    for i, fact in enumerate(facts):
        if fact.entity_type == "account" and any(c.field == "taels" for c in fact.changes):
            for j, change in enumerate(fact.changes):
                yield i, j, fact.model_copy(update={"changes": [change]})
        else:
            yield i, -1, fact


def record_decrees(
    result: Declaration | Unhandled,
    owner: Entity,
    known: Callable[[str, str], Entity],
    record: Callable[..., None],
) -> list[Entity]:
    decrees: list[Entity] = []
    if isinstance(result, NightDeclaration):
        for decree in result.decrees:
            data = {**decree.model_dump(), "night_id": str(owner.id)}
            entity = Entity("decree", "", "", data)
            record(entity, "decreed", data)
            decrees.append(entity)
            for endorsement in decree.endorsements:
                if endorsement.endorser != "御笔":
                    record(known("person", endorsement.endorser), "endorsed", {
                        "decree_id": str(entity.id), **endorsement.model_dump(),
                    })
            for person in decree.people:
                record(
                    known("person", person), "decreed", {"decree_id": str(entity.id)}
                )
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
                    "affair_id": str(known("affair", fact.affair).id)
                    if fact.affair is not None
                    else None,
                    "audience": "world",
                },
                changes,
            )


def decree_disposition(
    prior_interim: bool, decree: Entity, mode: LandingMode, interim: bool, translated: bool,
) -> list[tuple[str, Item]]:
    return ([('interim', {"text": decree.data["text"]})]
            if interim and not prior_interim else []) + ([(mode, {"monthly": mode})] if translated else [])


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
            if (person in previous) == (person in holders):
                continue
            record(known("person", person), "appointed" if person in holders else "displaced", {
                "incumbency_id": str(appointment.id),
                "office": appointment.data["office"],
                "territory": appointment.data["territory"],
                field: holders,
                "role": field,
                **association,
            }, {})
