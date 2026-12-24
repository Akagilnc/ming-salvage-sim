"""Dates, petition shapes and the bounded material a month call is given."""

import json
from collections.abc import Iterable
from typing import Any, Literal
from uuid import UUID

from pydantic import Field, field_validator

from ming.middle.court import Court
from ming.middle.declaration import StrictModel
from ming.middle.rules import fail, owned
from ming.middle.view import Identity, Officials, character_input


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


class PetitionOption(StrictModel):
    title: str = Field(min_length=1, description="票拟标题：拟批的处置，一句话；用人的写明是谁，拨银的写明哪个库、多少两。")
    note: str = Field(min_length=1, description="一行说明：皇帝批这一项，事情会怎么办、付什么代价。")

    @field_validator("title", "note")
    @classmethod
    def visible(cls, text: str) -> str:
        if not text.strip():
            raise ValueError("must carry visible text, not only whitespace")
        return text


class Petition(StrictModel):
    text: str = Field(description="奏疏正文，二百字内，先说主张，再说缘由。")
    options: list[PetitionOption] = Field(
        min_length=1, max_length=3, description="你请皇帝批的处置，一到三个，都是真正可行的办法；不附发回改票。",
    )


class Deliberation(StrictModel):
    text: str = Field(description="外廷议处原文。")
    verdict: Literal["准", "驳", "中旨亦不可颁"] = Field(description="议处结局，含义见外廷判词。")


def next_month(date: dict[str, Any]) -> dict[str, Any]:
    return {"year": date["year"] + (date["month"] == 12), "month": date["month"] % 12 + 1}


def previous_month(date: dict[str, Any]) -> dict[str, Any]:
    return {"year": date["year"] - (date["month"] == 1), "month": (date["month"] - 2) % 12 + 1}


def desk_day(date: dict[str, Any]) -> str:
    return f"{date['year']}年{date['month']}月{DESK_DAY}日"


def linked_state(court: Court, ids: Iterable[UUID], date: dict[str, Any]) -> dict[str, Any]:
    """Current state and recent facts of what a call is about, up to the limit; the rest by name."""
    wanted = list(dict.fromkeys(ids))
    entities, facts = court.read.recent(wanted, (previous_month(previous_month(date)), previous_month(date), date))
    given: list[dict[str, Any]] = []
    names: list[list[str]] = []
    room = MATERIAL
    for entity in sorted(entities, key=lambda e: wanted.index(e.id)):
        row: dict[str, Any] = {
            "kind": entity.kind, "key": entity.key,
            "data": {k: v for k, v in entity.data.items() if k not in PROFILE and v not in ("", None, [], {})},
            "recent": list(dict.fromkeys(facts.get(entity.id, ()))),
        }
        size = len(json.dumps(row, ensure_ascii=False))
        if size > room:
            names.append([entity.kind, entity.key])
            continue
        room -= size
        given.append(row)
    return {"state": given, "names_only": names}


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
