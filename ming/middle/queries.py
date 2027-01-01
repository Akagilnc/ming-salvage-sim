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


def matching_details(column: ColumnElement[Any], detail: Item) -> tuple[ColumnElement[bool], ...]:
    return tuple(column[field].as_string().in_(values if isinstance(values, list) else [values])
                 for field, values in detail.items())


def returned_petitions() -> Select[Any]:
    choice = F.position.table.alias().c
    revision = F.position.table.alias().c
    return FACT_ROWS.join(choice.position.table, and_(
        choice.kind == "choice",
        choice.detail["petition_id"].as_string() == F.detail["id"].as_string(),
        choice.detail["disposition"].as_string() == "returned",
    )).add_columns(choice.detail["note"].as_string().label("note")).where(
        F.kind == "petition",
        F.detail["secret"].as_boolean().is_(False),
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


def first_origin(entity: ReadOnlyColumnCollection[str, KeyedColumnElement[Any]]) -> ColumnElement[Any]:
    first = F.position.table.alias().c
    return select(first.detail["origin_ref"].as_string()).where(first.entity_id == entity.id).order_by(
        first.position).limit(1).correlate(entity.id.table).scalar_subquery()


GRANT_ORIGIN = select(F.detail["origin_ref"].as_string()).where(
    F.entity_id == E.id, func.json_type(F.detail, "$.changes.monthly_funding").is_not(None),
).order_by(F.position.desc()).limit(1).correlate(E.id.table).scalar_subquery()
FUNDED_AFFAIRS = ENTITY_ROWS.add_columns(GRANT_ORIGIN.label("origin")).where(
    E.kind == "affair", E.data["monthly_funding"]["account"].as_string().is_not(None)
)


def advance(date: Item) -> ColumnElement[int]:
    return select(F.position).where(F.kind == "advanced", facts_in_month(date)).scalar_subquery()


def active_affairs(closing: Item) -> Select[Any]:
    """Existence and last status at the advance, even after interrupted work changed either."""
    end = advance(closing)
    before = select(F.position).where(F.entity_id == E.id, F.position < end).correlate(E.id.table)
    status = F.detail["changes"]["status"].as_string()
    latest = before.where(F.kind == "changed", status.is_not(None)).order_by(F.position.desc()).limit(1)
    # A later item on the same front can close this affair after its own work, before the joint echo.
    closed = before.where(F.kind == "changed", status == "往事", facts_in_month(closing)).with_only_columns(
        func.max(F.position)).scalar_subquery()
    folded = func.json_each(F.detail["folded"]).table_valued("value")
    covered = select(func.max(F.position)).where(facts_in_month(closing), F.position < end, or_(
        and_(F.kind == "desk", F.detail["section"].as_string() == "echo", or_(
            F.entity_id == E.id, E.id.in_(select(func.replace(folded.c.value, "-", "")).correlate(F.position.table)))),
        and_(F.kind.in_(("secret_report", "matter")), func.replace(F.detail["item_id"].as_string(), "-", "") == E.id),
    )).correlate(E.id.table)
    return ENTITY_ROWS.where(E.kind == "affair", or_(E.source != "", before.exists()), or_(
        latest.with_only_columns(status).scalar_subquery().is_distinct_from("往事"),
        closed > func.coalesce(covered.scalar_subquery(), 0),
    ))


def month_decrees(date: Item) -> Select[Any]:
    """Include orders already recorded when the rumour starts before the advance."""
    end = advance(date)
    return ENTITY_ROWS.where(E.kind == "decree", E.id.in_(select(F.entity_id).where(
        F.kind.in_(("decreed", "ruled")), facts_in_month(date), or_(end.is_(None), F.position < end))))


def public_decree(
    entity: ReadOnlyColumnCollection[str, KeyedColumnElement[Any]] = E, *conditions: ColumnElement[bool],
) -> ColumnElement[bool]:
    return and_(
        entity.kind == "decree",
        entity.data["secret"].as_boolean().is_(False),
        select(F.position)
        .where(F.entity_id == entity.id, F.kind == "landed", *conditions)
        .correlate(entity.id.table)
        .exists(),
    )
