"""Complete identity reads: resolution, visibility, opening view and projection."""

from collections import defaultdict
from collections.abc import Callable, Generator, Iterable, Sequence
from functools import partial
from typing import Any, TypedDict, Unpack
from uuid import UUID

from sqlalchemy import Select, func, or_, select, tuple_

from ming.ledger import (
    ENTITY_COLUMNS as E, FACT_COLUMNS as F, ENTITY_ROWS,
    FACT_ROWS, Item, Ledger, fact_selection, facts_in_month,
)
from ming.middle import queries
from ming.middle.appointments import (
    ALIASES, SEAT_ROWS, catalogue, incumbency_record, named, office_feedback, office_pairs, office_resolution,
)
from ming.middle.calendar import calendar_row, journeys_due
from ming.middle.declaration import LandingMode
from ming.middle.night import known_people
from ming.middle.rules import matching_names, matching_offices
from ming.middle.record_pages import RecordCursor, RecordScope
from ming.middle.record_queries import RecordQuery
from ming.middle.view import (
    EntityView, FactView, Identity, CATALOGUE_ROWS, ENTITY_SOURCES, MONTH_OPEN_QUERY,
    entities, fact_sources, identity_key, project_facts, standing, visible_appointments,
    view_parameters,
)


class FactSelection(TypedDict, total=False):
    entity_id: UUID | list[UUID] | None
    kind: str | tuple[str, ...] | None
    date: Item | None


def in_month(detail: Item, date: Item) -> bool:
    return (detail["date"]["year"], detail["date"]["month"]) == (date["year"], date["month"])


def decree_people(decree: EntityView) -> list[str]:
    return [*decree.data["people"], *([decree.data["handler"]] if decree.data.get("handler") else [])]


class Records:
    def __init__(self, ledger: Ledger) -> None:
        self._ledger = ledger

    def _opening(self, identity: Identity, *, snapshot: bool = False) -> Item | None:
        if identity != "emperor":
            return None
        query = MONTH_OPEN_QUERY.where(F.date == E.data)
        if snapshot:
            query = query.add_columns(F.detail)
        return next(iter(self._ledger.read(query)), None)

    def _sources(
        self, identity: Identity, *, snapshot: bool = False, detail: Item | None = None, **selection: Any,
    ) -> tuple[Select[Any], Item | None]:
        opening = self._opening(identity, snapshot=snapshot)
        query = fact_sources(identity, cutoff=opening["position"] if opening else None)
        if detail:
            query = query.where(*queries.matching_details(F.detail, detail))
        return fact_selection(query, **selection), opening

    def opening_snapshot(self) -> tuple[EntityView, ...] | None:
        """Capture the emperor's entities only if no current opening exists; never write."""
        if self._opening("emperor") is not None:
            return None
        return tuple(entities(self._ledger, "emperor"))

    def calendar(self) -> EntityView:
        return EntityView.model_validate(calendar_row(self._ledger))

    def named(self, identity: Identity, kind: str, values: list[str]) -> tuple[Item, ...]:
        """Visible entries with their matching spellings for per-name feedback."""
        rows = named(self._ledger, kind, values, query=ENTITY_ROWS.with_only_columns(E.id, E.key, ALIASES))
        if identity == "audit" or not rows:
            return rows
        selection = E.id.in_([row["id"] for row in rows])
        parameters = view_parameters(self._ledger, identity, kind, targets=(
            ENTITY_ROWS.where(selection) if kind in ("incumbency", "decree") else None
        ))
        query = ENTITY_SOURCES[identity_key(identity)].where(selection).with_only_columns(E.id)
        visible = {row["id"] for row in self._ledger.scan(query, parameters)}
        return tuple(row for row in rows if row["id"] in visible)

    def office_record(self, identity: Identity, key: str | list[str]) -> Item:
        records = list(self.office_records(identity, [key] if isinstance(key, str) else key))
        return records[0] if isinstance(key, str) or len(key) == 1 else {"offices": records}

    def office_records(
        self, identity: Identity, keys: list[str], *, office_view: Callable[[str], Iterable[EntityView]] | None = None,
        prepare: Callable[[Select[Any]], Select[Any]] | None = None,
    ) -> Generator[Item]:
        """Resolve each requested title as the reader reaches it."""
        visible_seats = partial(visible_appointments, self._ledger, identity)
        names = CATALOGUE_ROWS.with_only_columns(E.kind, E.key, ALIASES)
        for name in keys:
            matches = office_pairs(self._ledger, name)
            if not matches:
                query = matching_names(names.where(E.kind == "office"), [name])
                candidates = catalogue(self._ledger.read(prepare(query) if prepare else query))
                yield {"status": "office_not_found", "names_and_aliases": candidates or matching_offices(
                    names, name, ledger=self._ledger, prepare=prepare,
                )}
                continue
            if (pair := office_resolution(matches)) is None:
                yield office_feedback(self._ledger, matches, visible_seats)
                continue
            record_key, data = incumbency_record(pair, [])
            rows = self._ledger.entities(kind="incumbency", key=record_key, query=SEAT_ROWS.with_only_columns(E.id, E.key, standing(identity)))
            visible = visible_seats(rows)
            if rows and not visible:
                yield {"status": "not_found", "message": "未找到"}
                continue
            data = visible[0]["data"] if visible else data
            office = data["office"]
            yield {
                "status": "occupied" if data["holders"] else "acting" if data["acting"] else "vacant",
                "appointments": [{**data, "entity_id": str(visible[0]["id"]) if visible else None}],
                "entities": [e.model_dump(mode="json") for e in (
                    self.entities(identity, kind="office", key=office) if office_view is None else office_view(office)
                )], "facts": [],
            }

    def query(
        self, identity: Identity, kind: str | None = None,
        key: str | list[str] | None = None, date: Item | None = None,
        *, options: tuple[RecordScope, bool] | None = None,
    ) -> Item:
        """The model query contract, independent of Agent transport and deps."""
        scope, numeric = options or (RecordScope(), False)
        cursor = (scope.read or RecordCursor()).model_copy(update=scope.after.model_dump(exclude_unset=True) if scope.after else {})
        return RecordQuery(self, self._ledger, identity, self._sources(identity), numeric=numeric).run(
            kind, key, date, scope=scope, cursor=cursor,
        )

    def read_records(
        self, identity: Identity, kind: str | None = None,
        key: str | list[str] | None = None, date: Item | None = None,
        *, replay: bool = False,
    ) -> Item:
        """Full material shares one opening read and, for replay, one reconstruction."""
        keys = list(dict.fromkeys(key)) if isinstance(key, list) else [key] if key is not None else None
        selection = {k: v for k, v in {"kind": kind, "keys": keys, "date": date}.items() if v is not None}
        with self._ledger.reading(replay) as ledger:
            reader = Records(ledger)
            return reader._material(identity, selection)

    def _material(self, identity: Identity, selection: Item) -> Item:
        query, opening = self._sources(identity, snapshot=True, date=selection.pop("date", None))
        if "kind" in selection:
            query = query.where(E.kind == selection["kind"])
        if "keys" in selection:
            query = query.where(E.key.in_(selection["keys"]))
        return {
            "entities": [e.model_dump(mode="json") for e in entities(self._ledger, identity, selection, opening=opening)],
            "facts": [fact.model_dump(mode="json") for fact in project_facts(self._ledger, identity, query)],
        }

    def facts(
        self, identity: Identity, *, detail: Item | None = None, **selection: Unpack[FactSelection],
    ) -> tuple[FactView, ...]:
        if selection.get("entity_id") == [] or any(value == [] for value in (detail or {}).values()):
            return ()
        query, _ = self._sources(identity, **selection)
        query = query.where(*queries.matching_details(F.detail, detail or {}))
        return project_facts(self._ledger, identity, query)

    def has_facts(
        self, entity_id: UUID | None, kind: str | tuple[str, ...], *, date: Item | None,
        detail: Item | None = None,
    ) -> bool:
        return bool(self._ledger.facts(
            entity_id=entity_id, kind=kind, date=date,
            query=FACT_ROWS.with_only_columns(F.position).where(
                *queries.matching_details(F.detail, detail or {}),
            ).order_by(None).limit(1),
        ))

    def entities(
        self, identity: Identity, *,
        kind: str | None = None, key: str | list[str] | None = None,
        ids: list[UUID] | None = None,
    ) -> tuple[EntityView, ...]:
        if ids == []:
            return ()
        selection: Item = {k: v for k, v in {"kind": kind, "keys" if isinstance(key, list) else "key": key, "ids": ids}.items() if v is not None}
        return tuple(entities(self._ledger, identity, selection, opening=self._opening(identity, snapshot=True)))

    def journeys_due(self, date: Item) -> tuple[Item, ...]:
        return self._ledger.read(journeys_due(date).with_only_columns(
            E.key.label("person"), E.data["transit_to"].as_string().label("destination"), E.data["arrival_date"].label("date"),
        ))

    def levies_due(self, date: Item) -> list[Item]:
        due = self._ledger.entities(kind="historical_event", query=ENTITY_ROWS.where(
            E.data["category"].as_string() == "fiscal_levy",
            E.data["trigger_year"].as_integer() == date["year"],
            E.data["trigger_month"].as_integer() == date["month"],
            E.data["terminal_reason"].as_string().is_(None),
        ))
        gates = {subject.split(".")[1] for row in due for subject in row["data"]["trigger_gate"]}
        endings = {row["id"]: row["reason"] for row in self._ledger.entities(kind="historical_event", query=ENTITY_ROWS.with_only_columns(
            E.data["id"].as_string().label("id"), E.data["terminal_reason"].as_string().label("reason"),
        ).where(E.data["id"].as_string().in_(gates)))} if gates else {}
        return [
            {"entity": row["key"], "data": row["data"]} for row in due
            if all(endings[subject.split(".")[1]] == required.removeprefix("==")
                   for subject, required in row["data"]["trigger_gate"].items())
        ]

    def in_force(self, date: Item, decrees: Iterable[EntityView]) -> list[tuple[EntityView, LandingMode, bool]]:
        """Of the month's decrees, those its review or ruling puts in force, or whose direct edict was attempted.

        The flag says this is the direct edict's first attempt. A decree already marked is not marked again.
        """
        found = {decree.id: decree for decree in decrees}
        history: dict[UUID, dict[str, Item]] = defaultdict(dict)
        for event in self._ledger.facts(entity_id=list(found), kind=("deliberation", "ruled", "interim", "landed", "attempted")):
            if event["kind"] not in ("deliberation", "ruled") or in_month(event["detail"], date):
                history[event["entity_id"]][event["kind"]] = event["detail"]
        marks: list[tuple[EntityView, LandingMode, bool]] = []
        for decree, events in history.items():
            verdict = events.get("deliberation")
            forced = "ruled" in events and events["ruled"]["disposition"] == "forced"
            interim = bool(found[decree].data.get("interim"))
            mode: LandingMode | None = (
                "landed" if forced or (verdict and verdict["verdict"] == "准") else "attempted" if verdict and interim else None
            )
            if mode is not None and mode not in events:
                marks.append((found[decree], mode, (interim or forced) and "interim" not in events))
        return marks

    def month_decrees(self, date: Item) -> list[EntityView]:
        return [EntityView.model_validate(row) for row in self._ledger.read(queries.month_decrees(date))]

    def night_moves(self, date: Item, decrees: Iterable[EntityView], kinds: tuple[str, ...]) -> dict[int, list[tuple[str, str, str, Item]]]:
        """What each of the month's nights did there and then, by its place in the ledger.

        A night's facts name it, or the decree of that night they came of.
        """
        nights = {str(row["night"]): row["position"] for row in self._ledger.facts(
            kind="translated", date=date, query=FACT_ROWS.with_only_columns(F.entity_id.label("night"), F.position))}
        moves: dict[int, list[tuple[str, str, str, Item]]] = {position: [] for position in nights.values()}
        if nights:
            origins = nights | {str(d.id): nights[d.data["night_id"]] for d in decrees if d.data["night_id"] in nights}
            origin = F.detail["origin_ref"].as_string()
            for row in self._ledger.facts(kind=kinds, date=date, query=FACT_ROWS.with_only_columns(
                E.kind.label("entity"), E.key, F.kind, F.detail, origin.label("origin"),
            ).where(origin.in_(origins))):
                moves[origins[row["origin"]]].append((row["entity"], row["key"], row["kind"], row["detail"]))
        return moves

    def month_facts(self, date: Item, kinds: tuple[str, ...]) -> tuple[FactView, ...]:
        """The month's own events in the order they were recorded."""
        return tuple(FactView(**row) for row in self._ledger.facts(
            kind=kinds, date=date, query=FACT_ROWS.order_by(None).order_by(F.position)))

    def recent(
        self, identity: Identity, ids: list[UUID], months: Sequence[Item],
    ) -> tuple[tuple[EntityView, ...], dict[UUID, list[str]]]:
        """Entities as they stand, and what their history says of these months."""
        texts: dict[UUID, list[str]] = defaultdict(list)
        if ids:
            for fact in project_facts(self._ledger, identity, FACT_ROWS.where(
                F.entity_id.in_(ids), F.kind.in_(("changed", "reported", "handled", "completed", "arrived", "departed")),
                F.detail["text"].as_string() != "", or_(*(facts_in_month(month) for month in months)),
            )):
                texts[fact.entity_id].append(f"{fact.detail['date']['month']}月：{fact.detail['text']}")
        return self.entities(identity, ids=ids), texts

    def decree_events(self, decrees: list[UUID], kinds: tuple[str, ...]) -> dict[UUID, list[Item]]:
        events: dict[UUID, list[Item]] = defaultdict(list)
        if decrees:
            for event in self._ledger.facts(entity_id=decrees, kind=kinds):
                events[event["entity_id"]].append(event)
        return events

    def referenced(self, decrees: list[UUID]) -> set[UUID]:
        """The decrees something in the ledger came of."""
        origin = F.detail["origin_ref"].as_string()
        return {UUID(row["origin"]) for row in self._ledger.read(FACT_ROWS.with_only_columns(origin.label("origin")).where(
            origin.in_([str(decree) for decree in decrees])).distinct())} if decrees else set()

    def links(self, decrees: Sequence[EntityView]) -> dict[UUID, dict[UUID, tuple[str, str]]]:
        """The entities the ledger ties to each decree: people in its record, and whatever its landing changed."""
        if not decrees:
            return {}
        names = {name for decree in decrees for name in decree_people(decree)}
        people = {row["key"]: row["id"] for row in self._ledger.entities(
            kind="person", query=ENTITY_ROWS.with_only_columns(E.id, E.key).where(E.key.in_(names)))}
        linked = {decree.id: {people[name]: ("person", name) for name in decree_people(decree) if name in people} for decree in decrees}
        origins = {str(decree.id): decree.id for decree in decrees}
        origin = F.detail["origin_ref"].as_string()
        for row in self._ledger.read(FACT_ROWS.with_only_columns(
            F.entity_id, E.kind, E.key, origin.label("origin"),
        ).where(origin.in_(origins), E.kind != "decree").distinct()):
            linked[origins[row["origin"]]][row["entity_id"]] = row["kind"], row["key"]
        return linked

    def named_entities(self, pairs: Iterable[tuple[str, str]]) -> dict[UUID, tuple[str, str]]:
        wanted = list(pairs)
        return {row["id"]: (row["kind"], row["key"]) for row in self._ledger.read(
            ENTITY_ROWS.with_only_columns(E.id, E.kind, E.key).where(tuple_(E.kind, E.key).in_(wanted)),
        )} if wanted else {}

    def position(self, *, kind: tuple[str, ...] | None = None, date: Item | None = None) -> int:
        """The latest event, of the ledger or of these kinds in this month."""
        return self._ledger.facts(kind=kind, date=date, query=select(func.max(F.position).label("position")))[0]["position"] or 0

    def known_people(self, ids: list[UUID]) -> dict[UUID, list[str]]:
        query = select(E.id, known_people().label("people")).where(E.id.in_(ids))
        return {row["id"]: sorted(row["people"]) for row in self._ledger.read(query)} if ids else {}

    def office_holders(self, offices: tuple[str, ...]) -> tuple[Item, ...]:
        return self._ledger.read(ENTITY_ROWS.with_only_columns(E.key).where(
            E.kind == "person",
            queries.CURRENT_APPOINTMENT.where(queries.APPOINTMENT.data["office"].as_string().in_(offices)).exists(),
        ))
