"""Model navigation and row-wise reads through the existing identity projections."""

from collections.abc import Callable, Generator, Iterator
from contextlib import ExitStack, closing
from functools import partial
from itertools import batched, chain, islice
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

from sqlalchemy import ColumnElement, Select, case, column, func, literal, or_, select, true, type_coerce, union_all, values
from sqlalchemy.sql.selectable import CTE

from ming.ledger import ENTITY_COLUMNS as E, FACT_COLUMNS as F, ENTITY_ROWS, ENTITY_ORDER, FACT_ROWS, Item, Ledger, facts_in_month
from ming.middle.appointments import ALIASES, catalogue, exact_names, incumbency_record, office_pairs, office_resolution
from ming.middle.calendar import CAPITAL
from ming.middle.night import TURN_ROWS, turn_view
from ming.middle.record_pages import PageRow, RecordCursor, RecordScope, TextPage, record_page
from ming.middle.rules import CANDIDATE_LIMIT, matching_names
from ming.middle.view import (
    CATALOGUE_ROWS, ENTITY_EXPOSURE, Officials, appointment_access, character_input,
    emperor_roster_visible, entities, identity_key, project, view_parameters, visible_appointments, visible_facts, with_exposure,
)

if TYPE_CHECKING:
    from ming.middle.reading import Records
    from ming.middle.view import Identity


IN_CAPITAL = (E.data["location"].as_string() == CAPITAL) & (func.coalesce(E.data["transit_to"].as_string(), "") == "")


def resolved_keys(matches: Select[Any]) -> CTE:
    hits = matches.subquery().c
    return select(case(
        (func.max(hits.key == hits.requested), hits.requested),
        (func.count(hits.key.distinct()) == 1, func.min(hits.key)),
    ).label("key")).group_by(hits.requested).cte("resolved").prefix_with("MATERIALIZED")


class RecordQuery:
    facts: Select[Any]
    targets: Select[Any]

    def __init__(self, reader: "Records", ledger: Ledger, identity: "Identity", sources: tuple[Select[Any], Item | None], *, numeric: bool = False) -> None:
        self.reader = reader
        self.ledger = ledger
        self.identity: Identity = identity
        self.facts, opening = sources
        self.targets = ENTITY_ROWS
        self.numeric = numeric
        self.snapshot: Select[Any] | None = None
        self.snapshot_ids: CTE | None = None
        if opening is not None:
            items = func.json_each(F.detail, "$.entities").table_valued("key", "value")
            columns = [type_coerce(func.replace(func.json_extract(items.c.value, "$.id"), "-", ""), E.id.type).label("id")]
            columns.extend(type_coerce(func.json_extract(items.c.value, f"$.{field}"), E[field].type).label(field)
                           for field in ("kind", "key", "source", "data"))
            self.snapshot = select(*columns).select_from(F.position.table.join(items, true())).where(
                F.position == opening["position"],
            ).correlate(None)
            snapshot = self.snapshot.selected_columns
            self.snapshot = self.snapshot.where(emperor_roster_visible(snapshot.kind, snapshot.data))
            self.snapshot_ids = self.snapshot.with_only_columns(snapshot.id).cte("snapshot_ids").prefix_with("MATERIALIZED")

    def roster(self, query: Select[Any]) -> Select[Any]:
        if self.identity != "emperor":
            return query
        query = query.where(emperor_roster_visible(E.kind, E.data))
        if self.snapshot_ids is not None:
            query = query.where(or_(E.kind != "person", E.id.in_(select(self.snapshot_ids))))
        return query

    def eligible(self, kind: str | None, events: CTE, exposed: ColumnElement[bool] | None) -> ColumnElement[bool]:
        ids = select(events.c.entity_id)
        if isinstance(self.identity, Officials) and kind in (None, "affair"):
            links = func.json_each(func.json_array(events.c.entity_id, events.c.link)).table_valued("value")
            ids = ids.join(links, true()).with_only_columns(links.c.value)
        evidence = E.id.in_(ids)
        return evidence if exposed is None else or_(exposed, evidence)

    def visible(self, kind: str | None, events: CTE, *, targets: Select[Any] | None = None, dated: bool = False) -> Select[Any]:
        query = with_exposure(self.targets if targets is None else targets, ENTITY_EXPOSURE[identity_key(self.identity)], visible_only=False)
        return self.roster(query).where(self.eligible(kind, events, None if dated else query.selected_columns.exposure.is_not(None)))

    def directory(self, kind: str | None, date: Item | None, scope: RecordScope) -> Select[Any]:
        facts = visible_facts(self.identity, self.facts, indexed=True)
        query = self.visible(kind, facts.cte(), dated=date is not None)
        if kind is None and date is None:
            return query.with_only_columns(E.kind).order_by(None).distinct().order_by(E.kind)
        if kind == "person":
            level = scope.level
            if level is None and scope.region is None and date is None and self.identity not in ("audit", "emperor"):
                level = "在京"
            if level == "在京":
                query = query.where(IN_CAPITAL)
            if scope.region is not None or level not in (None, "在京"):
                place = E.data["location"].as_string()
                territory = E.id.table.alias().c
                region = func.coalesce(select(territory.data["region"].as_string()).where(
                    territory.kind == "territory", territory.key == place).scalar_subquery(), place)
                if scope.region is not None:
                    query = query.where(region == scope.region)
                if level not in (None, "在京"):
                    foreign = ENTITY_ROWS.with_only_columns(E.key).where(
                        E.kind == "region", E.data["kind"].as_string().in_(("外域", "草原", "邻国", "藩属")))
                    query = query.where(~IN_CAPITAL, case((region.in_(foreign), "外藩外国"), else_="各省") == level)
        else:
            for field, value in scope.model_dump(exclude_none=True, include={"department", "region", "level"}).items():
                query = query.where(E.data[field].as_string() == value)
        return query.with_only_columns(E.kind, E.key, case(
            (query.selected_columns.exposure == "full",
             func.coalesce(E.data["description"].as_string(), E.data["distinction"].as_string())),
        ).label("description"))

    def navigation(self, kind: str | None, date: Item | None, scope: RecordScope, cursor: RecordCursor) -> Item:
        if cursor.text is not None:
            return {"status": "invalid_cursor"}
        if kind is not None:
            self.facts = self.history(kind, self.targets)
        if date is not None:
            self.facts = self.facts.where(facts_in_month(date))
        query = self.directory(kind, date, scope)
        field = "department" if kind == "office" else (
            "region" if kind == "territory" and scope.region is None else "level" if kind == "territory" else None
        )
        if not cursor.grouped:
            page = record_page(partial(self.listing, query, kind, date), cursor)
            if "next" not in page or field is None or getattr(scope, field) is not None:
                return {"status": "not_found"} if page == {"catalogue": []} and kind and date is None and not scope.after else page
            cursor = RecordCursor(grouped=True)
        if field is None:
            return {"status": "invalid_cursor"}
        group = E.data[field].as_string()
        query = query.with_only_columns(group.label(field), func.count().label("count")).order_by(None).group_by(group).order_by(group)
        return record_page(partial(self.listing, query, kind, date), cursor)

    def listing(self, query: Select[Any], kind: str | None, date: Item | None, cursor: RecordCursor) -> Generator[Item]:
        if kind is None and date is None:
            parameters = view_parameters(self.ledger, self.identity, targets="root")
        else:
            targets = self.targets
            if date is not None:
                # Dated directories use events, never the holders' profiles.
                targets = targets.where(E.kind != "person", E.id.in_(self.facts.with_only_columns(F.entity_id).order_by(None)))
            parameters = view_parameters(
                self.ledger, self.identity, kind, targets=None if kind == "person" else targets,
                history=None if date is None and kind == "person" else self.facts,
            )
        parameters["read_kind"] = kind or "office"
        with closing(self.ledger.scan(query.offset(cursor.row), parameters)) as rows:
            yield from ({"catalogue": [row]} for row in rows)

    def history(self, kind: str | None, targets: Select[Any], *, linked: bool = True) -> Select[Any]:
        if linked and isinstance(self.identity, Officials) and kind in (None, "affair"):
            rows = targets.with_only_columns(E.id, E.kind).order_by(None).cte("history_targets").prefix_with("MATERIALIZED").c
            return self.facts.where(or_(
                F.entity_id.in_(select(rows.id)),
                F.affair_id.in_(select(rows.id).where(rows.kind == "affair")),
            ))
        return self.facts.where(F.entity_id.in_(targets.with_only_columns(E.id).order_by(None)))

    def lookup(self, kind: str | None, keys: list[str], date: Item | None, cursor: RecordCursor) -> Generator[Item]:
        # Visibility can remove an alias owner. Resolve against the visible
        # matches, including other kinds sharing the same canonical key.
        found = self.ledger.read(exact_names(self.targets.with_only_columns(E.id, E.key), keys))
        if len({row["requested"] for row in found}) != len(keys):
            yield {"type": "miss"}
            return
        matches = values(column("id", E.id.type), column("requested")).data([
            (row["id"], row["requested"]) for row in found
        ]).cte("matches").c
        selection = self.targets.where(E.key.in_({row["key"] for row in found}))
        # A witness's linked experience is not a decree reference of the affair.
        parameters = view_parameters(
            self.ledger, self.identity, kind, targets=selection, history=self.history(kind, selection, linked=False),
        )
        parameters["read_kind"] = kind or "office"
        events = visible_facts(self.identity, self.history(kind, selection), indexed=True).add_columns(
            (facts_in_month(date) if date else true()).label("in_month"),
        ).cte("events").prefix_with("MATERIALIZED")
        query = self.visible(kind, events, targets=selection)
        visible = query.with_only_columns(
            E.id, E.kind, E.key, ENTITY_ORDER.label("position"), query.selected_columns.exposure,
        ).order_by(None).cte("visible").prefix_with("MATERIALIZED").c
        resolved = resolved_keys(select(visible.key, matches.requested).where(visible.id == matches.id))
        targets = select(visible.id, visible.kind, visible.exposure, visible.position).where(
            select(func.count(resolved.c.key)).scalar_subquery() == len(keys),
            visible.key.in_(select(resolved.c.key)),
        ).cte("targets").prefix_with("MATERIALIZED")
        positions = self.positions(events, targets).offset(cursor.row)
        # A visible target with an empty month is not a miss.
        miss = select(literal("miss"), literal(None), literal(None), literal(None)).where(~select(targets).exists())
        yield from self.ledger.scan(select(union_all(select(positions.subquery()), miss).subquery()), parameters)

    def visible_names(self, kind: str | None, targets: Select[Any], page: TextPage) -> tuple[Item, ...]:
        """Names need seat and decree permissions, but never account balances."""
        parameters = view_parameters(self.ledger, self.identity, kind)
        if kind in (None, "decree") and parameters["identity"] in ("open", "public", "official"):
            seats = targets.where(E.kind == "incumbency").with_only_columns(E.id).order_by(None)
            appointment_access(
                self.ledger, parameters, [E.id.in_(seats)] if kind is None else [],
                targets, self.facts.where(F.entity_id.in_(seats)) if kind is None else None,
            )
        parameters["read_kind"] = kind or "office"
        exposed = ENTITY_EXPOSURE[identity_key(self.identity)].is_not(None)
        names = self.roster(targets).with_only_columns(E.id, exposed.label("visible")).order_by(None).cte("names").prefix_with("MATERIALIZED").c
        hidden = self.targets.where(E.id.in_(select(names.id).where(~names.visible)))
        events = visible_facts(self.identity, self.history(kind, hidden), indexed=True).cte()
        visible = self.targets.join(names.id.table, E.id == names.id).where(self.eligible(kind, events, names.visible))
        # Apply the suggestion cap after visibility, never to the unfiltered subquery.
        query = (visible.with_only_columns(ALIASES) if page.cursor.text and page.cursor.text.entity
                 else visible.with_only_columns(E.kind, E.key, ALIASES).limit(CANDIDATE_LIMIT))
        return self.ledger.read(page.clip(query), parameters)

    def candidate_fields(self, page: TextPage, candidates: Item) -> Item:
        """Locate paths only for candidates already selected by the visible read."""
        result: Item = {}
        for kind, names in candidates.items():
            for key, aliases in names.items():
                if aliases:
                    aliases = page.whole("aliases", entity=(kind, key), payload=(
                        aliases, aliases, ENTITY_ROWS.where(E.kind == kind, E.key == key).with_only_columns(ALIASES),
                    ))
                    aliases = cast(list[str], []) if aliases.get("value") == [] else aliases
                result.setdefault(kind, {})[key] = aliases
        return result

    def office_material(self, names: list[str], date: Item | None, cursor: RecordCursor) -> Generator[PageRow]:
        page = TextPage(self.ledger, cursor, numeric=self.numeric)
        ids: list[UUID] = []
        records = self.reader.office_records(
            self.identity, names[cursor.row:], prepare=page.clip,
            office_view=lambda office: (
                entity if self.numeric else entity.model_copy(update={"data": character_input(entity.data)})
                for entity in entities(
                    self.ledger, self.identity,
                    {"kind": "office", "key": office},
                    opening=self.snapshot, prepare=page,
                )
            ),
        )
        for index, record in enumerate(records, start=cursor.row):
            ids.extend(UUID(item["entity_id"]) for item in record.get("appointments", ()) if item["entity_id"] is not None)
            page.cursor = page.cursor.model_copy(update={"row": index})
            if "names_and_aliases" in record:
                record["names_and_aliases"] = self.candidate_fields(page, record["names_and_aliases"])
            yield page.render({"offices": [record]} if len(names) > 1 else record)
            page.cursor = page.cursor.model_copy(update={"clipped": False})
        # Prior-page headers need only a batch of visible IDs, not their bodies.
        keys = [incumbency_record(pair, [])[0] for name in names[:cursor.row]
                if (pair := office_resolution(office_pairs(self.ledger, name)))]
        if keys:
            prior = select(E.id).where(E.kind == "incumbency", E.key.in_(keys))
            ids.extend(row["id"] for row in visible_appointments(self.ledger, self.identity, self.ledger.read(prior)))
        if not ids:
            return
        offset = max(0, cursor.row - len(names))
        facts = self.facts.where(F.entity_id.in_(ids))
        if date is not None:
            facts = facts.where(facts_in_month(date))
        parameters = view_parameters(self.ledger, self.identity, "incumbency", history=facts)
        events = visible_facts(self.identity, facts, indexed=True).cte("events").prefix_with("MATERIALIZED")
        with closing(self.ledger.scan(self.positions(events).offset(offset), parameters)) as rows:
            yield from self.material(rows, "incumbency", cursor, len(names))

    def positions(self, events: CTE, targets: CTE | None = None) -> Select[Any]:
        event = events.c
        facts = select(literal("fact").label("type"), event.entity_id.label("id"), event.position, event.entity_order)
        if targets is None:
            return facts.order_by(event.entity_order, event.position)
        target = targets.c
        allowed = target.exposure.is_not(None) if self.snapshot_ids is None else target.id.in_(select(self.snapshot_ids))
        sources = [select(literal("entity").label("type"), target.id, literal(0).label("position"),
                          target.position.label("entity_order")).where(allowed)]
        ids = select(target.id)
        selected = event.entity_id.in_(ids)
        if isinstance(self.identity, Officials):
            selected = or_(selected, event.link.in_(ids))
        if self.identity not in ("audit", "world") and self.snapshot is None:
            nights = ids.where(target.kind == "night", allowed)
            sources.append(FACT_ROWS.with_only_columns(
                literal("turn"), F.entity_id, F.position, ENTITY_ORDER,
            ).where(F.entity_id.in_(nights), F.kind == "turn").order_by(None))
            selected &= ~(event.entity_id.in_(nights) & (event.kind == "turn"))
        source = union_all(*sources, facts.where(selected, event.in_month)).subquery()
        return select(source).order_by(source.c.type, source.c.entity_order, source.c.position)

    def named_page(self, kind: str | None, keys: list[str], date: Item | None, cursor: RecordCursor) -> Generator[PageRow]:
        with closing(self.lookup(kind, keys, date, cursor)) as rows:
            first = next(rows, None)
            if first is None:
                return
            if first["type"] == "miss":
                page = TextPage(self.ledger, cursor, numeric=self.numeric)
                near = matching_names(self.targets.with_only_columns(E.kind, E.key, ALIASES), keys)
                candidates = catalogue(self.visible_names(kind, near.limit(None), page))
                if not candidates:
                    yield {"status": "not_found"}
                elif not cursor.row:
                    yield page.render({"status": "not_found", "names_and_aliases": self.candidate_fields(page, candidates)})
                return
            yield from self.material(chain([first], rows), kind, cursor)

    def material(self, rows: Iterator[Item], kind: str | None, cursor: RecordCursor, prefix: int = 0) -> Generator[PageRow]:
        positions = enumerate(rows, start=max(cursor.row, prefix))
        if cursor.clipped:
            yield from self.pieces(tuple(islice(positions, 1)), cursor, kind)
            cursor = cursor.model_copy(update={"clipped": False})
        for batch in batched(positions, 1 if cursor.text or cursor.character else 64):
            yield from self.pieces(batch, cursor, kind)

    def pieces(self, batch: tuple[tuple[int, Item], ...], cursor: RecordCursor, kind: str | None) -> Generator[PageRow]:
        with ExitStack() as stack:
            for category in ("entity", "fact", "turn"):
                selected = [(index, row) for index, row in batch if row["type"] == category]
                if not selected:
                    continue
                page = TextPage(self.ledger, cursor, numeric=self.numeric)
                if category == "entity":
                    ids = [row["id"] for _, row in selected]
                    views = stack.enter_context(closing(entities(
                        self.ledger, self.identity, {"kind": kind, "night_turns": False, "ids": ids},
                        opening=self.snapshot, prepare=page,
                    )))
                    records = (({"entities": [entity.model_dump(mode="json")], "facts": []}, None) for entity in views)
                elif category == "turn":
                    records = (({"turns": [{"night_id": str(item["entity_id"]), **turn_view(item).model_dump(mode="json")}]}, item)
                               for item in self.ledger.read(page.clip(TURN_ROWS.where(F.position.in_([row["position"] for _, row in selected])))))
                else:
                    query = FACT_ROWS.where(F.position.in_([row["position"] for _, row in selected]))
                    parameters = view_parameters(self.ledger, self.identity, kind, history=query)
                    rows = stack.enter_context(closing(self.ledger.scan(page.clip(visible_facts(self.identity, query)), parameters)))
                    records = (({"entities": [], "facts": [project(self.identity, item).model_dump(mode="json")]}, item)
                               for item in rows)
                for (index, _row), (record, original) in zip(selected, records, strict=True):
                    page.cursor = cursor.model_copy(update={"row": index})
                    if original is not None:
                        projected = record["turns" if category == "turn" else "facts"][0]
                        source = page.source = FACT_ROWS.where(F.position == _row["position"])
                        projected["emperor_words"] = page.whole("emperor_words", payload=(projected["emperor_words"], original["emperor_words"], source))
                        if category == "turn":
                            projected["scene"] = page.whole("detail", payload=(projected["scene"], original["detail"]["scene"], source), path="$.scene")
                        else:
                            projected["detail"] = page.whole("detail", payload=(projected["detail"], original["detail"], source))
                    yield page.render(record if self.numeric else character_input(record))

    def narrow(self, kind: str | None) -> None:
        """What this lookup may reach. ADR 0014: a model reads a historical event only while its conditions hold, or once settled."""
        if kind is not None:
            self.targets = self.targets.where(E.kind == kind)
        if kind in (None, "historical_event") and self.identity in ("world", "open"):
            due = [event["entity"] for event in self.reader.events_due(self.reader.calendar().data)[0]]
            self.targets = self.targets.where(or_(
                E.kind != "historical_event", E.data["terminal_state"].as_string().is_not(None), E.key.in_(due)))

    def run(
        self, kind: str | None, key: str | list[str] | None, date: Item | None,
        *, scope: RecordScope, cursor: RecordCursor,
    ) -> Item:
        if (scope.department is not None and kind != "office" or
                (scope.region is not None or scope.level is not None) and kind not in ("territory", "person")):
            return {"status": "invalid_scope"}
        target = "incumbency" if key and kind == "office" else kind
        self.narrow(target)
        source: Callable[[RecordCursor], Generator[PageRow]]
        if key and cursor.text is not None and cursor.text.entity is not None:
            entity = cursor.text.entity
            page = TextPage(self.ledger, cursor, numeric=self.numeric)
            selection = (E.kind == entity[0], E.key == entity[1])
            if cursor.text.column == "aliases":
                if kind in {"office", "incumbency"}:
                    aliases = self.ledger.read(page.clip(CATALOGUE_ROWS.where(*selection).with_only_columns(ALIASES)))
                else:
                    aliases = self.visible_names(kind, self.targets.where(*selection), page)
                page.source = ENTITY_ROWS.where(*selection).with_only_columns(ALIASES)
                source = lambda _: (page.render(row) for row in aliases)
            elif cursor.text.column == "data" and entity[0] == "office" and kind in {None, "office", "incumbency"}:
                source = lambda _: (page.render({"entities": [row.model_dump(mode="json")]}) for row in entities(
                    self.ledger, self.identity,
                    {"kind": "office", "key": entity[1]},
                    opening=self.snapshot, prepare=page,
                ))
            else:
                return {"status": "invalid_cursor"}
        elif key and kind in {"office", "incumbency"}:
            names = [key] if isinstance(key, str) else key
            source = partial(self.office_material, names, date)
        elif key:
            source = partial(self.named_page, kind, list(dict.fromkeys([key] if isinstance(key, str) else key)), date)
        else:
            return self.navigation(kind, date, scope, cursor)
        if cursor.text is not None:
            with closing(source(cursor)) as rows:
                return cast(Item, next(rows, {"status": "invalid_cursor"}))
        return record_page(source, cursor)
