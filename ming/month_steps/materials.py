"""Dates, petition shapes and the compact material passed to a month call."""

import json
from collections.abc import Iterable, Sequence
from typing import Any, Literal
from uuid import UUID

from pydantic import Field, field_validator

from ming.middle.calendar import DESK_DAY, previous_month
from ming.middle.court import Court
from ming.middle.declaration import StrictModel
from ming.middle.petitions import PetitionOption
from ming.middle.rules import fail, owned
from ming.middle.view import EntityView, Identity, Officials, character_input


TITLES = "官衔严格依账本 appointments 所列现职，未任命前不得套用史上后来的官衔。"
UNHANDLED = "材料里有 unhandled 的，这次经办未成，照实报没有办成。"
# Profile and bookkeeping fields; a call that needs one reads it via read_records.
PROFILE = frozenset((
    "id", "name", "aliases", "source", "birth_year", "historical_death_year", "historical_death_month",
    "seed_guilt", "style", "summary", "personal_skills", "distinction", "debut_year", "debut_month",
    "debut_office", "historical_office", "payment_order", "army_order", "month_paid", "known_to",
))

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
    signer: str = Field(min_length=1, description="议处署名官员的账本正名，须在京师、在职且行动自由。")
    verdict: Literal["准", "驳"] = Field(description="议处结局，含义见外廷判词。")
    options: list[PetitionOption] = Field(default_factory=list[PetitionOption], description="驳时可附能代替原旨独立施行的改拟方案，也可不附。")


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


def linked_state(
    court: Court, ids: Iterable[UUID], date: dict[str, Any], identity: Identity = "world",
    *, landed: set[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Current state and recent facts of what a call is about; the model reads anything else via read_records."""
    entities = court.read.entities(identity, ids=list(dict.fromkeys(ids)))
    return state_material(court, entities, date, identity, landed=landed)


def state_material(
    court: Court, entities: Sequence[EntityView], date: dict[str, Any], identity: Identity = "world",
    *, landed: set[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    facts = court.read.recent(identity, [e.id for e in entities], recent_months(date), landed=landed)
    return {"state": [{
        "kind": entity.kind, "key": entity.key,
        "data": {k: v for k, v in entity.data.items()
                 if k not in PROFILE and (entity.kind != "historical_event" or k.startswith("terminal_"))
                 and (k == "appointments" or v not in ("", None, [], {}))},
        "recent": list({frozenset(item.items()): item for item in facts.get(entity.id, ())}.values()),
    } for entity in entities]}


def encode_inputs(court: Court, inputs: dict[str, Any]) -> str:
    return json.dumps({"era": court.read.era(), **inputs}, ensure_ascii=False)


def prompt(court: Court, identity: Identity, context: Any, *, date: dict[str, Any]) -> dict[str, Any]:
    speakers = {e.key: e.model_dump(mode="json") for e in court.read.entities(
        identity, kind="person", key=identity.people,
    )} if isinstance(identity, Officials) and identity.people else {}
    return character_input({
        "date": date,
        "era": court.read.era(),
        "context": context,
        "catalogue": court.read.query(identity),
        **({"speakers": [speakers[name] for name in identity.people if name in speakers]}
           if isinstance(identity, Officials) else {}),
    })
