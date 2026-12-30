"""Resolve offices, project reforms and record changes to incumbencies and cabinet leadership."""

import json
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import JSON, Select, case, func, literal, or_, select, true, type_coerce
from sqlalchemy.sql.elements import BindParameter, ColumnElement

from ming.ledger import ENTITY_COLUMNS as E, ENTITY_ORDER, ENTITY_ROWS, Entity, Item, Ledger
from ming.middle.declaration import Declaration, Fact, changed_entities
from ming.middle.fields import fail

CATALOGUE_KINDS = ("office", "territory")
CHIEF = "内阁首辅"
APPOINTMENT_ROLES = ("holders", "acting")

DISPLAY_NAME = E.data["name"].as_string()
DECLARED_ALIASES = func.coalesce(E.data["aliases"].as_string(), "[]")
ALIASES = type_coerce(case(
    ((DISPLAY_NAME != "") & (DISPLAY_NAME != E.key),
     func.json_insert(DECLARED_ALIASES, "$[#]", DISPLAY_NAME)),
    else_=DECLARED_ALIASES,
), JSON).label("aliases")
PAIR_DATA = type_coerce(func.json_object(
    "office", E.data["office"].as_string(), "territory", E.data["territory"].as_string(),
), JSON).label("data")


def catalogue(records: Iterable[Item]) -> dict[str, dict[str, list[str]]]:
    result: dict[str, dict[str, list[str]]] = {}
    for row in records:
        result.setdefault(row["kind"], {})[row["key"]] = row["aliases"]
    return result


def incumbency_record(pair: Sequence[str], holders: list[str]) -> tuple[str, Item]:
    # Recovery of a new seat has the archived key but no ledger row yet.
    if isinstance(pair, str):
        key = pair
        office, territory = json.loads(key)
    else:
        key = json.dumps(pair, ensure_ascii=False)
        office, territory = pair
    return key, {"office": office, "territory": territory, "holders": holders, "acting": []}


def named(
    ledger: Ledger, kind: str | None, value: str | list[str], *, query: Select[Any],
) -> tuple[Item, ...]:
    values = [value] if isinstance(value, str) else value
    if kind is not None:
        query = query.where(E.kind == kind)
    hits = exact_names(query.add_columns(ENTITY_ORDER.label("position")), values).subquery().c
    matches = type_coerce(func.json_group_array(hits.requested), JSON)
    return ledger.read(select(
        *(hits[key] for key in query.selected_columns.keys()), matches.label("matches"),
    ).group_by(hits.position).order_by(hits.position))


def exact_names(query: Select[Any], values: list[str]) -> Select[Any]:
    # Keep key lookups indexed and expand aliases once per entity, not per requested name.
    requested = func.json_each(literal(values, type_=JSON)).table_valued("value").select()
    aliases = func.json_each(ALIASES).table_valued("value")
    query = query.order_by(None)
    keys = query.add_columns(E.key.label("requested"))
    others = query.join_from(E.key.table, aliases, true()).add_columns(aliases.c.value.label("requested"))
    names = keys.union_all(others).subquery()
    return select(names).where(names.c.requested.in_(requested)).distinct()


# None is a missing external territory; the empty string is a complete capital appointment.
type OfficeMatches = set[tuple[str, str | None]]


def office_pairs(ledger: Ledger, value: str, facts: Sequence[Fact] = ()) -> OfficeMatches:
    return office_matches(ledger, {value}, facts)[value]


def office_matches(ledger: Ledger, values: set[str], facts: Sequence[Fact] = ()) -> dict[str, OfficeMatches]:
    """Match whole titles first, then stored seat keys, then territory-qualified titles."""
    changing = changed_entities(facts, "office", "external")
    suffixes = {value[i:] for value in values for i in range(len(value))}
    titles = named(ledger, "office", sorted(suffixes), query=ENTITY_ROWS.with_only_columns(
        E.key, E.data["external"].as_boolean().label("external"),
    ))
    pairs: dict[str, OfficeMatches] = {value: set() for value in values}
    external: dict[str, set[str]] = {}
    for row in titles:
        for title in row["matches"]:
            if title in pairs:
                pairs[title].add((row["key"], None if row["external"] and row["key"] not in changing else ""))
            if row["external"] or row["key"] in changing:
                external.setdefault(title, set()).add(row["key"])
    missing = [value for value in values if not pairs[value]]
    if not missing:
        return pairs
    for row in ledger.entities(kind="incumbency", query=ENTITY_ROWS.with_only_columns(E.key, PAIR_DATA).where(E.key.in_(missing))):
        pairs[row["key"]].add((row["data"]["office"], row["data"]["territory"]))
    _qualified_titles(ledger, pairs, external)
    return pairs


def _qualified_titles(ledger: Ledger, pairs: dict[str, OfficeMatches], external: dict[str, set[str]]) -> None:
    prefixes: dict[str, list[tuple[str, str]]] = {}
    for value, matches in pairs.items():
        if matches:
            continue
        for i in range(1, len(value)):
            for office in external.get(value[i:], ()):
                prefixes.setdefault(value[:i], []).append((value, office))
    if prefixes:
        for territory in named(ledger, "territory", sorted(prefixes), query=ENTITY_ROWS.with_only_columns(E.key)):
            for prefix in territory["matches"]:
                for value, office in prefixes[prefix]:
                    pairs[value].add((office, territory["key"]))


OFFICE_ROWS = ENTITY_ROWS.with_only_columns(E.key, type_coerce(func.json_object(
    # Keep JSON booleans inside json_object; SQLite scalar extraction yields 0/1.
    "external", E.data.op("->")("$.external"), "multiple", E.data.op("->")("$.multiple"),
    "department", E.data["department"].as_string(),
), JSON).label("data"))
SEAT_ROWS = ENTITY_ROWS.with_only_columns(E.id, E.key, E.data)


def missing_seats(offices: Iterable[str], projected: Iterable[str]) -> Select[Any]:
    """Supplement the current projection without reloading seats already in it."""
    return SEAT_ROWS.where(E.data["office"].as_string().in_(offices), E.key.not_in(projected))


def office_resolution(matches: OfficeMatches) -> tuple[str, str] | None:
    if len(matches) == 1:
        office, territory = next(iter(matches))
        if territory is not None:
            return office, territory
    return None


def office_feedback(
    ledger: Ledger, matches: OfficeMatches, visible: Callable[[Sequence[Item]], Sequence[Item]] | None = None,
) -> Item:
    """Only a requested diagnostic needs to look up possible territories."""
    pairs = [(office, territory) for office, territory in matches if territory is not None]
    if len(pairs) != len(matches):
        incumbencies = ledger.entities(kind="incumbency", query=ENTITY_ROWS.with_only_columns(E.id, PAIR_DATA).where(
            E.data["office"].as_string().in_([office for office, _ in matches]), E.data["territory"].as_string() != "",
        ))
        return {"status": "territory_required", "territories": sorted({
            row["data"]["territory"] for row in (visible(incumbencies) if visible else incumbencies)
        }), "pairs": []}
    return {
        "status": "territory_required" if pairs else "office_not_found",
        "territories": sorted({territory for _, territory in pairs}),
        "pairs": [{"office": office, "territory": territory} for office, territory in sorted(pairs)],
    }


# Only imported kinds and the two kinds created by declarations are addressable.
imported = E.id.table.alias("imported").c
REFERENCE_ROWS = ENTITY_ROWS.with_only_columns(E.key, ALIASES).where(or_(
    E.kind.in_(("affair", "decree")), E.source != "",
    select(imported.id).where(imported.kind == E.kind, imported.source != "").exists(),
))


def reference_rows(ledger: Ledger, kind: str, value: str) -> tuple[Item, ...]:
    """An exact ledger key wins even when another entry lists it as an alias."""
    rows = ledger.entities(kind=kind, key=value, query=REFERENCE_ROWS)
    if rows or kind in {"affair", "decree", "incumbency"}:
        return rows
    return named(ledger, kind, value, query=REFERENCE_ROWS)


def cabinet_office(key: str | ColumnElement[str], data: Item):
    """Use the same predicate on projected offices and SQL columns."""
    return (key != CHIEF) & (data.get("department") == "内阁")


def cabinet_members(records: dict[tuple[str, str], Item], offices: set[str]) -> set[str]:
    """Derive eligible members from the caller's current appointment snapshot."""
    return {person for (kind, _), row in records.items() if kind == "incumbency" and row["data"]["office"] in offices
            for role in APPOINTMENT_ROLES for person in row["data"][role]}


def held_by(people: BindParameter[str]) -> ColumnElement[bool]:
    return or_(*(
        select(members.c.value).where(members.c.value.in_(people)).exists()
        for role in APPOINTMENT_ROLES
        for members in [func.json_each(E.data[role]).table_valued("value")]
    ))


SEAT_TERRITORY = "外官用属地加官名，京官只写官名。京外互改时，改制前只用空名单腾空将失效的原席（京改外为京席，外改京为各属地席），改制后再迁入新席或任命新人。"
SEAT_CAPACITY = "只改员额（一员／多员）时，先改制，再在同单明确留谁。"
SEAT_INTENT = "照皇帝原意交代旧任去留和属地；原意未定则原样保留冲突，不得擅免、擅迁。"
SEAT_RETRY = SEAT_INTENT + "重交整份，不得删去改制或只记文字。"


def _office_rules(ledger: Ledger, rows: dict[tuple[str, str], Item], title: str) -> Item:
    """Read the office at the caller's current step, falling back to the ledger."""
    row = rows.get(("office", title)) or ledger.entities(kind="office", key=title, query=OFFICE_ROWS)[0]
    return row["data"]


def _check_seat(office: Item, seat: Item, roles: Item, path: str, *, settlement: bool = False) -> None:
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


def _reformed_seats(ledger: Ledger, facts: list[Fact], projected: dict[tuple[str, str], Item]) -> list[Item]:
    """Local rules already have a projected seat. Only office reforms reach unmentioned seats."""
    offices = changed_entities(facts, "office", "multiple", "external") - {CHIEF}
    local = changed_entities(facts, "incumbency", "multiple")
    if not offices:
        return [projected["incumbency", key] for key in local]
    seats = [row for (kind, key), row in projected.items()
             if kind == "incumbency" and (key in local or row["data"]["office"] in offices)]
    seats.extend(ledger.entities(kind="incumbency", query=missing_seats(offices, (row["key"] for row in seats))))
    return seats


def initial_seat(key: str, facts: list[Fact]) -> Item:
    # A report or payment may load the seat before its first appointment or local rule.
    i, first = next((i, f) for i, f in enumerate(facts) if (f.entity_type, f.entity) == ("incumbency", key))
    if not any(change.field == "multiple" or change.value for change in first.changes):
        fail(f"facts[{i}].entity", key, {"status": "vacant"},
             "此处尚无在任记录。首次须有正任、暂署或单地定额，纯记事请指向已有实体，重交整份。")
    return incumbency_record(key, [])[1]


def check_appointment(
    ledger: Ledger, out: Declaration, i: int,
    require_reference: Callable[[Ledger, tuple[str, str], str, str, Sequence[Fact]], str],
) -> None:
    """Staffing and territory follow the declared order and are checked when the facts land."""
    fact = out.facts[i]
    matches = office_pairs(ledger, fact.entity, out.facts)
    if (pair := office_resolution(matches)) is None:
        fail(f"facts[{i}].entity", fact.entity, office_feedback(ledger, matches),
             "按 expected 核对官名与属地；用 read_records 查询，须带属地时写候选属地全名，重交整份。")
    fact.entity = incumbency_record(pair, [])[0]
    for j, change in enumerate(fact.changes):
        if change.field not in APPOINTMENT_ROLES:
            if not pair[1]:
                fail(f"facts[{i}].entity_type", fact.entity_type, "office", "京官员额改用 office.multiple，重交整份。")
            continue
        path = f"facts[{i}].changes[{j}].value"
        for k, person in enumerate(change.value):
            change.value[k] = require_reference(ledger, ("person", person), f"{path}[{k}]",
                                                "在任者用 read_records 查 person 正名，重交整份。", out.facts[:i])


def check_office_rules(ledger: Ledger, fact: Fact, i: int) -> None:
    if (fact.entity_type, fact.entity) != ("office", CHIEF):
        return
    chief = _office_rules(ledger, {}, fact.entity)
    for j, change in enumerate(fact.changes):
        if change.field in chief and (type(change.value) is not type(chief[change.field]) or change.value != chief[change.field]):
            fail(f"facts[{i}].changes[{j}].value", change.value, chief[change.field],
                 "内阁首辅固定为内阁单员京官，删除该项变更，重交整份。")


def _check_chief(fact: Fact, index: int, eligible: set[str]) -> None:
    for j, change in enumerate(fact.changes):
        for k, person in enumerate(change.value):
            if person not in eligible:
                fail(f"facts[{index}].changes[{j}].value[{k}]", person, sorted(eligible),
                     "首辅须为在任阁臣；可在同份声明中先任大学士，再任首辅。重交整份。")


class SeatProjection:
    """Check references in order against the working rows, then settle all affected seats."""

    def __init__(self, ledger: Ledger, facts: list[Fact], projected: dict[tuple[str, str], Item]):
        self.ledger = ledger
        self.rows = projected
        self.seats = _reformed_seats(ledger, facts, projected)

    def check_reference(self, key: str, path: str) -> None:
        seat = self.rows["incumbency", key]["data"]
        _check_seat(_office_rules(self.ledger, self.rows, seat["office"]), seat, {}, path)

    def project(self, fact: Fact, i: int, data: Item, detail: Item) -> list[Item]:
        """Return local rules superseded at this step, including those on vacant seats."""
        overridden: list[Item] = []
        if fact.entity_type == "incumbency":
            _check_seat(_office_rules(self.ledger, self.rows, data["office"]), data, detail["nominal"], f"facts[{i}]")
        elif fact.entity_type == "office" and data["external"] and "multiple" in detail["changes"]:
            for row in self.seats:
                seat = row["data"]
                if seat["office"] == fact.entity and "multiple" in seat and seat["multiple"] != data["multiple"]:
                    seat["multiple"] = data["multiple"]
                    overridden.append(row)
        return overridden

    def settle(self, result: Declaration) -> None:
        for i, report in enumerate(result.reports):
            if report.entity_type == "incumbency":
                self.check_reference(report.entity, f"reports[{i}]")
        for row in self.seats:
            seat = row["data"]
            if occupied := {role: seat[role] for role in APPOINTMENT_ROLES if seat[role]}:
                office = _office_rules(self.ledger, self.rows, seat["office"])
                _check_seat(office, seat, occupied, f"incumbency{row['key']}", settlement=True)


def _appointment_context(ledger: Ledger, existing: dict[tuple[str, str], Item]) -> tuple[str | None, set[str]]:
    """Fill in missing cabinet rows without overwriting changes already applied."""
    offices = {key: row["data"] for (kind, key), row in existing.items() if kind == "office"}
    cabinet = {key for key, data in offices.items() if cabinet_office(key, data)}
    for row in ledger.entities(kind="office", query=OFFICE_ROWS.where(
        cabinet_office(E.key, {"department": E.data["department"].as_string()}), E.key.not_in(offices.keys()),
    )):
        existing["office", row["key"]] = row
        cabinet.add(row["key"])
    seats = missing_seats(cabinet | {CHIEF}, (key for kind, key in existing if kind == "incumbency"))
    for row in ledger.entities(kind="incumbency", query=seats):
        existing["incumbency", row["key"]] = row
    chief = next((key for (kind, key), row in existing.items()
                  if kind == "incumbency" and row["data"]["office"] == CHIEF), None)
    return chief, cabinet_members(existing, cabinet)


@dataclass
class AppointmentLanding:
    """Record appointments and their consequences through the same declaration callbacks."""

    ledger: Ledger
    existing: dict[tuple[str, str], Item]
    known: Callable[[str, str, UUID | None], Entity]
    record: Callable[[Entity, str, Item, Item], None]

    def apply(self, entity: Entity, fact: Fact, index: int, association: Item, values: tuple[Item, list[Item]]) -> None:
        detail, overridden = values
        changes = detail["changes"]
        appointment = entity.kind == "incumbency" and not changes.keys().isdisjoint(APPOINTMENT_ROLES)
        if appointment:
            self._displace(entity, changes, association)
        before = entity.data
        self.record(entity, "changed", detail, changes)
        if appointment or (entity.kind == "office" and "department" in changes):
            self._update_chief(fact, index, before, association)
        for row in overridden:
            self._change_seat(row, {"multiple": changes["multiple"]}, association)

    def _displace(self, appointment: Entity, changes: Item, association: Item) -> None:
        for field in APPOINTMENT_ROLES:
            if field not in changes:
                continue
            previous = appointment.data[field]
            holders = changes[field]
            for person in dict.fromkeys([*previous, *holders]):
                if (person in previous) != (person in holders):
                    self.record(self.known("person", person, None), "appointed" if person in holders else "displaced", {
                        "incumbency_id": str(appointment.id),
                        "office": appointment.data["office"],
                        "territory": appointment.data["territory"],
                        field: holders,
                        "role": field,
                        **association,
                    }, {})

    def _change_seat(self, row: Item, changes: Item, association: Item) -> None:
        seat = self.known("incumbency", row["key"], row["id"])
        self._displace(seat, changes, association)
        self.record(seat, "changed", {**association, "changes": changes}, changes)

    def _update_chief(self, fact: Fact, index: int, before: Item, association: Item) -> None:
        after = self.existing[fact.entity_type, fact.entity]["data"]
        appointment = fact.entity_type == "incumbency" and after["office"] == CHIEF
        if appointment:
            if not any(c.value for c in fact.changes):
                return
        elif fact.entity_type == "office":
            if cabinet_office(fact.entity, before) == cabinet_office(fact.entity, after):
                return
        else:
            if before == after:
                return
            office = _office_rules(self.ledger, self.existing, after["office"])
            if not cabinet_office(after["office"], office):
                return
        chief_key, eligible = _appointment_context(self.ledger, self.existing)
        if appointment:
            _check_chief(fact, index, eligible)
            return
        if chief_key is None:
            return
        chief = self.existing["incumbency", chief_key]
        changes: Item = {role: [] for role in APPOINTMENT_ROLES
                         if chief["data"][role] and chief["data"][role][0] not in eligible}
        if changes:
            self._change_seat(chief, changes, association)
