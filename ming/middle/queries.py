"""Domain read predicates, expressed once with SQLAlchemy's query vocabulary.

Ledger executes selections; it has no night, inbox, identity or workflow modes.
"""

from typing import Any
from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.sql.base import ReadOnlyColumnCollection
from sqlalchemy.sql.elements import ColumnElement, KeyedColumnElement
from ming.ledger import (
    Item,
    ENTITY_COLUMNS as E,
    ENTITY_ORDER,
    FACT_COLUMNS as F,
    ENTITY_ROWS,
    FACT_ROWS,
    facts_in_month,
)
from ming.middle.appointments import APPOINTMENT_ROLES

NIGHT_RESULT = (
    select(F.kind)
    .where(F.entity_id == E.id, F.kind.in_(("translated", "unhandled")))
    .order_by(F.position.desc())
    .limit(1)
    .correlate(E.id.table)
    .scalar_subquery()
)
NIGHT_ROWS = ENTITY_ROWS.where(E.kind == "night")
LATEST_NIGHT = NIGHT_ROWS.order_by(None).order_by(ENTITY_ORDER.desc()).limit(1)

APPOINTMENT = E.id.table.alias("appointment").c
CURRENT_APPOINTMENT = select(APPOINTMENT.id).where(
    APPOINTMENT.kind == "incumbency",
    or_(*(select(members.c.value).where(members.c.value == E.key)
          .correlate(E.id.table, APPOINTMENT.id.table).exists()
          for role in APPOINTMENT_ROLES
          for members in [func.json_each(APPOINTMENT.data[role]).table_valued("value")])),
).correlate(E.id.table)
IN_OFFICE = CURRENT_APPOINTMENT.exists()


def matching_details(column: ColumnElement[Any], detail: Item, exclude: Item | None = None) -> tuple[ColumnElement[bool], ...]:
    matches = tuple(column[field].as_string().in_(values if isinstance(values, list) else [values])
                    for field, values in detail.items())
    return (*matches, ~and_(*matching_details(column, exclude))) if exclude else matches


def returned_petitions() -> Select[Any]:
    choice = F.position.table.alias().c
    revision = F.position.table.alias().c
    return FACT_ROWS.where(
        F.kind == "petition",
        F.detail["secret"].as_boolean().is_(False),
        select(choice.position)
        .where(
            choice.kind == "choice",
            choice.detail["petition_id"].as_string() == F.detail["id"].as_string(),
            choice.detail["disposition"].as_string() == "returned",
        )
        .exists(),
        ~select(revision.position)
        .where(
            revision.kind == "petition",
            revision.detail["revision_of"].as_string() == F.detail["id"].as_string(),
        )
        .exists(),
    )


def interactions(date: Item) -> Select[Any]:
    """Latest acceptance or failure for each key in this month."""
    positions = (
        select(
            F.detail["key"].as_string().label("key"),
            func.min(F.position).label("first"),
            func.max(F.position).label("last"),
        )
        .where(F.kind == "interaction", facts_in_month(date))
        .group_by(F.detail["key"].as_string())
        .subquery()
    )
    return (
        FACT_ROWS.join(positions, F.position == positions.c.last)
        .order_by(None)
        .order_by(positions.c.first)
    )


FUNDED_AFFAIRS = ENTITY_ROWS.where(
    E.kind == "affair", E.data["monthly_funding"]["account"].as_string().is_not(None)
)


def decree_event(*kinds: str) -> Select[Any]:
    return select(F.position).where(F.entity_id == E.id, F.kind.in_(kinds)).correlate(E.id.table)


def month_decrees(date: Item) -> Select[Any]:
    """Decrees in force and unfinished, and those decided or issued in this month."""
    return ENTITY_ROWS.where(E.kind == "decree", or_(
        decree_event("decreed", "deliberation", "ruled").where(facts_in_month(date)).exists(),
        ~decree_event("completed").exists() & or_(E.data["secret"].as_boolean(), decree_event("landed").exists()),
    ))


def public_decree(entity: ReadOnlyColumnCollection[str, KeyedColumnElement[Any]] = E) -> ColumnElement[bool]:
    return and_(
        entity.kind == "decree",
        entity.data["secret"].as_boolean().is_(False),
        select(F.position)
        .where(F.entity_id == entity.id, F.kind == "landed")
        .correlate(entity.id.table)
        .exists(),
    )
