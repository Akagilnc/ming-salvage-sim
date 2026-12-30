"""Deterministic entity × field rules; prose and intent are never inspected."""

import math
from collections.abc import Callable, Mapping, Sequence
from difflib import get_close_matches
from typing import Any, cast

from pydantic import ValidationError
from sqlalchemy import JSON, LargeBinary, Select, case, cast as sql_cast, func, literal, or_, select, true

from ming.ledger import ENTITY_COLUMNS as E, ENTITY_ROWS, Entity, Item, Ledger
from ming.middle.appointments import (
    ALIASES, APPOINTMENT_ROLES, CATALOGUE_KINDS, OFFICE_ROWS, catalogue, incumbency_record, office_pairs, office_resolution,
    named, reference_rows,
)
from ming.middle.calendar import CAPITAL
from ming.middle.declaration import FIELD_SCHEMAS, Change, Declaration, Fact
from ming.middle.fiscal import OUTPUT_METRICS
from ming.middle.money import check_money, money_amounts as money_amounts
from ming.middle.fields import FIELDS_BY_KIND, fail as fail, field_values as field_values
from ming.middle.opening import REFERENCES
from ming.middle.travel import SPEEDS
Names = dict[str, dict[str, list[str]]]
CANDIDATE_LIMIT = 5
# The great region around the capital is no whereabouts: 京师 and 北直隶 are told apart.
CAPITAL_REGION, CAPITAL_TERRITORIES = "北直隶 / 京师", [CAPITAL, "北直隶"]


def matching_names(names: Select[Any], queries: list[str]) -> Select[Any]:
    """A few candidates within the caller's already visible names; never auto-resolve."""
    aliases = func.json_each(names.selected_columns.aliases).table_valued("value")
    requested = func.json_each(literal(queries, type_=JSON)).table_valued("value")
    return names.where(select(requested.c.value).where(requested.c.value != "", or_(
        func.instr(names.selected_columns.key, requested.c.value) > 0,
        select(aliases.c.value).where(func.instr(aliases.c.value, requested.c.value) > 0).correlate_except(aliases).exists(),
    )).correlate_except(requested).exists()).limit(CANDIDATE_LIMIT)


def matching_offices(
    names: Select[Any], key: str, *,
    ledger: Ledger, prepare: Callable[[Select[Any]], Select[Any]] | None = None,
) -> Names:
    """Fuzzy fallback after the shared substring selector found no offices."""
    aliases = func.json_each(ALIASES).table_valued("value")
    prefix = ledger.read(names.where(E.kind == "territory").with_only_columns(func.max(func.max(*(
        case((func.instr(literal(key), label) == 1, func.length(sql_cast(label, LargeBinary))), else_=0)
        for label in (E.key, aliases.c.value)
    ))).label("length"), maintain_column_froms=True).outerjoin(aliases, true()).order_by(None))[0]["length"] or 0
    key = key.encode("utf-8")[prefix:].decode("utf-8")
    office_keys = ledger.read(names.where(E.kind == "office").with_only_columns(E.key))
    selected = get_close_matches(key, (row["key"] for row in office_keys), n=CANDIDATE_LIMIT, cutoff=0.5)
    query = names.where(E.kind == "office", E.key.in_(selected))
    values = catalogue(ledger.read(prepare(query) if prepare else query)).get("office", {}) if selected else {}
    return {"office": {name: values[name] for name in selected}} if selected else {}


def owned(kind: str, found: Mapping[str, Sequence[str]]) -> dict[str, Any]:
    """The entries owning a rejected name, all of them, or the catalogue to search when none does."""
    return {kind: found} if found else {"catalogue": kind}


def name_expected(ledger: Ledger, kind: str | tuple[str, ...], value: str) -> dict[str, Any]:
    """Every owner of the name; failing that a few candidates, under all the kinds when the field takes several."""
    if isinstance(kind, str) and kind not in CATALOGUE_KINDS:
        return owned(kind, {row["key"]: row["aliases"] for row in reference_rows(ledger, kind, value)})
    query = ENTITY_ROWS.with_only_columns(E.kind, E.key, ALIASES).where(
        E.kind.in_((kind,) if isinstance(kind, str) else kind), E.key != CAPITAL_REGION)
    if owners := named(ledger, None, value, query=query):
        return catalogue(owners)
    found = catalogue(ledger.read(matching_names(query, [value])))
    return (found or {"status": "not_found", "tool": "read_records"}) if isinstance(kind, str) else {"catalogue": kind, **found}


def reference_key(ledger: Ledger, kind: str, value: str, facts: Sequence[Fact] = ()) -> str | None:
    if kind == "incumbency":
        if pair := office_resolution(office_pairs(ledger, value, facts)):
            value = incumbency_record(pair, [])[0]
    rows = reference_rows(ledger, kind, value)
    if len(rows) == 1:
        return rows[0]["key"]
    # Explicit creations and first appointments are not in the ledger yet.
    if any(f.entity_type == kind and f.entity == value and (f.create or kind == "incumbency") for f in facts):
        return value
    return None


def require_reference(
    ledger: Ledger, pair: tuple[str, str], path: str, action: str, facts: Sequence[Fact] = (),
) -> str:
    key = reference_key(ledger, *pair, facts)
    if key is None:
        fail(path, pair[1], name_expected(ledger, *pair), action)
    return key


def require_location(ledger: Ledger, place: tuple[tuple[str, ...], str], path: str, facts: Sequence[Fact]) -> str:
    """A person is in a great region or, one level finer, in one of its territories."""
    kinds, value = place
    key = next((key for kind in kinds if (key := reference_key(ledger, kind, value, facts))), None)
    if key == CAPITAL_REGION:
        fail(path, value, {"territory": CAPITAL_TERRITORIES},
             "人的所在分写：在京城写京师，在京外写北直隶或其下府州县正名，重交整份。")
    if key is None:
        fail(path, value, name_expected(ledger, *place), REFERENCE_ACTION)
    return key


def check_rules(out: Declaration, ledger: Ledger) -> None:
    for i, fact in enumerate(out.facts):
        if fact.audience == "personal" and (fact.entity_type != "person" or not fact.affair or fact.changes):
            fail(f"facts[{i}].audience", fact.audience, {"entity_type": "person", "affair": "required", "changes": []},
                 "本人见闻单记人物、所属事务和获知的文字；字段变动另记 world 实况。")
        if fact.affair is not None:
            require_reference(ledger, ("affair", fact.affair), f"facts[{i}].affair",
                              "事务正名用 read_records 查 affair，或在本份先 create 该事务，重交整份。", out.facts)
        chief: Item = ledger.entities(kind="office", key="内阁首辅", query=OFFICE_ROWS)[0]["data"] if (
            fact.entity_type, fact.entity) == ("office", "内阁首辅") else {}
        for j, change in enumerate(fact.changes):
            if change.field in chief and (type(change.value) is not type(chief[change.field]) or change.value != chief[change.field]):
                fail(f"facts[{i}].changes[{j}].value", change.value, chief[change.field],
                     "内阁首辅固定为内阁单员京官，删除该项变更，重交整份。")
            if recipient := change.counterpart:
                recipient.entity = require_reference(
                    ledger, (recipient.entity_type, recipient.entity), f"facts[{i}].changes[{j}].counterpart.entity",
                    "按 expected 类别用 read_records 查正名或参考候选填写收方正名，重交整份；不必另交收方 fact。", out.facts,
                )


REFERENCE_ACTION = "按 expected 类别用 read_records 查正名或参考候选填写 value，重交整份。确无该实体不得换成另一实体。"
MEMBER_ACTION = "people 里的名字用 read_records 查 person 正名，重交整份。确无此人不得换成另一人。"


def check_changes(fact: Fact, index: int) -> None:
    """Check the submitted fields and values before looking up any references."""
    fields = FIELDS_BY_KIND[fact.entity_type]
    seen = [change.field for change in fact.changes if change.field != "taels"]
    if len(set(seen)) != len(seen):
        fail(f"facts[{index}].changes", [field for field in seen if seen.count(field) > 1],
             "每个字段只出现一次", "删掉重名的字段变更，重交整份，不能静默丢项。")
    for j, change in enumerate(fact.changes):
        path = f"facts[{index}].changes[{j}]"
        if change.field not in fields:
            fail(path + ".field", change.field, sorted(fields), "field 改成 expected 里的字段名，重交整份。")
        value = change.value
        if schema := FIELD_SCHEMAS.get((fact.entity_type, change.field)):
            try:
                schema.model_validate(value)
            except ValidationError:
                fail(path + ".value", value, schema.model_json_schema(),
                     f"按 expected 的 schema 修正 {change.field}，重交整份。")
        if fields[change.field].numeric and (type(value) not in (int, float)
                or (type(value) is float and not math.isfinite(value))):
            fail(path + ".value", value, "有限数字", "把这个字段改成有限数字，重交整份。")
        if (fact.entity_type, change.field) == ("person", "departure_day") and type(value) is not int:
            fail(path + ".value", value, "整数", "启程日交整数，重交整份。")
        if change.field == "travel_speed" and value not in (speeds := list(SPEEDS)):
            fail(path + ".value", value, speeds, "行速用 expected 中的档名，重交整份。")
        if (fact.entity_type, change.field) == ("building", "output_metric") and value not in OUTPUT_METRICS:
            fail(path + ".value", value, OUTPUT_METRICS, "output_metric 改成 expected 里的计量，重交整份。")
        check_reference_value(fact.entity_type, change, path + ".value")
        check_money(fact, change, path)


def check_reference_value(entity_type: str, change: Change, path: str) -> None:
    value = change.value
    if change.field == "aliases" or (entity_type == "incumbency" and change.field in APPOINTMENT_ROLES):
        if not isinstance(value, list) or not all(isinstance(p, str) for p in cast(list[Any], value)):
            fail(path, change.value, {"type": "array", "items": {"type": "string"}}, f"{change.field} 写完整名称列表，重交整份。")
    elif not isinstance(value, str) and (kind := REFERENCES.get((entity_type, change.field))):
        fail(path, value, {"catalogue": kind}, REFERENCE_ACTION)


def check_journey(
    route: tuple[str, float] | tuple[str, None] | None, fact: Fact, path: str, person: Entity, changes: Item,
) -> tuple[str, float] | None:
    if route is not None and route[1] is None:
        fail(path + ".location", route[0], {"origin": person.data["location"], "distance": "required"},
             "账本缺本程里程，无法计算到达日，重交整份。")
    if route is not None and "departure_day" not in changes:
        fail(path + ".departure_day", None, {"field": "departure_day", "type": "integer"},
             "本条启程缺启程日；按戏文补交 departure_day 字段，重交整份。")
    return route


def check_chief(fact: Fact, index: int, eligible: set[str]) -> None:
    for j, change in enumerate(fact.changes):
        for k, person in enumerate(change.value):
            if person not in eligible:
                fail(f"facts[{index}].changes[{j}].value[{k}]", person, sorted(eligible),
                     "首辅须为在任阁臣；可在同份声明中先任大学士，再任首辅。重交整份。")
