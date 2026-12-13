"""Exact catalogue references and current appointments, independent of people."""

import json
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from sqlalchemy import JSON, Select, case, func, or_, select, tuple_, type_coerce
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
    # Recovery of a new seat has the archived key but no ledger row yet.
    if isinstance(pair, str):
        key = pair
        office, territory = json.loads(key)
    else:
        key = json.dumps(pair, ensure_ascii=False)
        office, territory = pair
    return key, {"office": office, "territory": territory, "holders": holders, "acting": []}


def named(
    ledger: Ledger, kind: str | None, value: str | list[str],
    *, aliases_only: bool = False, query: Select[Any],
) -> tuple[Item, ...]:
    values = [value] if isinstance(value, str) else value
    aliases = func.json_each(ALIASES).table_valued("value")
    query = query.join(aliases, aliases.c.value.in_(values), isouter=not aliases_only)
    if not aliases_only:
        query = query.where(or_(E.key.in_(values), aliases.c.value.is_not(None)))
    return ledger.entities(kind=kind, query=query.add_columns(type_coerce(
        func.json_group_array(aliases.c.value).filter(aliases.c.value.is_not(None)), JSON,
    ).label("matches")).group_by(E.id))


# None is a missing external territory; the empty string is a complete capital appointment.
type OfficeMatches = frozenset[tuple[str, str | None]]


@dataclass
class NameIndex:
    spellings: dict[str, dict[str, list[Item]]] = field(default_factory=dict[str, dict[str, list[Item]]])
    resolved: dict[OfficeMatches, Item] = field(default_factory=dict[OfficeMatches, Item])


def index_matches(
    kind: str, values: Iterable[str], lookup: Callable[[str, list[str]], Sequence[Item]], names: References | None,
    *, index: NameIndex | None = None,
) -> dict[str, list[Item]]:
    """Index complete searches (including misses), not keys seen only through an alias."""
    matches: dict[str, list[Item]] = {} if index is None else index.spellings.setdefault(kind, {})
    pending = set(values) - matches.keys()
    if not pending:
        return matches
    matches.update((value, []) for value in pending)
    for row in lookup(kind, list(pending)):
        for value in {row["key"], *row.get("matches", ())} & pending:
            matches[value].append(row)
        if names is not None:
            # A different alias can lead back to an already loaded appointment row.
            names.rows.setdefault((kind, row["key"]), row)
    if names is not None:
        for value in pending:
            if (kind, value) in names.rows:
                continue
            found = matches[value]
            names.aliases[kind, value] = found[0]["key"] if len(found) == 1 else value
            if len(found) > 1 and kind not in CATALOGUE_KINDS:
                names.ambiguous[kind, value] = {row["key"]: row["aliases"] for row in found}
    return matches


def seat_matches(
    ledger: Ledger, keys: Iterable[str], index: NameIndex | None, *, pairs_only: bool = False,
) -> dict[str, list[Item]]:
    """Directory keys and resolved titles address the same row within one page."""
    query = ENTITY_ROWS.with_only_columns(E.key, PAIR_DATA) if pairs_only else SEAT_ROWS
    return index_matches("incumbency", keys, lambda kind, pending: ledger.entities(
        kind=kind, query=query.where(E.key.in_(pending)),
    ), None, index=index)


def office_pairs(
    ledger: Ledger, values: set[str], *, names: References | None = None, index: NameIndex | None = None,
    pairs_only: bool = False,
) -> dict[str, OfficeMatches]:
    """Match titles, stored seat keys and qualified names to their full sets of candidates."""
    suffixes = {value[i:] for value in values for i in range(len(value))}
    offices = partial(named, ledger, query=OFFICE_ROWS if names is not None else OFFICE_NAMES)
    titles = index_matches("office", suffixes, offices, names, index=index)
    missing = {value for value in values if not titles.get(value)}
    stored = seat_matches(ledger, missing, index, pairs_only=pairs_only) if missing else {}
    seats = {key: stored[key][0] for key in missing if stored[key]}
    missing.difference_update(seats)
    if names is not None:
        # A bare title is not a stored seat key, even when it lacks a territory.
        names.aliases.update((("incumbency", key), key) for key in values if key not in seats)
        names.rows.update((("incumbency", key), row) for key, row in seats.items())
    prefixes: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for value in missing:
        for i in range(1, len(value)):
            for office in titles.get(value[i:], ()):
                if office["external"]:
                    prefixes[value[:i]].append((value, office["key"]))
    pairs: dict[str, set[tuple[str, str | None]]] = defaultdict(set)
    for value in values:
        pairs[value].update((row["key"], None if row["external"] else "") for row in titles.get(value, ()))
    for value, seat in seats.items():
        pairs[value].add((seat["data"]["office"], seat["data"]["territory"]))
    if prefixes:
        territories = partial(named, ledger, query=ENTITY_ROWS.with_only_columns(E.id, E.key))
        locations = index_matches("territory", prefixes, territories, names, index=index)
        for name, candidates in prefixes.items():
            for value, key in candidates:
                pairs[value].update((key, row["key"]) for row in locations[name])
    return {value: frozenset(pairs[value]) for value in values}


OFFICE_NAMES = ENTITY_ROWS.with_only_columns(E.id, E.key, E.data["external"].as_boolean().label("external"))
OFFICE_ROWS = OFFICE_NAMES.add_columns(
    type_coerce(func.json_object(
        "multiple", E.data["multiple"].as_boolean(), "department", E.data["department"].as_string(),
    ), JSON).label("data"),
)
SEAT_ROWS = ENTITY_ROWS.with_only_columns(E.id, E.key, E.data)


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
            E.data["office"].as_string().in_([office for office, _ in matches])
        ))
        return {"status": "territory_required", "territories": sorted({
            row["data"]["territory"] for row in (visible(incumbencies) if visible else incumbencies)
        }), "pairs": []}
    return {
        "status": "territory_required" if pairs else "office_not_found",
        "territories": sorted({territory for _, territory in pairs}),
        "pairs": [{"office": office, "territory": territory} for office, territory in sorted(pairs)],
    }


def owners(kind: str, value: str, names: Mapping[str, Mapping[str, Sequence[str]]]) -> dict[str, Sequence[str]]:
    """Every entry of this kind whose key is the value or whose aliases list it."""
    return {key: aliases for key, aliases in names.get(kind, {}).items() if value == key or value in aliases}


# Only imported kinds and the two kinds created by declarations are addressable.
imported = E.id.table.alias("imported").c
REFERENCE_ROWS = ENTITY_ROWS.with_only_columns(E.id, E.kind, E.key, ALIASES).where(or_(
    E.kind.in_(("affair", "decree")), E.source != "",
    select(imported.id).where(imported.kind == E.kind, imported.source != "").exists(),
))


@dataclass
class References:
    """Canonical rows and name resolutions of one candidate, including misses."""
    ledger: Ledger
    rows: dict[tuple[str, str], Item]
    seats: dict[str, Item] = field(default_factory=dict[str, Item])
    aliases: dict[tuple[str, str], str] = field(default_factory=dict[tuple[str, str], str])
    ambiguous: dict[tuple[str, str], dict[str, list[str]]] = field(
        default_factory=dict[tuple[str, str], dict[str, list[str]]],
    )

    def resolve(self, pairs: Iterable[tuple[str, str]]) -> list[str]:
        requested = list(pairs)
        pending = {pair for pair in requested if pair not in self.rows and pair not in self.aliases}
        if pending:
            for row in self.ledger.read(REFERENCE_ROWS.where(tuple_(E.kind, E.key).in_(pending))):
                self.rows[row["kind"], row["key"]] = row
        missing: dict[str, list[str]] = defaultdict(list)
        for kind, value in pending - self.rows.keys():
            if kind in {"affair", "decree", "incumbency"}:
                self.aliases[kind, value] = value
            else:
                missing[kind].append(value)
        for kind, values in missing.items():
            aliases = partial(named, self.ledger, query=REFERENCE_ROWS, aliases_only=True)
            index_matches(kind, values, aliases, self)
        return [self.aliases.get(pair, pair[1]) for pair in requested]


def cabinet_office(key: str, data: Item) -> bool:
    return key != "内阁首辅" and data.get("department") == "内阁"


def cabinet_members(records: dict[tuple[str, str], Item]) -> set[str]:
    """Derive eligible members from the caller's current appointment snapshot."""
    offices = {key for (kind, key), row in records.items() if kind == "office" and cabinet_office(key, row["data"])}
    return {person for (kind, _), row in records.items() if kind == "incumbency" and row["data"]["office"] in offices
            for role in APPOINTMENT_ROLES for person in row["data"][role]}


def held_by(people: BindParameter[str]) -> ColumnElement[bool]:
    return or_(*(
        select(members.c.value).where(members.c.value.in_(people)).exists()
        for role in APPOINTMENT_ROLES
        for members in [func.json_each(E.data[role]).table_valued("value")]
    ))
