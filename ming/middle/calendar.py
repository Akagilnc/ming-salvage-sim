"""Deterministic arrival settlement against stored journey dates."""

from typing import Any

from sqlalchemy import Select

from ming.ledger import Item, Ledger
from ming.ledger import ENTITY_COLUMNS as E, ENTITY_ROWS


CAPITAL = "京师"


def calendar_row(ledger: Ledger) -> Item:
    return ledger.entities(kind="calendar")[0]


def journeys_due(date: Item) -> Select[Any]:
    """Stored journeys due this month, or by the given day of it."""
    return ENTITY_ROWS.where(
        E.kind == "person",
        E.data["transit_to"].as_string() != "",
        E.data["arrival_date"]["year"].as_integer() == date["year"],
        E.data["arrival_date"]["month"].as_integer() == date["month"],
        E.data["arrival_date"]["day"].as_integer() <= date.get("day", 30),
    )


def next_month(date: Item) -> Item:
    return {"year": date["year"] + (date["month"] == 12), "month": date["month"] % 12 + 1}


def previous_month(date: Item) -> Item:
    return {"year": date["year"] - (date["month"] == 1), "month": (date["month"] - 2) % 12 + 1}
