"""Exact catalogue references and current appointments, independent of people."""

import json
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from sqlalchemy import JSON, Select, case, func, literal, or_, select, true, type_coerce
from sqlalchemy.sql.elements import BindParameter, ColumnElement

from ming.ledger import ENTITY_COLUMNS as E, ENTITY_ORDER, ENTITY_ROWS, Item, Ledger
from ming.middle.declaration import Fact, changed_entities

CATALOGUE_KINDS = ("office", "territory")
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
    """A whole title or stored seat key takes precedence over a qualified name.

    An office whose external flag this declaration changes accepts both forms; landing checks them in order.
    """
    changing = changed_entities(facts, "office", "external")
    titles = named(ledger, "office", [value[i:] for i in range(len(value))], query=ENTITY_ROWS.with_only_columns(
        E.key, E.data["external"].as_boolean().label("external"),
    ))
    pairs: OfficeMatches = {(row["key"], None if row["external"] and row["key"] not in changing else "") for row in titles
                            if value in row["matches"]}
    if pairs:
        return pairs
    for row in ledger.entities(kind="incumbency", key=value, query=ENTITY_ROWS.with_only_columns(PAIR_DATA)):
        return {(row["data"]["office"], row["data"]["territory"])}
    for row in titles:
        if row["external"] or row["key"] in changing:
            prefixes = [value[:-len(title)] for title in row["matches"]]
            for territory in named(ledger, "territory", prefixes, query=ENTITY_ROWS.with_only_columns(E.key)):
                pairs.add((row["key"], territory["key"]))
    return pairs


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
    return (key != "内阁首辅") & (data.get("department") == "内阁")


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
