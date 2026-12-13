"""Exact catalogue references and current appointments, independent of people."""

import json
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any
from sqlalchemy import JSON, Select, case, func, literal, or_, select, tuple_, type_coerce
from sqlalchemy.sql.elements import BindParameter, ColumnElement

from ming.ledger import ENTITY_COLUMNS as E, ENTITY_ROWS, Item, Ledger

Rows = dict[str, dict[str, Item]]
Resolved = dict[tuple[str, str], tuple[str, Item]]

CATALOGUE_KINDS = ("office", "territory")
APPOINTMENT_ROLES = ("holders", "acting")

DISPLAY_NAME = E.data["name"].as_string()
DECLARED_ALIASES = func.coalesce(E.data["aliases"].as_string(), "[]")
ALIASES = type_coerce(case(
    ((DISPLAY_NAME != "") & (DISPLAY_NAME != E.key),
     func.json_insert(DECLARED_ALIASES, "$[#]", DISPLAY_NAME)),
    else_=DECLARED_ALIASES,
), JSON).label("aliases")
OFFICE_ROWS = ENTITY_ROWS.with_only_columns(
    E.id, E.key, ALIASES, E.data["external"].as_boolean().label("external"),
    E.data["multiple"].as_boolean().label("multiple"), E.data["department"].as_string().label("department"),
)
PAIR_DATA = type_coerce(func.json_object(
    "office", E.data["office"].as_string(), "territory", E.data["territory"].as_string(),
), JSON).label("data")


def catalogue(records: Iterable[Item]) -> dict[str, dict[str, list[str]]]:
    result: dict[str, dict[str, list[str]]] = {}
    for row in records:
        result.setdefault(row["kind"], {})[row["key"]] = row["aliases"]
    return result


def incumbency_record(pair: tuple[str, str] | str, holders: list[str]) -> tuple[str, Item]:
    if isinstance(pair, str):
        key, pair = pair, json.loads(pair)
    else:
        key = json.dumps(pair, ensure_ascii=False)
    return key, {"office": pair[0], "territory": pair[1], "holders": holders, "acting": []}


def named(
    ledger: Ledger, kind: str | tuple[str, ...] | None, values: Sequence[str | tuple[str, str]], *, query: Select[Any],
) -> tuple[Item, ...]:
    aliases = func.json_each(ALIASES).table_valued("value")
    key, alias = (tuple_(E.kind, E.key), tuple_(E.kind, aliases.c.value)) if isinstance(kind, tuple) else (E.key, aliases.c.value)
    return ledger.entities(kind=kind, query=query.add_columns(type_coerce(
        func.json_group_array(aliases.c.value).filter(aliases.c.value.is_not(None)), JSON,
    ).label("matches")).outerjoin(aliases, alias.in_(values)).where(or_(
        key.in_(values), aliases.c.value.is_not(None),
    )).group_by(E.id))


def exact_names(query: Select[Any], values: list[str]) -> Select[Any]:
    requested = func.json_each(literal(values, type_=JSON)).table_valued("value")
    aliases = func.json_each(ALIASES).table_valued("value")
    key = query.selected_columns.key
    return query.join_from(key.table, requested, or_(
        key == requested.c.value,
        requested.c.value.in_(select(aliases.c.value).correlate_except(aliases)),
    )).add_columns(requested.c.value.label("requested"))


def resolve_names(
    ledger: Ledger, requested: dict[str, set[str]], rows: Rows, *, reforms: set[str] | None = None,
    visible: Callable[[Sequence[Item]], Sequence[Item]] | None = None,
) -> Resolved:
    """Resolve each spelling once. Only unresolved compound titles need territory prefixes."""
    seats = requested.pop("incumbency", set())
    titles = requested.pop("office", set()) | seats
    resolved = match_names(ledger, {"office": titles}, rows)
    changing = {resolved["office", name][0] for name in reforms or ()}
    direct = {value for value in seats if not resolved["office", value][1]}
    if direct and "incumbency" in rows:
        for row in ledger.entities(kind="incumbency", query=ENTITY_ROWS.with_only_columns(
            E.id, E.key, PAIR_DATA if visible is None else E.data,
        ).where(E.key.in_(direct))):
            rows["incumbency"][row["key"]] = row
    prefixes = office_prefixes(ledger, direct - rows.get("incumbency", {}).keys(), rows, changing)
    requested.setdefault("territory", set()).update(prefix for pairs in prefixes.values() for _, prefix in pairs)
    resolved.update(match_names(ledger, requested, rows))
    territories: dict[str, set[str]] = {key: set() for value in seats for key in resolved["office", value][1]
                                        if rows["office"][key]["external"] and key not in changing}
    if territories:
        incumbencies = ledger.entities(kind="incumbency", query=ENTITY_ROWS.with_only_columns(E.id, PAIR_DATA).where(
            E.data["office"].as_string().in_(territories), E.data["territory"].as_string() != "",
        ))
        for row in visible(incumbencies) if visible else incumbencies:
            territories[row["data"]["office"]].add(row["data"]["territory"])
    derived: set[str] = set()
    for value in seats:
        exact = resolved["office", value][1]
        pairs = {(office, territory) for office, prefix in prefixes.get(value, [])
                 for territory in resolved["territory", prefix][1]}
        if exact:
            pairs.update((key, "") for key in exact)
        elif value in rows.get("incumbency", {}):
            data = rows["incumbency"][value]["data"]
            pairs.add((data["office"], data["territory"]))
        key, result = seat_result(value, pairs, exact, territories)
        if visible is None and result["status"] == "resolved":
            derived.add(key)
        resolved["incumbency", value] = key, result
    # Raw keys, including misses, have already been probed together above.
    derived.difference_update(direct)
    if derived and "incumbency" in rows:
        for row in ledger.entities(kind="incumbency", query=ENTITY_ROWS.with_only_columns(E.id, E.key).where(E.key.in_(derived))):
            rows["incumbency"][row["key"]] = row
    return resolved


def office_prefixes(ledger: Ledger, values: set[str], rows: Rows, changing: set[str]) -> dict[str, list[tuple[str, str]]]:
    if not values or "office" not in rows:
        return {}
    offices = rows["office"]
    names = func.json_each(literal(list(values), type_=JSON)).table_valued("value")
    aliases = func.json_each(ALIASES).table_valued("value")
    suffix = select(names.c.value).where(or_(
        func.substr(names.c.value, -func.length(E.key)) == E.key,
        select(aliases.c.value).where(func.substr(names.c.value, -func.length(aliases.c.value)) == aliases.c.value)
        .correlate_except(aliases).exists(),
    )).correlate_except(names).exists()
    offices.update((r["key"], r) for r in ledger.entities(kind="office", query=OFFICE_ROWS.where(
        E.data["external"].as_boolean().is_(True), E.key.not_in(offices.keys()), suffix)))
    titles = [(key, title) for key, row in offices.items() if row["external"] or key in changing
              for title in dict.fromkeys([key, *row["aliases"]]) if title]
    return {value: [(key, value[:-len(title)]) for key, title in titles if value.endswith(title)] for value in values}


def match_names(ledger: Ledger, requested: dict[str, set[str]], rows: Rows) -> Resolved:
    matches: dict[tuple[str, str], Item] = {(kind, name): {} for kind, names in requested.items() for name in names}
    kinds = tuple(kind for kind, names in requested.items() if names and kind in rows)
    if kinds:
        query = OFFICE_ROWS if "office" in requested else ENTITY_ROWS.with_only_columns(E.id, E.key, ALIASES)
        values = [(kind, name) for kind in kinds for name in requested[kind]]
        for row in named(ledger, kinds, values, query=query.add_columns(E.kind)):
            kind, key = row["kind"], row["key"]
            rows[kind][key] = row
            for value in requested[kind].intersection([key, *row.pop("matches")]):
                matches[kind, value][key] = row["aliases"]
    return {(kind, name): (next(iter(found)) if len(found) == 1 else name, found) for (kind, name), found in matches.items()}


def seat_result(
    value: str, pairs: set[tuple[str, str]], exact: Item, territories: dict[str, set[str]],
) -> tuple[str, Item]:
    if territories.keys() & exact.keys():
        choices = sorted({name for key in exact for name in territories.get(key, ())})
        return value, {"status": "territory_required", "territories": choices, "pairs": []}
    if len(pairs) == 1:
        key, vacancy = incumbency_record(next(iter(pairs)), [])
        return key, {"status": "resolved", "vacancy": vacancy}
    return value, {
        "status": "territory_required" if pairs else "office_not_found",
        "territories": sorted({territory for _, territory in pairs}),
        "pairs": [{"office": office, "territory": territory} for office, territory in sorted(pairs)],
    }


def owners(kind: str, value: str, names: Mapping[str, Mapping[str, Sequence[str]]]) -> dict[str, Sequence[str]]:
    """Every entry of this kind whose key is the value or whose aliases list it."""
    return {key: aliases for key, aliases in names.get(kind, {}).items() if value == key or value in aliases}


CHIEF_OFFICE = "内阁首辅"
CHIEF = incumbency_record((CHIEF_OFFICE, ""), [])[0]


def cabinet_members(
    ledger: Ledger, rows: Rows, records: dict[tuple[str, str], Item], cabinet: set[str], incoming: set[str],
) -> tuple[Counter[str], dict[str, list[str]]]:
    """Count concurrent posts once; include seats of offices about to enter the cabinet."""
    offices = rows["office"]
    members: Counter[str] = Counter()
    cabinet.update(row["key"] for row in ledger.entities(kind="office", query=ENTITY_ROWS.with_only_columns(E.key).where(
        E.key.not_in(offices.keys() | {CHIEF_OFFICE}), E.data["department"].as_string() == "内阁",
    )))
    by_office: dict[str, list[str]] = {title: [] for title in cabinet | incoming}
    seats = {key: row for (kind, key), row in records.items() if kind == "incumbency"}
    for row in ledger.entities(kind="incumbency", query=ENTITY_ROWS.with_only_columns(E.key, E.id, E.data).where(
        E.key.not_in(seats), or_(E.key == CHIEF, E.data["office"].as_string().in_(by_office)),
    )):
        seats[row["key"]] = records["incumbency", row["key"]] = row
        rows["incumbency"][row["key"]] = row
    for key, row in seats.items():
        data = row["data"]
        title = data["office"]
        if title in by_office:
            by_office[title].append(key)
        if title in cabinet:
            members.update(person for role in APPOINTMENT_ROLES for person in data[role])
    return members, by_office


def held_by(people: BindParameter[str]) -> ColumnElement[bool]:
    return or_(*(
        select(members.c.value).where(members.c.value.in_(people)).exists()
        for role in APPOINTMENT_ROLES
        for members in [func.json_each(E.data[role]).table_valued("value")]
    ))
