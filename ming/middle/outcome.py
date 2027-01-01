"""The physical results returned by declare and read back for an answer."""

from collections.abc import Generator, Sequence

from ming.ledger import ENTITY_COLUMNS as E, FACT_COLUMNS as F, FACT_ROWS, Entity, Item, Ledger, facts_in_month
from ming.middle.dispatch import Translation
from ming.middle.money import WAN
from ming.middle.view import Identity, view_parameters, visible_facts

RECEIPT = ("purpose", "source", "limit_reason", "loss", "salary_paid_taels", "salary_arrears_after_taels")
PAYMENT = ("account", "date", "due", "paid", "unpaid", "unit", "limit_reason")
JOURNEY = ("destination", "distance", "departure_date", "arrival_date", "travel_speed")


def outcome(work: Translation) -> list[Item]:
    return [{"kind": entity.kind, "key": entity.key, "event": event.kind, **said}
            for entity in work.targets.values() for event in entity.pending_events
            if isinstance(event, Entity.Recorded) and (said := figures(event.kind, entity.key, event.detail)) is not None]


def landed(ledger: Ledger, identity: Identity, ids: Sequence[str], date: Item) -> Generator[Item]:
    """Read the same visible physical rows for a front's prompt or a single lookup."""
    query = FACT_ROWS.where(facts_in_month(date), F.detail["item_id"].as_string().in_(ids)).add_columns(
        E.kind.label("target"), E.key)
    for row in ledger.scan(visible_facts(identity, query), view_parameters(ledger, identity, None, history=query)):
        detail = row["detail"]
        if (said := figures(row["kind"], row["key"], detail)) is not None:
            yield {"id": detail["item_id"], "kind": row["target"], "key": row["key"], "event": row["kind"],
                   **({"text": detail["text"]} if detail.get("text") else {}), **said}


def net_payment(detail: Item) -> float:
    return detail.get("net", detail.get("paid", 0) - detail.get("loss", 0))


def changed_figures(detail: Item) -> Item:
    nominal = detail.get("nominal", {})
    if "fund_transfer" in nominal:
        asked = nominal["fund_transfer"]["amount_wan"] * WAN
        paid = detail["actual"]["fund_transfer"]["amount_wan"] * WAN
    elif "taels" in nominal:
        asked, paid = -nominal["taels"], -detail["actual"]["taels"]
    else:
        return {"changes": detail["changes"]}
    return {"asked": asked, "paid": paid, "limit_reason": detail["limit_reason"]}


def figures(kind: str, key: str, detail: Item) -> Item | None:
    """What an event of this entity says beside the fields it wrote; None for one that is no part of a result."""
    if kind == "changed":
        return changed_figures(detail)
    if kind == "received":
        return {"received": detail["actual"], **{field: detail[field] for field in RECEIPT if field in detail}}
    if kind in ("appointed", "displaced"):
        return {"office": f"{detail['territory']}{detail['office']}", "role": detail["role"], "now": detail[detail["role"]]}
    if kind == "departed":
        return {field: detail[field] for field in JOURNEY}
    if kind == "monthly_payment" and detail["recipient"] == key:
        return {field: detail[field] for field in PAYMENT} | {
            "received": net_payment(detail),
            **({"loss": detail["loss"]} if "loss" in detail else {}),
        }
    return {} if kind in ("handled", "completed") else None
