"""The physical results returned by declare and read back for an answer."""

from ming.ledger import Entity, Item
from ming.middle.dispatch import Translation

RECEIPT = ("purpose", "source", "limit_reason")
PAYMENT = ("account", "date", "due", "paid", "unpaid", "unit")
JOURNEY = ("destination", "distance", "departure_date", "arrival_date", "travel_speed")


def outcome(work: Translation) -> list[Item]:
    return [{"kind": entity.kind, "key": entity.key, "event": event.kind, **said}
            for entity in work.targets.values() for event in entity.pending_events
            if isinstance(event, Entity.Recorded) and (said := figures(event.kind, entity.key, event.detail)) is not None]


def figures(kind: str, key: str, detail: Item) -> Item | None:
    """What an event of this entity says beside the fields it wrote; None for one that is no part of a result."""
    if kind == "changed":
        return {"asked": detail["nominal"]["taels"], "paid": detail["actual"]["taels"], "limit_reason": detail["limit_reason"]} \
            if "taels" in detail.get("nominal", ()) else {"changes": detail["changes"]}
    if kind == "received":
        return {"received": detail["actual"], **{field: detail[field] for field in RECEIPT}}
    if kind in ("appointed", "displaced"):
        return {"office": f"{detail['territory']}{detail['office']}", "role": detail["role"], "now": detail[detail["role"]]}
    if kind == "departed" or kind == "monthly_payment" and detail["recipient"] == key:
        return {field: detail[field] for field in (JOURNEY if kind == "departed" else PAYMENT)}
    return {} if kind in ("handled", "completed") else None
