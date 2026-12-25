"""What a prepared declaration does to the ledger, read off its pending events."""

from collections.abc import Iterator
from typing import cast

from ming.ledger import Entity, Item, Ledger
from ming.middle.declaration import Declaration
from ming.middle.dispatch import Translation, find_entity

# Prose on a person or thing is not a movement of the ledger.
PROSE = {"text", "status_reason", "identity_description"}
# A decree overturns an unshown item through these (ADR 0167).
TOUCHED = ("person", "army", "affair", "incumbency")
RECEIPT = ("purpose", "source", "limit_reason")
PAYMENT = ("account", "date", "due", "paid", "unpaid", "unit")
JOURNEY = ("destination", "distance", "departure_date", "arrival_date", "travel_speed")


def outcome(ledger: Ledger, work: Translation) -> list[Item]:
    """The result as the ledger computed it, for the model to write from; nothing is worded here."""
    return [row for entity in work.targets.values() for row in entity_rows(ledger, entity)]


def entity_rows(ledger: Ledger, entity: Entity) -> Iterator[Item]:
    before: Item | None = None
    written: Item = {}
    for event in entity.pending_events:
        row: Item = {"entity": [entity.kind, entity.key]}
        if not isinstance(event, Entity.Recorded):
            yield {**row, "event": "created"}
            continue
        detail, row["event"] = event.detail, event.kind
        if event.kind == "changed":
            if before is None:
                stored = find_entity(ledger, entity.kind, entity.key)
                before = stored.data if stored else {}
            row["before_after"] = {field: [written.get(field, before.get(field)), value] for field, value in detail["changes"].items()}
        # Whatever wrote a field, the next to change it starts from there.
        written.update(event.changes or {})
        if (said := figures(event.kind, entity.key, detail)) is not None:
            yield {**row, **said}


def figures(kind: str, key: str, detail: Item) -> Item | None:
    """What an event of this entity says beside the fields it wrote; None for one that is no part of a result."""
    if kind == "changed":
        # A change the engine makes beside a declared one carries only what it wrote.
        return {"asked": detail["nominal"]["taels"], "paid": detail["actual"]["taels"], "limit_reason": detail["limit_reason"]} \
            if "taels" in detail.get("nominal", ()) else {}
    if kind == "received":
        return {"received": detail["actual"], **{field: detail[field] for field in RECEIPT}}
    if kind in ("appointed", "displaced"):
        return {"office": f"{detail['territory']}{detail['office']}", "role": detail["role"], "now": detail[detail["role"]]}
    if kind == "departed" or kind == "monthly_payment" and detail["recipient"] == key:
        return {field: detail[field] for field in (JOURNEY if kind == "departed" else PAYMENT)}
    return {} if kind in ("handled", "completed") else None


def moved(result: list[Item]) -> bool:
    """An old decree is told only when someone handled or closed it, or its ledger moved."""
    return any(
        "paid" in row or row["event"] not in ("created", "changed")
        or any(old != new for field, (old, new) in row.get("before_after", {}).items() if field not in PROSE)
        for row in result
    )


def effect(result: list[Item]) -> list[Item]:
    """The same change on another balance is the same change; a decree's own id is not part of it."""
    return [{
        **{key: value for key, value in row.items() if key != "before_after"},
        "changes": {
            field: round(new - old, 2) if isinstance(old, (int, float)) and isinstance(new, (int, float)) else new
            for field, (old, new) in row.get("before_after", {}).items() if old != new
        },
    } for row in result]


def changed(declaration: Declaration) -> set[tuple[str, str]]:
    """People, armies, affairs and offices whose fields this declaration changes."""
    touched: set[tuple[str, str]] = set()
    for fact in declaration.facts:
        for change in fact.changes:
            if change.field in PROSE:
                continue
            touched.add((fact.entity_type, fact.entity))
            if change.counterpart is not None:
                touched.add((change.counterpart.entity_type, change.counterpart.entity))
            if change.field in ("holders", "acting"):
                touched.update(("person", person) for person in cast(list[str], change.value))
    return {pair for pair in touched if pair[0] in TOUCHED}
