"""Dates, petition shapes and the bounded material a month call is given."""

import json
from collections.abc import Iterable
from typing import Any, Literal
from uuid import UUID

from pydantic import Field, field_validator

from ming.middle.calendar import previous_month
from ming.middle.court import Court
from ming.middle.declaration import StrictModel
from ming.middle.records import Materials
from ming.middle.rules import fail, owned
from ming.middle.view import EntityView, Identity, Officials, character_input


UNHANDLED = "材料里有 unhandled 的，这次经办未成，照实报没有办成。"
PETITION_OFFICES = ("内阁首辅", "司礼监掌印太监")
# The emperor sits at his desk on this day, so a month's story runs from one such day to the next.
DESK_DAY = 20
# Characters of linked state given to one call before the rest is names only (ADR 0167).
MATERIAL = 40_000
# Profile and bookkeeping fields; a call that needs one reads it.
PROFILE = frozenset((
    "id", "name", "aliases", "source", "birth_year", "historical_death_year", "historical_death_month",
    "seed_guilt", "style", "summary", "personal_skills", "distinction", "debut_year", "debut_month",
    "debut_office", "historical_office", "payment_order", "army_order", "month_paid", "known_to",
))

COST_RULES = """背书（含御笔手敕、御笔强推）本身不走代价轨。
强颁与预先中旨共用代价轨：实际颁出才付皇威；相关派系／阶级满意度反应可正可负可零。
预先中旨被驳也有满意度反应与中旨名声，但不执行旨意、不扣皇威；收回、留中不抹去已经发生的中旨尝试反应。
同旨背书与中旨并存只计一份代价。本旨已付过的反应不重付；后来获准或强颁只补实际颁出的皇威代价。
撤回成命交皇威、当事大臣与相关派系反应；收权罢差零毁约代价。正规被驳旨收回、留中中性。民心不是这些动作的固定代价。"""


def known(court: Court, refs: dict[str, str]) -> None:
    """Check canonical names against the ledger."""
    rows = court.read.named("audit", "person", sorted(set(refs.values()))) if refs else ()
    names = {row["key"] for row in rows}
    for field, name in refs.items():
        if name not in names:
            fail(
                field, name, owned("person", {row["key"]: row["aliases"] for row in rows if name in row["matches"]}),
                "参照 expected 的正名清单或用 read_records 查 person 核对人名，重交整份。确无此人不得换成另一人。",
            )


def single_line(value: str) -> str:
    if not value.strip() or value.splitlines() != [value]:
        raise ValueError("题目须是完整一行")
    return value


class Deliberation(StrictModel):
    title: str = Field(description="议处官为本案拟的完整单行题目，封驳时原样呈皇帝。")
    _title = field_validator("title")(single_line)
    text: str = Field(description="外廷议处原文。")
    verdict: Literal["准", "驳", "中旨亦不可颁"] = Field(description="议处结局，含义见外廷判词。")


def desk_day(date: dict[str, Any]) -> str:
    return f"{date['year']}年{date['month']}月{DESK_DAY}日"


def recent_months(date: dict[str, Any]) -> tuple[dict[str, Any], ...]:
    closing = previous_month(date)
    return previous_month(closing), closing, date


def errand(court: Court, decree: EntityView, identity: Officials, date: dict[str, Any], item: UUID) -> dict[str, Any]:
    """Only this assignment, its products and the handler's own recent knowledge."""
    inputs = {
        "decree": decree.model_dump(mode="json"), "item_id": str(item),
        "facts": [f.model_dump(mode="json", exclude={"emperor_words"}) for f in court.read.item_facts(
            identity, item, recent_months(date))],
        "products": [f.model_dump(mode="json", exclude={"emperor_words"}) for f in court.read.facts(
            "audit", entity_id=decree.id, kind=("completed", "handled"), date=date, detail={"item_id": str(item)})],
        **({"unhandled": True} if court.read.has_facts(item, "unhandled", date=date) else {}),
    }
    if item != decree.id:
        affair, = court.read.entities("audit", kind="affair", ids=[item])
        inputs["affair"] = {"key": affair.key, **{k: affair.data[k] for k in ("text", "status") if k in affair.data}}
    return inputs


def linked_state(court: Court, ids: Iterable[UUID], date: dict[str, Any], identity: Identity = "world") -> dict[str, Any]:
    """Current state and recent facts of what a call is about, up to the limit; the rest by name."""
    entities, facts = court.read.recent(identity, list(dict.fromkeys(ids)), recent_months(date))
    return {"state": [{
        "kind": entity.kind, "key": entity.key,
        "data": {k: v for k, v in entity.data.items() if k not in PROFILE and v not in ("", None, [], {})},
        "recent": list(dict.fromkeys(facts.get(entity.id, ()))),
    } for entity in entities]}


def bounded(inputs: dict[str, Any], deps: Materials) -> str:
    """Leave locators into this run's projected rows. Even a list of names may need paging."""
    encode = json.JSONEncoder(ensure_ascii=False).encode
    deps.omitted.clear()
    full = encode(inputs)
    excess = len(full) - MATERIAL
    if excess <= 0:
        return full
    for name in ("linked", "world_activity", "items", "proposals", "standing", "fiscal_events", "arrivals", "on_desk", "in_capital", "balances"):
        if excess <= 0:
            break
        if not inputs.get(name):
            continue
        rows = inputs[name]["state"] if name == "linked" else inputs[name]
        if name not in ("in_capital", "balances"):
            for index in reversed(range(len(rows))):
                row = rows[index]
                ref = f"{name}:{index}"
                short = {k: row[k] for k in ("id", "key", "entity", "kind", "person", "secret", "unhandled", "remaining_taels") if k in row}
                short.update(omitted=True, material=ref)
                saving = len(encode(row)) - len(encode(short))
                if saving > 0:
                    deps.omitted[ref] = [row]
                    rows[index] = short
                    excess -= saving
                    if excess <= 0:
                        return encode(inputs)
        # The names themselves do not fit. Page the original rows, not a second layer of locators.
        marker = {"omitted": True, "material": name}
        excess += len(encode(marker)) - len(encode(inputs[name]))
        if name == "balances":
            deps.omitted[name] = [rows]
        else:
            deps.omitted[name] = [deps.omitted.pop(f"{name}:{i}", [row])[0] for i, row in enumerate(rows)]
        inputs[name] = marker
    return encode(inputs)


def prompt(court: Court, identity: Identity, context: Any, *, date: dict[str, Any]) -> dict[str, Any]:
    speakers = {e.key: e.model_dump(mode="json") for e in court.read.entities(
        identity, kind="person", key=identity.people,
    )} if isinstance(identity, Officials) and identity.people else {}
    return character_input({
        "date": date,
        "context": context,
        "catalogue": court.read.query(identity),
        **({"speakers": [speakers[name] for name in identity.people if name in speakers]}
           if isinstance(identity, Officials) else {}),
    })
