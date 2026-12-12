"""Exact catalogue references and current appointments, independent of people."""

import json
from collections.abc import Callable, Iterable, Mapping, Sequence

from typing import Any
from sqlalchemy import JSON, Select, case, func, literal, or_, select, type_coerce
from sqlalchemy.sql.elements import BindParameter, ColumnElement

from ming.ledger import ENTITY_COLUMNS as E, ENTITY_ROWS, Item, Ledger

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
    return json.dumps(pair, ensure_ascii=False), {
        "office": pair[0], "territory": pair[1], "holders": holders, "acting": [],
    }


def named(
    ledger: Ledger, kind: str | None, value: str | list[str],
    *, records: Mapping[tuple[str, str], Item] | None = None,
    query: Select[Any] = ENTITY_ROWS.with_only_columns(E.id, E.key, E.data["external"].as_boolean().label("external")),
) -> tuple[Item, ...]:
    values = [value] if isinstance(value, str) else value
    if records is not None:
        return tuple(row for (entity_kind, key), row in records.items()
                     if (kind is None or entity_kind == kind) and any(
                         name == key or name in row["aliases"]
                         for name in values
                     ))
    return ledger.entities(kind=kind, query=exact_names(query, values).group_by(E.id))


def exact_names(query: Select[Any], values: list[str], labels: ColumnElement[Any] = ALIASES) -> Select[Any]:
    requested = func.json_each(literal(values, type_=JSON)).table_valued("value")
    aliases = func.json_each(labels).table_valued("value")
    key = query.selected_columns.key
    return query.join_from(key.table, requested, or_(
        key == requested.c.value,
        requested.c.value.in_(select(aliases.c.value).correlate_except(aliases)),
    )).add_columns(requested.c.value.label("requested"))


def office_pairs(
    ledger: Ledger, value: str,
    visible: Callable[[Sequence[Item]], Sequence[Item]] | None = None,
    *, records: Mapping[tuple[str, str], Item] | None = None,
) -> tuple[list[tuple[str, str]], Item]:
    """Resolve once for both queries and landing; candidates are caller-visible rows."""
    exact = named(ledger, "office", value, records=records)
    if exact and any(row["external"] for row in exact):
        offices = {row["key"] for row in exact}
        incumbencies = ledger.entities(kind="incumbency", query=ENTITY_ROWS.with_only_columns(E.id, PAIR_DATA).where(
            E.data["office"].as_string().in_(offices)
        )) if records is None else tuple(
            row for (kind, _), row in records.items()
            if kind == "incumbency" and row["data"]["office"] in offices
        )
        return [], {"status": "territory_required", "territories": sorted({
            row["data"]["territory"] for row in (visible(incumbencies) if visible else incumbencies)
        }), "pairs": []}
    incumbencies: tuple[Item, ...] = ()
    if not exact:
        incumbencies = ledger.entities(
            kind="incumbency", key=value, query=ENTITY_ROWS.with_only_columns(PAIR_DATA),
        ) if records is None else tuple(
            row for (kind, key), row in records.items() if kind == "incumbency" and key == value
        )
    pairs: set[tuple[str, str]] = set()
    if exact:
        pairs.update((row["key"], "") for row in exact)
    elif incumbencies:
        pairs.update((row["data"]["office"], row["data"]["territory"]) for row in incumbencies)
    else:
        aliases = func.json_each(ALIASES).table_valued("value")
        query = ENTITY_ROWS.with_only_columns(E.key, type_coerce(
            func.json_group_array(aliases.c.value).filter(aliases.c.value.is_not(None)), JSON,
        ).label("aliases")).outerjoin(aliases, func.substr(literal(value), -func.length(aliases.c.value)) == aliases.c.value).where(
            E.data["external"].as_boolean().is_(True), or_(
                func.substr(literal(value), -func.length(E.key)) == E.key, aliases.c.value.is_not(None),
            ),
        ).group_by(E.id)
        for office in (ledger.entities(kind="office", query=query) if records is None
                       else (row for (kind, _), row in records.items() if kind == "office" and row["external"])):
            for title in dict.fromkeys([office["key"], *office["aliases"]]):
                if title and value.endswith(title):
                    for territory in named(ledger, "territory", value[:-len(title)], records=records):
                        pairs.add((office["key"], territory["key"]))
    return sorted(pairs), {
        "status": "resolved" if len(pairs) == 1 else "territory_required" if pairs else "office_not_found",
        "territories": sorted({territory for _, territory in pairs}),
        "pairs": [{"office": office, "territory": territory} for office, territory in sorted(pairs)],
    }


def owners(kind: str, value: str, names: Mapping[str, Mapping[str, Sequence[str]]]) -> dict[str, Sequence[str]]:
    """Every entry of this kind whose key is the value or whose aliases list it."""
    return {key: aliases for key, aliases in names.get(kind, {}).items() if value == key or value in aliases}


def reference_key(
    ledger: Ledger, kind: str, value: str,
    names: Mapping[str, Mapping[str, Sequence[str]]],
) -> tuple[str, dict[str, Sequence[str]]]:
    """The only owner's key, else the value as given; with the ledger entries found, for feedback.

    An incumbency key is derived from its office and territory, so it names a seat, not a ledger entry.
    """
    if kind == "incumbency":
        pairs, resolution = office_pairs(ledger, value)
        return (incumbency_record(pairs[0], [])[0] if resolution["status"] == "resolved" else value), {}
    found = owners(kind, value, names)
    return (next(iter(found)) if len(found) == 1 else value), found


def cabinet_members(records: dict[tuple[str, str], Item]) -> set[str]:
    """Derive eligible members from the caller's current appointment snapshot."""
    offices = {key for (kind, key), row in records.items()
               if kind == "office" and row["data"].get("department") == "内阁"
               and key != "内阁首辅"}
    return {person for (kind, _), row in records.items() if kind == "incumbency"
            and row["data"]["office"] in offices
            for role in APPOINTMENT_ROLES for person in row["data"][role]}


def held_by(people: BindParameter[str] | Select[Any]) -> ColumnElement[bool]:
    return or_(*(
        select(members.c.value).where(members.c.value.in_(people)).exists()
        for role in APPOINTMENT_ROLES
        for members in [func.json_each(E.data[role]).table_valued("value")]
    ))
