"""Deterministic entity × field rules; prose and intent are never inspected."""

import json
import math
from collections.abc import Callable, Mapping, Sequence
from difflib import get_close_matches
from typing import Any, Never

from pydantic_ai import ModelRetry
from sqlalchemy import JSON, LargeBinary, Select, case, cast as sql_cast, func, literal, or_, select, true
from sqlalchemy.sql.elements import ColumnElement

from ming.ledger import ENTITY_COLUMNS as E, ENTITY_ORDER, ENTITY_ROWS, Entity, Item, Ledger
from ming.middle.appointments import ALIASES, CATALOGUE_KINDS, CHIEF_OFFICE, Resolved, Rows, catalogue
from ming.middle.declaration import Declaration, Fact
from ming.middle.fiscal import WAN, current_paid, has_obligation, obligation
from ming.middle.fields import FIELDS
from ming.middle.travel import SPEEDS
Names = dict[str, dict[str, list[str]]]
CANDIDATE_LIMIT = 5


def contains_name(names: Select[Any], value: ColumnElement[Any]) -> ColumnElement[bool]:
    aliases = func.json_each(names.selected_columns.aliases).table_valued("value")
    return (value != "") & or_(
        func.instr(names.selected_columns.key, value) > 0,
        select(aliases.c.value).where(func.instr(aliases.c.value, value) > 0).correlate_except(aliases).exists(),
    )


def matching_names(names: Select[Any], queries: list[str]) -> Select[Any]:
    """A few candidates within the caller's already visible names; never auto-resolve."""
    requested = func.json_each(literal(queries, type_=JSON)).table_valued("value")
    return names.where(select(requested.c.value).where(contains_name(names, requested.c.value)).correlate_except(requested).exists()).limit(CANDIDATE_LIMIT)


def matching_offices(
    names: Select[Any], keys: list[str], *, ledger: Ledger, prepare: Callable[[Select[Any]], Select[Any]] | None = None,
) -> dict[str, Names]:
    """Up to five visible candidates per spelling; fuzzy match only the remaining misses."""
    offices = names.where(E.kind == "office")
    requested = func.json_each(literal(keys, type_=JSON)).table_valued("value")
    ranked = offices.join(requested, contains_name(names, requested.c.value)).with_only_columns(
        requested.c.value.label("name"), E.key,
        func.row_number().over(partition_by=requested.c.value, order_by=ENTITY_ORDER).label("rank"),
    ).order_by(None).subquery()
    selected: dict[str, list[str]] = {key: [] for key in keys}
    for row in ledger.read(select(ranked).where(ranked.c.rank <= CANDIDATE_LIMIT).order_by(ranked.c.rank)):
        selected[row["name"]].append(row["key"])
    if missing := [key for key in keys if not selected[key]]:
        aliases = func.json_each(ALIASES).table_valued("value")
        requested = func.json_each(literal(missing, type_=JSON)).table_valued("value")
        prefixes = names.where(E.kind == "territory").join(requested, true()).outerjoin(aliases, true()).with_only_columns(
            requested.c.value.label("name"), func.max(func.max(*(
                case((func.instr(requested.c.value, label) == 1, func.length(sql_cast(label, LargeBinary))), else_=0)
                for label in (E.key, aliases.c.value)
            ))).label("length"),
        ).group_by(requested.c.value).order_by(None)
        lengths = {r["name"]: r["length"] for r in ledger.read(prefixes)}
        titles = [row["key"] for row in ledger.read(offices.with_only_columns(E.key))]
        for key in missing:
            selected[key] = get_close_matches(key.encode()[lengths.get(key, 0):].decode(), titles, n=CANDIDATE_LIMIT, cutoff=0.5)
    candidates = {name for group in selected.values() for name in group}
    query = offices.where(E.key.in_(candidates))
    values = catalogue(ledger.read(prepare(query) if prepare else query)).get("office", {}) if candidates else {}
    return {key: {"office": {name: values[name] for name in group}} if group else {} for key, group in selected.items()}


def owned(kind: str, found: Mapping[str, Sequence[str]]) -> dict[str, Any]:
    """The entries owning a rejected name, all of them, or the catalogue to search when none does."""
    return {kind: found} if found else {"catalogue": kind}


def name_expected(
    ledger: Ledger, kind: str, value: str, rows: Rows, found: Item,
) -> dict[str, Any]:
    if kind not in CATALOGUE_KINDS:
        return owned(kind, {} if kind == "incumbency" else found)
    not_found = {"status": "not_found", "tool": "read_records"}
    if kind not in rows:
        return not_found
    query = ENTITY_ROWS.where(E.kind == kind).with_only_columns(E.kind, E.key, ALIASES)
    return catalogue(ledger.read(matching_names(query, [value]))) or not_found


def fail(field: str, value: object, expected: object, how: str) -> Never:
    raise ModelRetry(json.dumps({
        "field": field, "current": value, "expected": expected, "action": how,
    }, ensure_ascii=False))


def check_rules(ledger: Ledger, out: Declaration, rows: Rows, resolved: Resolved) -> None:
    for i, fact in enumerate(out.facts):
        if fact.audience == "personal" and (fact.entity_type != "person" or not fact.affair or fact.changes):
            fail(f"facts[{i}].audience", fact.audience, {"entity_type": "person", "affair": "required", "changes": []},
                 "本人见闻单记人物、所属事务和获知的文字；字段变动另记 world 实况。")
        if fact.affair is not None and fact.affair not in rows.get("affair", {}):
            fail(f"facts[{i}].affair", fact.affair, owned("affair", {}),
                 "事务正名用 read_records 查 affair，或在本份先 create 该事务，重交整份。")
        seen = [change.field for change in fact.changes
                if (fact.entity_type, change.field) != ("account", "taels")]
        if len(set(seen)) != len(seen):
            fail(f"facts[{i}].changes", [field for field in seen if seen.count(field) > 1],
                 "每个字段只出现一次", "删掉重名的字段变更，重交整份，不能静默丢项。")
        for j, change in enumerate(fact.changes):
            if (fact.entity_type, fact.entity) == ("office", CHIEF_OFFICE) and change.field in {"department", "external", "multiple"}:
                expected = rows["office"][CHIEF_OFFICE][change.field]
                if type(change.value) is not type(expected) or change.value != expected:
                    fail(f"facts[{i}].changes[{j}].value", change.value, expected,
                         "内阁首辅固定为内阁单员京官，删除该项变更，重交整份。")
            if FIELDS[fact.entity_type, change.field].numeric and (type(change.value) not in (int, float)
                   or (type(change.value) is float and not math.isfinite(change.value))):
                fail(f"facts[{i}].changes[{j}].value", change.value, "有限数字",
                     "把这个字段改成有限数字，重交整份。")
            if (fact.entity_type, change.field) == ("person", "departure_day") and type(change.value) is not int:
                fail(f"facts[{i}].changes[{j}].value", change.value, "整数", "启程日交整数，重交整份。")
        check_money(ledger, fact, rows, resolved, i)


def check_journey(
    route: tuple[str, float] | tuple[str, None] | None, fact: Fact, path: str, person: Entity, changes: Item,
) -> tuple[str, float] | None:
    if route is not None and route[1] is None:
        fail(path + ".location", route[0], {"origin": person.data["location"], "distance": "required"},
             "账本缺本程里程，无法计算到达日，重交整份。")
    if route is not None and "departure_day" not in changes:
        fail(path + ".departure_day", None, {"field": "departure_day", "type": "integer"},
             "本条启程缺启程日；按戏文补交 departure_day 字段，重交整份。")
    for j, change in enumerate(fact.changes):
        if change.field == "travel_speed" and change.value not in list(SPEEDS):
            fail(f"{path}.changes[{j}].value", change.value, list(SPEEDS), "行速用 expected 中的档名，重交整份。")
    return route


def check_chief(fact: Fact, index: int, eligible: Mapping[str, int]) -> None:
    for j, change in enumerate(fact.changes):
        for k, person in enumerate(change.value):
            if not eligible.get(person):
                fail(f"facts[{index}].changes[{j}].value[{k}]", person, sorted(p for p in eligible if eligible[p]),
                     "首辅须为在任阁臣；可在同份声明中先任大学士，再任首辅。重交整份。")


def check_money(ledger: Ledger, fact: Fact, rows: Rows, resolved: Resolved, index: int) -> None:
    for j, change in enumerate(fact.changes):
        path = f"facts[{index}].changes[{j}]"
        if (fact.entity_type, change.field) != ("account", "taels"):
            if change.counterpart is not None:
                fail(path + ".counterpart", change.counterpart.model_dump(), "省略",
                     "删掉 counterpart。它只属于账户 taels，重交整份。")
            continue
        if change.counterpart is None:
            if change.value < 0:
                fail(path + ".counterpart", None, {"entity_type": list(rows), "entity": "收方正名"}, "支出补上 counterpart 收方，重交整份。")
            continue
        kind = change.counterpart.entity_type
        change.counterpart.entity, found = resolved[kind, change.counterpart.entity]
        if change.counterpart.entity not in rows.get(kind, {}):
            if kind not in rows:
                fail(path + ".counterpart.entity_type", kind, list(rows), "收方类型改成 expected，重交整份。")
            fail(path + ".counterpart.entity", change.counterpart.entity, name_expected(ledger, kind, change.counterpart.entity, rows, found),
                 "按 expected 类别用 read_records 查正名或参考候选填写收方正名，重交整份；不必另交收方 fact。")
        if kind in {"army", "fiscal"} and change.purpose is None:
            fail(path + ".purpose", None, ["补欠", "当月饷", "犒赏", "专项"],
                 "付给军队或财政科目的款补上 purpose，重交整份。")
        if change.value > 0:
            fail(path + ".value", change.value, "付方负数增减，加 counterpart 收方",
                 "有往来方的款改写到付方去；无出处收入用正数且省略 counterpart。重交整份。")


def money_amounts(
    fact: Fact, account: Entity, projected: dict[tuple[str, str], Item],
    limits: dict[tuple[str, str, str], float],
) -> Item:
    """Policy post-values set caps; the working account already has prior payments."""
    change = fact.changes[0]
    amount = -min(-change.value, max(0, account.data.get("taels", 0))) if change.value <= 0 else change.value
    reason = "balance" if amount != change.value else None
    recipient = (change.counterpart.entity_type, change.counterpart.entity) if change.counterpart else None
    row = projected.get(recipient) if recipient else None
    if (recipient is not None and row is not None and change.purpose in {"补欠", "当月饷"}
            and has_obligation(change.purpose, recipient[0], row["data"])):
        key = (*recipient, change.purpose)
        if key not in limits:
            limits[key] = max(0, row["data"].get("arrears", 0) if change.purpose == "补欠"
                              else obligation(recipient, projected) - current_paid(
                                  row["data"], projected[("calendar", "world")]["data"]
                              )) * WAN
        if -amount > limits[key]:
            reason = "obligation"
        amount = -min(-amount, limits[key])
        limits[key] += amount
    return {**field_values(fact, account.data, amount), "limit_reason": reason}


def field_values(
    fact: Fact,
    data: dict[str, Any],
    amount: float | None,
) -> dict[str, Any]:
    nominal = {c.field: c.value for c in fact.changes}
    actual = dict(nominal)
    if amount is not None:
        actual["taels"] = amount
    for field, value in actual.items():
        rule = FIELDS[fact.entity_type, field]
        if rule.mode == "delta" and (fact.entity_type, field) != ("account", "taels"):
            value += data.get(field, 0)
        if rule.bounds is not None:
            value = min(rule.bounds[1], max(rule.bounds[0], value))
        actual[field] = value
    if "payment_policy" in actual:
        actual["payment_policy"] = {key: min(1, max(0, value)) if key in {"factor", "defer"} else value
                                    for key, value in actual["payment_policy"].items()}
    changes = dict(actual)
    if fact.entity_type == "account" and "taels" in changes:
        changes["taels"] += data.get("taels", 0)
    return {"text": fact.text, "changes": changes, "nominal": nominal, "actual": actual, "audience": fact.audience}
