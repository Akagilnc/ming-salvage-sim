"""Land a whole declaration, query rows and events in the same transaction."""

from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import cast
from uuid import UUID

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
from ming.middle.appointments import APPOINTMENT_ROLES, CHIEF, CHIEF_OFFICE, Resolved, Rows, cabinet_members
from ming.middle.travel import journey_distances, journey_route, move_person


@dataclass
class Translation:
    """Output-function return value: the declaration and its native working objects."""
    declaration: Item
    unhandled: bool
    owner: Entity
    words: str
    date: Item
    targets: dict[tuple[str, str], Entity] = field(default_factory=dict[tuple[str, str], Entity])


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
    existing: dict[tuple[str, str], Item] = {}
    records.rows.setdefault("decree", {}).update((row["key"], row) for row, _mode, _events, _interim in sources)
    fact_origin: Item = {}
    words = check_decrees(result, turns, records.rows, records.resolved, len(sources))
    work = Translation(
        result.model_dump(mode="json"), isinstance(result, Unhandled), owner, words,
        owner.data if owner.kind == "calendar" else ledger.entities(kind="calendar", key="world")[0]["data"],
    )
    existing["calendar", "world"] = {"data": work.date}

    def known(kind: str, key: str) -> Entity:
        pair = kind, key
        if pair == (owner.kind, owner.key):
            return owner
        if pair not in work.targets:
            row = records.rows[kind][key]
            work.targets[pair] = ledger.get(row["id"]) if "id" in row else Entity(*pair, "", row["data"])
            existing[pair] = work.targets[pair].snapshot()
        return work.targets[pair]

    def record(
        entity: Entity,
        kind: str,
        detail: dict[str, object],
        changes: dict[str, object] | None = None,
    ) -> None:
        detail = {"origin_ref": str(owner.id), "date": work.date, **fact_origin, **detail}
        entity.record(kind, words, detail, changes)
        if entity is not owner:
            work.targets[entity.kind, entity.key] = entity

    decrees = [(decree.id, decree.key) for decree in record_decrees(work.declaration, owner, known, record)] + [
        (row["id"], row["key"]) for row, _mode, _events, _interim in sources
    ]
    if isinstance(result, Declaration):
        values, projected, retirements = calculated_values(ledger, result, existing, known, records.rows)
        journey_distances(ledger, result.facts, existing)
        limits: dict[tuple[str, str, str], float] = {}
        previous: dict[str, str | None] = {}
        for i, fact, detail in values:
            entity = known(fact.entity_type, fact.entity)
            association = (
                {"affair_id": str(known("affair", fact.affair).id)}
                if fact.affair is not None
                else {}
            )
            if detail is None:
                detail = money_amounts(fact, entity, projected, limits)
            if "monthly_funding" in detail["changes"] and entity.key not in previous:
                previous[entity.key] = entity.data.get("monthly_funding", {}).get("account")
            detail.update(association)
            fact_origin = {
                "discovered": fact.discovered,
                **({"origin_ref": str(decrees[fact.decree][0])} if fact.decree is not None else {}),
            }
            if entity.kind == "person":
                route = journey_route(existing, entity.data, detail["nominal"])
                move_person(entity, detail["changes"], check_journey(route, fact, f"facts[{i}]", entity, detail["nominal"]), record, work.date)
            if entity.kind == "incumbency":
                displace(entity, detail["changes"], known, record, {**association, "text": fact.text})
            record(entity, "changed", detail, detail["changes"])
            if i in retirements:
                entity = known("incumbency", CHIEF)
                displace(entity, retirements[i], known, record, {**association, "text": fact.text})
                record(entity, "changed", {**association, "text": fact.text, "changes": retirements[i]}, retirements[i])
            if "taels" in detail["changes"]:
                record_receipts(fact, detail, work.date, known, record)
        fact_origin = {}
        register_funding(ledger, records.rows, previous, known, record)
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
    for report in work.declaration.get("reports", ()):
        record(known(report["entity_type"], report["entity"]), "reported", report)
    return work


def dispatch(ledger: Ledger, work: Translation, monthly: LandingMode | None, recorded: Entity | None) -> None:
    owner = recorded or work.owner
    if recorded is not None:
        # Archiving advanced the source version, not the other aggregates.
        for event in work.owner.collect_events():
            assert isinstance(event, Entity.Recorded)
            recorded.record(event.kind, event.emperor_words, event.detail, event.changes)
    owner.record(
        "unhandled" if work.unhandled else (monthly or "translated"),
        work.words,
        {"origin_ref": str(owner.id), "date": work.date, "result": work.declaration, "monthly": monthly},
    )
    ledger.commit([owner, *work.targets.values()])


def check_incumbents(policy: tuple[bool | None, bool], seat: Item, roles: Item, path: str, changes: Item | None) -> None:
    external, multiple = policy
    retry = "照原意补齐旧任去留和属地，重交整份。原意未定则保留冲突原样重交，不得擅免、擅迁，也不得删去、推迟已生效的改制或只记文字。"
    if external is not None and bool(seat["territory"]) != external:
        fail(path + ".entity", {"office": seat["office"], "territory": seat["territory"], **roles},
             {"territory": "required" if external else ""},
             "外官用属地加官名，京官只写官名；先处理原任，再按新制任命。" + retry)
    if not multiple:
        for role, holders in roles.items():
            if len(holders) > 1:
                field = f"{path}.{role}" if changes is None else f"{path}.changes[{list(changes).index(role)}].value"
                fail(field, holders, {"maxItems": 1}, "一员只能任一人。" + retry)


def reformed_seats(ledger: Ledger, facts: list[Fact], projected: dict[tuple[str, str], Item]) -> Iterator[Item]:
    offices = {f.entity for f in facts if f.entity_type == "office" and f.entity != CHIEF_OFFICE
               and any(c.field in {"multiple", "external"} for c in f.changes)}
    if not offices:
        return
    seats = {key: row for (kind, key), row in projected.items()
             if kind == "incumbency" and row["data"]["office"] in offices}
    yield from seats.values()
    yield from ledger.entities(
        kind="incumbency", query=ENTITY_ROWS.with_only_columns(E.key, E.data).where(
            E.data["office"].as_string().in_(offices), E.key.not_in(seats),
        ),
    )


def projection_inputs(
    ledger: Ledger, result: Declaration, existing: dict[tuple[str, str], Item], known: Callable[[str, str], Entity],
) -> set[str]:
    """Load the declaration's targets and return the offices entering the cabinet."""
    expenses: set[str] = set()
    incoming: set[str] = set()
    for report in result.reports:
        if report.entity_type == "incumbency":
            known("incumbency", report.entity)
    for fact in result.facts:
        entity = known(fact.entity_type, fact.entity)
        for change in fact.changes:
            if entity.kind == "office" and change.field == "department" and change.value == "内阁":
                incoming.add(entity.key)
            if change.counterpart is not None:
                recipient = known(change.counterpart.entity_type, change.counterpart.entity)
                if recipient.kind == "fiscal" and change.purpose == "当月饷" and has_obligation(change.purpose, recipient.kind, recipient.data):
                    expenses.add(recipient.key)
    rates = {expense_rate(key) for key in expenses if key != "建筑维护_base"} - {
        key for kind, key in existing if kind == "fiscal"
    }
    if rates:
        existing.update((("fiscal", r["key"]), {"data": r}) for r in ledger.entities(
            kind="fiscal", query=ENTITY_ROWS.with_only_columns(E.key, E.data["value"].label("value")).where(E.key.in_(rates)),
        ))
    if "建筑维护_base" in expenses:
        for row in ledger.entities(kind="building", query=ENTITY_ROWS.with_only_columns(
            E.key, E.data["maintenance"].label("maintenance"),
        ).where(E.key.not_in([key for kind, key in existing if kind == "building"]))):
            existing["building", row["key"]] = {"data": {"maintenance": row["maintenance"] or 0}}
    return incoming


def calculated_values(
    ledger: Ledger, result: Declaration, existing: dict[tuple[str, str], Item],
    known: Callable[[str, str], Entity], rows: Rows,
) -> tuple[list[tuple[int, Fact, Item | None]], dict[tuple[str, str], Item], dict[int, Item]]:
    """Local arithmetic only; the handoff contains aggregates, not these intermediates."""
    incoming = projection_inputs(ledger, result, existing, known)
    cabinet = {key for key, row in rows.get("office", {}).items() if key != CHIEF_OFFICE and row["department"] == "内阁"}
    projected = {pair: {**row, "data": dict(row["data"])} for pair, row in existing.items()}
    members: Counter[str] | None = None
    seats: dict[str, list[str]] = {}
    people: set[str] = set()
    retirements: dict[int, Item] = {}

    def check_seat(row: Item, path: str, changes: Item | None = None) -> Item:
        """An explicit reference always needs a valid title. At settlement only occupied roles matter."""
        key, seat = row["key"], row["data"]
        title = seat["office"]
        office = projected["office", title]["data"] if ("office", title) in projected else rows["office"][title]
        current = changes if changes is not None else {role: seat[role] for role in APPOINTMENT_ROLES if seat[role]}
        if changes is None and not current:
            return {}
        # Territory belongs to the seat; capacity applies separately to each current list.
        checked = row.setdefault("checked_under", {})
        external = office["external"] if checked.get("external") != office["external"] else None
        multiple = office["multiple"]
        changed = {role: names for role, names in (changes or {}).items() if seat[role] != names}
        roles = {role: names for role, names in current.items() if role in changed or checked.get(role) != multiple}
        if external is not None or roles:
            check_incumbents((external, multiple), seat, roles, path, changes)
            if not checked and changes is not None and "id" not in rows["incumbency"][key] and not any(changes.values()):
                fail(path + ".entity", key, {"status": "vacant"},
                     "此处尚无在任记录。首次任职须有正任或暂署，纯记事请指向已有实体，重交整份。")
            checked["external"] = office["external"]
            checked.update(dict.fromkeys(roles, multiple))
        return changed

    def update_appointments(index: int, fact: Fact, data: Item, changes: Item) -> None:
        nonlocal members, seats
        roles: Item = {}
        appointing_chief = data.get("office") == CHIEF_OFFICE
        entering = changes.get("department") == "内阁"
        if fact.entity_type == "incumbency":
            roles = check_seat(projected["incumbency", fact.entity], f"facts[{index}]", changes)
            for role, names in roles.items():
                people.update(set(data[role]).symmetric_difference(names))
            relevant = any(changes.values()) if appointing_chief else (
                bool(roles) and data["office"] in cabinet and (
                    members is not None or any(set(data[role]) - set(names) for role, names in roles.items())
                )
            )
        else:
            relevant = fact.entity != CHIEF_OFFICE and "department" in changes and (fact.entity in cabinet) != entering
            if relevant and entering:
                cabinet.add(fact.entity)
                relevant = members is not None
        if not relevant:
            return
        # Earlier gains are already in the running projection on the first loss or check.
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
            if not entering:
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

    values: list[tuple[int, Fact, Item | None]] = []
    for i, payment, fact in landing_facts(result.facts):
        if payment is not None:
            if (target := fact.changes[0].counterpart) and target.entity_type == "incumbency":
                check_seat(projected["incumbency", target.entity], f"facts[{i}].changes[{payment}].counterpart", {})
            values.append((i, fact, None))
            continue
        data = projected[fact.entity_type, fact.entity]["data"]
        detail = field_values(fact, data, None)
        values.append((i, fact, detail))
        changes = detail["changes"]
        if fact.entity_type in {"incumbency", "office"}:
            update_appointments(i, fact, data, changes)
        data.update(changes)
    for i, report in enumerate(result.reports):
        if report.entity_type == "incumbency":
            check_seat(projected["incumbency", report.entity], f"reports[{i}]", {})
    for row in reformed_seats(ledger, result.facts, projected):
        check_seat(row, f"incumbency{row['key']}")
    people.difference_update(rows.get("person", {}))
    if people:
        rows["person"].update((row["key"], row) for row in ledger.entities(
            kind="person", query=ENTITY_ROWS.with_only_columns(E.id, E.key).where(E.key.in_(people)),
        ))
    return values, projected, retirements


def funding_recipient(rows: Rows, name: str) -> Item:
    """Only affairs in this declaration can also need automatic registration."""
    row = rows.get("affair", {}).get(name, {})
    if "recipient" not in row:
        row["recipient"] = EntityRef(entity_type="affair", entity=name).model_dump()
    return row["recipient"]


def register_funding(
    ledger: Ledger, rows: Rows,
    previous: dict[str, str | None],
    known: Callable[[str, str], Entity],
    record: Callable[..., None],
) -> None:
    """Only the original and final source can need a payment order change."""
    if not previous:
        return
    grants = {name: known("affair", name).data["monthly_funding"]["account"] for name in previous}
    missing = (set(grants.values()) | {key for key in previous.values() if key is not None}) - rows.get("account", {}).keys()
    if missing:
        rows.setdefault("account", {}).update((row["key"], row) for row in ledger.entities(
            kind="account", query=ENTITY_ROWS.with_only_columns(E.id, E.key).where(E.key.in_(missing)),
        ))
    for name, source in grants.items():
        recipient = funding_recipient(rows, name)
        for key in sorted({source, previous[name] or source}):
            account = known("account", key)
            payment_order = list(account.data.get("payment_order", []))
            if account.key == source:
                if recipient not in payment_order:
                    payment_order.append(recipient)
            elif recipient in payment_order:
                payment_order.remove(recipient)
            if payment_order != account.data.get("payment_order", []):
                record(account, "payment_order", {"recipient": name}, {"payment_order": payment_order})


def landing_facts(facts: list[Fact]) -> Iterator[tuple[int, int | None, Fact]]:
    """Split mixed account facts once, retaining declaration and payment order."""
    for i, fact in enumerate(facts):
        if fact.entity_type == "account" and any(c.field == "taels" for c in fact.changes):
            for j, change in enumerate(fact.changes):
                part = fact if len(fact.changes) == 1 else fact.model_copy(update={"changes": [change]})
                yield i, j if change.field == "taels" else None, part
        else:
            yield i, None, fact


def record_decrees(
    result: Item,
    owner: Entity,
    known: Callable[[str, str], Entity],
    record: Callable[..., None],
) -> list[Entity]:
    decrees: list[Entity] = []
    for decree in result.get("decrees", ()):
        data = {**decree, "night_id": str(owner.id)}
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
