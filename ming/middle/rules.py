"""Deterministic entity × field rules; prose and intent are never inspected."""

import json
import math
from collections.abc import Callable, Mapping, Sequence
from difflib import get_close_matches
from typing import Any, Never

from pydantic_ai import ModelRetry
from sqlalchemy import JSON, LargeBinary, Select, case, cast as sql_cast, func, literal, or_, select, true

from ming.ledger import ENTITY_COLUMNS as E, ENTITY_ROWS, Entity, Item, Ledger
from ming.middle.appointments import ALIASES, CATALOGUE_KINDS, References, cabinet_members, cabinet_office, catalogue
from ming.middle.declaration import Declaration, Fact
from ming.middle.fiscal import WAN, current_paid, has_obligation, obligation
from ming.middle.fields import FIELDS, FIELDS_BY_KIND
from ming.middle.travel import SPEEDS, journey_route
Names = dict[str, dict[str, list[str]]]


def matching_names(
    names: Select[Any], queries: list[str], *,
    ledger: Ledger, prepare: Callable[[Select[Any]], Select[Any]] | None = None,
) -> Names:
    """A few candidates within the caller's already visible names; never auto-resolve."""
    aliases = func.json_each(names.selected_columns.aliases).table_valued("value")
    requested = func.json_each(literal(queries, type_=JSON)).table_valued("value")
    query = names.where(select(requested.c.value).where(requested.c.value != "", or_(
        func.instr(names.selected_columns.key, requested.c.value) > 0,
        select(aliases.c.value).where(func.instr(aliases.c.value, requested.c.value) > 0).correlate_except(aliases).exists(),
    )).correlate_except(requested).exists()).limit(5)
    return catalogue(ledger.read(prepare(query) if prepare else query))


def matching_offices(
    names: Select[Any], key: str, *,
    ledger: Ledger, prepare: Callable[[Select[Any]], Select[Any]] | None = None,
    office_keys: tuple[Item, ...],
) -> Names:
    """Fuzzy fallback after the shared substring selector found no offices."""
    aliases = func.json_each(ALIASES).table_valued("value")
    prefix = ledger.read(names.where(E.kind == "territory").with_only_columns(func.max(func.max(*(
        case((func.instr(literal(key), label) == 1, func.length(sql_cast(label, LargeBinary))), else_=0)
        for label in (E.key, aliases.c.value)
    ))).label("length"), maintain_column_froms=True).outerjoin(aliases, true()).order_by(None))[0]["length"] or 0
    key = key.encode("utf-8")[prefix:].decode("utf-8")
    selected = get_close_matches(key, (row["key"] for row in office_keys), n=5, cutoff=0.5)
    query = names.where(E.kind == "office", E.key.in_(selected))
    values = catalogue(ledger.read(prepare(query) if prepare else query)).get("office", {}) if selected else {}
    return {"office": {name: values[name] for name in selected}} if selected else {}


def owned(kind: str, found: Mapping[str, Sequence[str]]) -> dict[str, Any]:
    """The entries owning a rejected name, all of them, or the catalogue to search when none does."""
    return {kind: found} if found else {"catalogue": kind}


def name_expected(names: References, kind: str, value: str) -> dict[str, Any]:
    if kind not in CATALOGUE_KINDS:
        row = names.rows.get((kind, value))
        return owned(kind, {value: row.get("aliases", [])} if row else names.ambiguous.get((kind, value), {}))
    query = ENTITY_ROWS.with_only_columns(E.kind, E.key, ALIASES).where(E.kind == kind)
    return matching_names(query, [value], ledger=names.ledger) or {"status": "not_found", "tool": "read_records"}


def fail(field: str, value: object, expected: object, how: str) -> Never:
    raise ModelRetry(json.dumps({
        "field": field, "current": value, "expected": expected, "action": how,
    }, ensure_ascii=False))


def check_rules(out: Declaration, names: References) -> None:
    for i, fact in enumerate(out.facts):
        if fact.affair is not None and ("affair", fact.affair) not in names.rows:
            fail(f"facts[{i}].affair", fact.affair, name_expected(names, "affair", fact.affair),
                 "事务正名用 read_records 查 affair，或在本份先 create 该事务，重交整份。")
        seen = [change.field for change in fact.changes if change.field != "taels"]
        if len(set(seen)) != len(seen):
            fail(f"facts[{i}].changes", [field for field in seen if seen.count(field) > 1],
                 "每个字段只出现一次", "删掉重名的字段变更，重交整份，不能静默丢项。")
        for j, change in enumerate(fact.changes):
            if FIELDS[fact.entity_type, change.field].numeric and (type(change.value) not in (int, float)
                   or (type(change.value) is float and not math.isfinite(change.value))):
                fail(f"facts[{i}].changes[{j}].value", change.value, "有限数字",
                     "把这个字段改成有限数字，重交整份。")
            if (fact.entity_type, change.field) == ("person", "departure_day") and type(change.value) is not int:
                fail(f"facts[{i}].changes[{j}].value", change.value, "整数", "启程日交整数，重交整份。")
        check_money(fact, names, i)


def check_journey(distances: dict[str, Item], fact: Fact, path: str, person: Entity) -> tuple[str, float] | None:
    changes = {c.field: c.value for c in fact.changes}
    try:
        route = journey_route(distances, person.data, changes)
    except KeyError as exc:
        fail(path + ".location", exc.args[0], {"origin": person.data["location"], "distance": "required"},
             "账本缺本程里程，无法计算到达日，重交整份。")
    if route is not None and "departure_day" not in changes:
        fail(path + ".departure_day", None, {"field": "departure_day", "type": "integer"},
             "本条启程缺启程日；按戏文补交 departure_day 字段，重交整份。")
    for j, change in enumerate(fact.changes):
        if change.field == "travel_speed" and change.value not in list(SPEEDS):
            fail(f"{path}.changes[{j}].value", change.value, list(SPEEDS), "行速用 expected 中的档名，重交整份。")
    return route


def check_chief(
    fact: Fact, index: int, existing: dict[tuple[str, str], Item], before: Item, eligible: set[str] | None,
) -> set[str]:
    after = existing[fact.entity_type, fact.entity]["data"]
    if fact.entity_type == "office":
        changed = cabinet_office(fact.entity, before) != cabinet_office(fact.entity, after)
    else:
        office = after["office"]
        changed = before != after and cabinet_office(office, existing["office", office]["data"])
    if eligible is None or changed:
        eligible = cabinet_members(existing)
    if fact.entity_type == "incumbency" and after["office"] == "内阁首辅":
        for j, change in enumerate(fact.changes):
            for k, person in enumerate(change.value):
                if person not in eligible:
                    fail(f"facts[{index}].changes[{j}].value[{k}]", person, sorted(eligible),
                         "首辅须为在任阁臣；可在同份声明中先任大学士，再任首辅。重交整份。")
    return eligible


def check_money(fact: Fact, names: References, index: int) -> None:
    for j, change in enumerate(fact.changes):
        path = f"facts[{index}].changes[{j}]"
        if change.field != "taels":
            if change.counterpart is not None:
                fail(path + ".counterpart", change.counterpart.model_dump(), "省略",
                     "删掉 counterpart。它只属于 taels，重交整份。")
            continue
        if fact.entity_type == "affair":
            if change.counterpart is None or change.counterpart.entity_type != "army":
                fail(path + ".counterpart", change.model_dump()["counterpart"], {"entity_type": "army", "entity": "军队正名"},
                     "事务给散须填收饷军队，按 read_records 核对正名，重交整份。")
            if change.purpose != "补欠":
                fail(path + ".purpose", change.purpose, ["补欠"], "事务转付只报实散补欠，重交整份。")
        if change.counterpart is None:
            if change.value < 0:
                fail(path + ".counterpart", None, {"entity_type": list(FIELDS_BY_KIND), "entity": "收方正名"}, "支出补上 counterpart 收方，重交整份。")
            continue
        kind = change.counterpart.entity_type
        if kind not in FIELDS_BY_KIND and (kind, change.counterpart.entity) not in names.rows:
            fail(path + ".counterpart.entity_type", kind, list(FIELDS_BY_KIND), "收方类型改成 expected，重交整份。")
        if (kind, change.counterpart.entity) not in names.rows:
            fail(path + ".counterpart.entity", change.counterpart.entity, name_expected(names, kind, change.counterpart.entity),
                 "按 expected 类别用 read_records 查正名或参考候选填写收方正名，重交整份；不必另交收方 fact。")
        if kind in {"army", "fiscal"} and change.purpose is None:
            fail(path + ".purpose", None, ["补欠", "当月饷", "犒赏", "专项"],
                 "付给军队或财政科目的款补上 purpose，重交整份。")
        if change.value > 0:
            fail(path + ".value", change.value, "付方负数增减，加 counterpart 收方",
                 "有往来方的款改写到付方去；无出处收入用正数且省略 counterpart。重交整份。")


def money_amounts(
    fact: Fact, payer: Entity, projected: dict[tuple[str, str], Item],
    limits: dict[tuple[str, str, str], float],
) -> Item:
    """Only the working projection holds unspent remittances, never the entity."""
    change = fact.changes[0]
    source = projected[payer.kind, payer.key]
    balance = source["funds"] if payer.kind == "affair" else payer.data.get("taels", 0)
    amount = -min(-change.value, max(0, balance)) if change.value <= 0 else change.value
    reason = "balance" if amount != change.value else None
    recipient = (change.counterpart.entity_type, change.counterpart.entity) if change.counterpart else None
    row = projected.get(recipient) if recipient else None
    if (recipient is not None and row is not None and change.purpose in {"补欠", "当月饷"}
            and (payer.kind == "affair" or has_obligation(change.purpose, recipient[0], row["data"]))):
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
    if payer.kind == "affair":
        source["funds"] += amount
    if row is not None and "funds" in row:
        row["funds"] -= amount
    return {**field_values(fact, payer.data, amount), "limit_reason": reason}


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
        if rule.mode == "delta" and field != "taels":
            value += data.get(field, 0)
        if rule.bounds is not None:
            value = min(rule.bounds[1], max(rule.bounds[0], value))
        actual[field] = value
    if "payment_policy" in actual:
        actual["payment_policy"] = {key: min(1, max(0, value)) if key in {"factor", "defer"} else value
                                    for key, value in actual["payment_policy"].items()}
    changes = dict(actual)
    if amount is not None:
        if fact.entity_type == "account":
            changes["taels"] += data.get("taels", 0)
        else:
            del changes["taels"]
    return {"text": fact.text, "changes": changes, "nominal": nominal, "actual": actual, "audience": "world"}
