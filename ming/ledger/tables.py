"""Derived query schema, private to the ledger's transactional row writer."""

from uuid import UUID
from sqlalchemy import JSON, ColumnElement, Computed, Index, Integer, Uuid, literal_column, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from ming.ledger.domain import Item


class Base(DeclarativeBase):
    pass


class EntityRow(Base):
    __tablename__ = "entities"
    __table_args__ = (Index("entity_kind_key", "kind", "key"),)
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    kind: Mapped[str] = mapped_column(index=True)
    key: Mapped[str]
    source: Mapped[str]
    data: Mapped[Item] = mapped_column(JSON)


class FactRow(Base):
    __tablename__ = "facts"
    __mapper_args__ = {"eager_defaults": False}  # Keep batched writes; no consumer needs the generated id back.
    __table_args__ = (Index("fact_entity_kind_date", "entity_id", "kind", "date"),)
    position: Mapped[int] = mapped_column(primary_key=True)
    entity_id: Mapped[UUID] = mapped_column(Uuid, index=True)
    kind: Mapped[str] = mapped_column(index=True)
    date: Mapped[Item | None] = mapped_column(JSON)
    emperor_words: Mapped[str]
    detail: Mapped[Item] = mapped_column(JSON)
    # The event carries a hyphenated UUID; joins use the entity table's storage form.
    affair_id: Mapped[str | None] = mapped_column(
        Computed("replace(json_extract(detail, '$.affair_id'), '-', '')", persisted=True), index=True,
    )


def facts_in_month(date: Item) -> ColumnElement[bool]:
    return ((FactRow.date["year"].as_integer() == date["year"])
            & (FactRow.date["month"].as_integer() == date["month"]))


ENTITY_ORDER = literal_column("entities.rowid", type_=Integer())
ENTITY_ROWS = select(EntityRow.__table__).order_by(ENTITY_ORDER)
FACT_ROWS = (
    select(*(col for col in FactRow.__table__.c if col.key != "affair_id"))
    .join(EntityRow, EntityRow.id == FactRow.entity_id)
    .order_by(ENTITY_ORDER, FactRow.position)
)
