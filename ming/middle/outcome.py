"""What a prepared declaration does to the ledger, read off its pending events."""

from collections.abc import Iterable, Iterator

from ming.ledger import Entity, Item, Ledger
from ming.middle.dispatch import Translation, find_entity

# Prose on a person or thing is not a movement of the ledger.
PROSE = {"text", "status_reason", "identity_description"}
# A decree overturns an unshown item through these (ADR 0167).
TOUCHED = ("person", "army", "affair", "incumbency")
MOVES = ("changed", "received", "monthly_payment", "appointed", "displaced", "departed")
RECEIPT = ("purpose", "source", "limit_reason")
PAYMENT = ("account", "date", "due", "paid", "unpaid", "unit")
JOURNEY = ("destination", "distance", "departure_date", "arrival_date", "travel_speed")

# One ledger event: the entity's kind and key, what happened, and its detail.
type LedgerEvent = tuple[str, str, str, Item]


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


def touched(events: Iterable[LedgerEvent]) -> set[tuple[str, str]]:
    """People, armies, affairs and offices these ledger events moved, whether a declaration named them or the engine did."""
    return {(kind, key) for kind, key, event, detail in events if kind in TOUCHED and event in MOVES and (
        # What the engine makes good beside a declared change of a person is no change of his: he goes by what was declared.
        event != "changed" or detail.get("nominal", detail["changes"]).keys() - PROSE)}


def pending(work: Translation) -> Iterator[LedgerEvent]:
    """The events a prepared declaration is about to land."""
    return ((entity.kind, entity.key, event.kind, event.detail) for entity in work.targets.values()
            for event in entity.pending_events if isinstance(event, Entity.Recorded))
