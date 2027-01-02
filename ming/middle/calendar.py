"""Deterministic arrival settlement against stored journey dates."""

from typing import Any

from sqlalchemy import Select, tuple_

from ming.ledger import Item, Ledger
from ming.ledger import ENTITY_COLUMNS as E, ENTITY_ROWS


MING = "大明"
CAPITAL = "京师"
CAPITAL_REGION = "北直隶 / 京师"
DESK_DAY = 20


def calendar_row(ledger: Ledger) -> Item:
    return ledger.entities(kind="calendar")[0]


def journeys_due(date: Item) -> Select[Any]:
    """All journeys due through the requested day, including the tail of the previous month."""
    return ENTITY_ROWS.where(
        E.kind.in_(("person", "transfer")),
        E.data["transit_to"].as_string() != "",
        tuple_(*(E.data["arrival_date"][key].as_integer() for key in ("year", "month", "day")))
        <= (date["year"], date["month"], date.get("day", 30)),
    )


def next_month(date: Item) -> Item:
    return {"year": date["year"] + (date["month"] == 12), "month": date["month"] % 12 + 1}


def previous_month(date: Item) -> Item:
    return {"year": date["year"] - (date["month"] == 1), "month": (date["month"] - 2) % 12 + 1}
