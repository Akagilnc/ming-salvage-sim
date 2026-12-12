"""Model navigation and row-wise reads through the existing identity projections."""

from collections import Counter
from collections.abc import Callable, Generator, Iterator
from contextlib import ExitStack, closing
from functools import partial
from itertools import batched, chain, islice
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

from sqlalchemy import JSON, Select, case, func, literal, or_, select, true, type_coerce, union_all
from sqlalchemy.sql.selectable import CTE

from ming.ledger import ENTITY_COLUMNS as E, FACT_COLUMNS as F, ENTITY_ROWS, ENTITY_ORDER, FACT_ROWS, Item, Ledger, facts_in_month
from ming.middle.appointments import ALIASES, catalogue, exact_names, incumbency_record, office_pairs
from ming.middle.night import TURN_ROWS, turn_view
from ming.middle.record_pages import PageRow, RecordCursor, RecordScope, TextPage, record_page
from ming.middle.rules import CANDIDATE_LIMIT, matching_names
from ming.middle.view import (
    AFFAIR_ID, CATALOGUE_ROWS, ENTITY_EXPOSURE, PERSONAL, Officials, character_input, decree_access,
    entities, identity_key, project, view_parameters, visible_appointments, visible_facts, with_exposure,
)

if TYPE_CHECKING:
    from ming.middle.reading import Records
    from ming.middle.view import Identity


def resolved_keys(names: Select[Any], keys: list[str]) -> CTE:
    hits = exact_names(names, keys, names.selected_columns.aliases).subquery().c
    return select(case(
        (func.max(hits.key == hits.requested), hits.requested),
        (func.count(hits.key.distinct()) == 1, func.min(hits.key)),
    ).label("key")).group_by(hits.requested).cte("resolved").prefix_with("MATERIALIZED")


class RecordQuery:
    facts: Select[Any]
    targets: Select[Any]
    parameters: Item

    def __init__(self, reader: "Records", ledger: Ledger, identity: "Identity", sources: tuple[Select[Any], Item | None], *, numeric: bool = False) -> None:
        self.reader = reader
        self.ledger = ledger
        self.identity: Identity = identity
        self.facts, opening = sources
        self.targets = ENTITY_ROWS
        self.numeric = numeric
        self.snapshot: Select[Any] | None = None
        if opening is not None:
            items = func.json_each(F.detail, "$.entities").table_valued("key", "value")
            columns = [type_coerce(func.replace(func.json_extract(items.c.value, "$.id"), "-", ""), E.id.type).label("id")]
            columns.extend(type_coerce(func.json_extract(items.c.value, f"$.{field}"), E[field].type).label(field)
                           for field in ("kind", "key", "source", "data"))
            self.snapshot = select(*columns).select_from(F.position.table.join(items, true())).where(
                F.position == opening["position"],
            ).correlate(None)

    def visible(self, kind: str | None, events: CTE, *, dated: bool = False) -> Select[Any]:
        # Only narrow identity decisions are shared. Bodies stay on the ledger
        # until the pager asks for the corresponding authorized positions.
        query = with_exposure(self.targets, ENTITY_EXPOSURE[identity_key(self.identity)], visible_only=False)
        ids = select(events.c.entity_id)
        if isinstance(self.identity, Officials) and kind in (None, "affair"):
            targets = func.json_each(func.json_array(events.c.entity_id, events.c.link)).table_valued("value")
            ids = ids.join(targets, true()).with_only_columns(targets.c.value)
        eligible = E.id.in_(ids)
        if not dated:
            eligible = or_(query.selected_columns.exposure.is_not(None), eligible)
        return query.where(eligible)

    def directory(self, kind: str | None, date: Item | None, scope: RecordScope) -> Select[Any]:
        facts = visible_facts(self.identity, self.facts, indexed=True, attached=self.parameters.get("attached"))
        query = self.visible(kind, facts.cte(), dated=date is not None)
        if kind is None and date is None:
            return query.with_only_columns(E.kind).order_by(None).distinct().order_by(E.kind)
        for field, value in scope.model_dump(exclude_none=True, include={"department", "region", "level"}).items():
            query = query.where(E.data[field].as_string() == value)
        return query.with_only_columns(E.kind, E.key, case(
            (query.selected_columns.exposure == "full",
             func.coalesce(E.data["description"].as_string(), E.data["distinction"].as_string())),
        ).label("description"))

    def navigation(
        self, kind: str | None, date: Item | None, scope: RecordScope, cursor: RecordCursor,
        attachments: Select[Any] | None = None,
    ) -> Item:
        if cursor.text is not None:
            return {"status": "invalid_cursor"}
        if kind is None and date is None:
            self.parameters = view_parameters(self.ledger, self.identity, targets="root", history=attachments)
        else:
            targets = self.targets
            if date is not None:
                self.facts = self.facts.where(facts_in_month(date))
                # Dated directories use events, never the holders' profiles.
                targets = targets.where(E.kind != "person", E.id.in_(self.facts.with_only_columns(F.entity_id).order_by(None)))
            self.parameters = view_parameters(
                self.ledger, self.identity, kind, targets=None if kind == "person" else targets,
                history=None if date is None and kind == "person" else self.facts,
            )
        self.parameters["read_kind"] = kind or "office"
        query = self.directory(kind, date, scope)
        field = "department" if kind == "office" else (
            "region" if kind == "territory" and scope.region is None else "level" if kind == "territory" else None
        )
        if cursor.grouped and field is None:
            return {"status": "invalid_cursor"}
        if field and not cursor.grouped and getattr(scope, field) is None:
            query = query.add_columns(E.data[field].as_string().label("group_key"))
        if cursor.grouped and field:
            group = E.data[field].as_string()
            query = query.with_only_columns(group.label(field), func.count().label("count")).order_by(None).group_by(group).order_by(group)
        counts: Counter[str] = Counter()
        with closing(self.ledger.scan(query.offset(max(0, cursor.row - 1)), self.parameters)) as rows:
            if cursor.row and next(rows, None) is None:
                return {"status": "invalid_cursor"}
            page = record_page(lambda _: self.listing(rows, counts), cursor, positioned=True)
            if "next" in page and counts and field:
                counts.update(row["group_key"] for row in rows)
                return record_page(lambda _: ({"catalogue": [{field: key, "count": counts[key]}]} for key in sorted(counts)), RecordCursor(grouped=True))
            return {"status": "not_found"} if page == {"catalogue": []} and kind and date is None and not scope.after else page

    def listing(self, rows: Iterator[Item], counts: Counter[str]) -> Generator[Item]:
        for row in rows:
            if "group_key" in row:
                counts[row.pop("group_key")] += 1
            yield {"catalogue": [row]}

    def lookup(self, kind: str | None, keys: list[str], date: Item | None) -> tuple[Select[Any] | None, Select[Any] | None]:
        names = self.targets.with_only_columns(E.id, E.kind, E.key, ALIASES)
        # These names do not depend on a single historical event. Resolve first,
        # so a suggestion or an incomplete multi-name lookup never reads dossiers.
        candidates: list[UUID] = []
        links: list[str] = []
        if kind == "person" or (isinstance(self.identity, Officials) and kind in ("account", "faction")):
            found = self.ledger.read(select(resolved_keys(names, keys)))
            if len(found) != len(keys) or any(row["key"] is None for row in found):
                return None, matching_names(names.with_only_columns(E.kind, E.key, ALIASES), keys)
            selected = E.key.in_({row["key"] for row in found})
            if date:
                self.facts = self.facts.where(facts_in_month(date))
                date = None
        else:
            matches = self.ledger.read(matching_names(names, keys).limit(None).with_only_columns(E.id, E.kind, E.key))
            if not matches:
                return None, None
            candidates = [row["id"] for row in matches]
            if isinstance(self.identity, Officials) and kind in (None, "affair"):
                links = [str(row["id"]) for row in matches if row["kind"] == "affair"]
            # An alias may also select another visible entity with the same key.
            selected = E.key.in_({row["key"] for row in matches}) if kind is None else E.id.in_(candidates)
        self.targets = self.targets.where(selected)
        if links:
            selected = or_(selected, PERSONAL & AFFAIR_ID.in_(links))
        self.facts = self.facts.where(selected)
        self.parameters = view_parameters(self.ledger, self.identity, kind, targets=self.targets, history=self.facts)
        self.parameters["read_kind"] = kind or "office"
        events = visible_facts(self.identity, self.facts, indexed=True).add_columns(
            (facts_in_month(date) if date else true()).label("in_month"),
        ).cte("events").prefix_with("MATERIALIZED")
        query = self.visible(kind, events)
        visible = query.with_only_columns(
            E.id, E.kind, E.key, ALIASES, ENTITY_ORDER.label("position"), query.selected_columns.exposure,
        ).order_by(None).cte("visible").prefix_with("MATERIALIZED").c
        targets = select(visible.id, visible.kind, visible.exposure, visible.position)
        near = None
        if candidates:
            resolved = resolved_keys(select(visible.key, visible.aliases), keys)
            targets = targets.where(
                select(func.count(resolved.c.key)).scalar_subquery() == len(keys),
                visible.key.in_(select(resolved.c.key)),
            )
            near = select(visible.kind, visible.key, visible.aliases).where(
                visible.id.in_(candidates),
            ).order_by(visible.position).limit(CANDIDATE_LIMIT)
        selected_rows = targets.cte("targets").prefix_with("MATERIALIZED")
        if near is not None:
            # A miss with no candidates still differs from a resolved, empty month.
            suggestions = near.subquery()
            near = select(suggestions).select_from(select(literal(1)).subquery().outerjoin(suggestions, true())).where(
                ~select(selected_rows).exists(),
            )
        return self.positions(events, selected_rows), near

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
        ids: dict[UUID, None] = {}
        previous = dict.fromkeys(names[:cursor.row])
        records = self.reader.office_records(
            self.identity, names[cursor.row:], parameters=self.parameters, prepare=page.clip,
            office_view=lambda office: (
                entity if self.numeric else entity.model_copy(update={"data": character_input(entity.data)})
                for entity in entities(
                    self.ledger, self.identity,
                    {"kind": "office", "key": office, "query": CATALOGUE_ROWS, "parameters": self.parameters},
                    opening=self.snapshot, prepare=page,
                )
            ),
        )
        for index, record in enumerate(records, start=cursor.row):
            previous.pop(names[index], None)
            ids.update((UUID(item["entity_id"]), None) for item in record.get("appointments", ()) if item["entity_id"] is not None)
            page.cursor = page.cursor.model_copy(update={"row": index})
            if "names_and_aliases" in record:
                record["names_and_aliases"] = self.candidate_fields(page, record["names_and_aliases"])
            yield page.render({"offices": [record]} if len(names) > 1 else record)
            page.cursor = page.cursor.model_copy(update={"clipped": False})
        keys: list[str] = []
        for name in previous:
            pairs, resolution = office_pairs(self.ledger, name, partial(visible_appointments, self.ledger, self.parameters))
            if resolution["status"] == "resolved":
                keys.extend(incumbency_record(pair, [])[0] for pair in pairs)
        if keys:
            prior = select(E.id).where(E.kind == "incumbency", E.key.in_(keys), ~E.id.in_(ids))
            ids.update((row["id"], None) for row in visible_appointments(self.ledger, self.parameters, self.ledger.read(prior)))
        offset = max(0, cursor.row - len(names))
        if not ids and not offset:
            return
        facts = self.facts.where(F.entity_id.in_(ids))
        if date is not None:
            facts = facts.where(facts_in_month(date))
        if isinstance(self.identity, Officials):
            decree_access(self.ledger, self.parameters, (), history=facts)
        events = visible_facts(self.identity, facts, indexed=True).cte().prefix_with("MATERIALIZED")
        query = self.positions(events).offset(max(0, offset - 1))
        with closing(self.ledger.scan(query, self.parameters)) as rows:
            if offset and next(rows, None) is None:
                yield {"status": "invalid_cursor"}
                return
            yield from self.material(rows, "incumbency", cursor, len(names))

    def positions(self, events: CTE, targets: CTE | None = None) -> Select[Any]:
        event = events.c
        affair = E.id.table.alias().c
        facts = select(
            literal("fact").label("type"), event.entity_id.label("id"), event.position, event.entity_order,
            event.exposure, select(affair.key).where(affair.id == event.link).scalar_subquery().label("affair"),
        )
        if targets is None:
            return facts.order_by(event.entity_order, event.position)
        target = targets.c
        allowed = target.exposure.is_not(None) if self.snapshot is None else target.id.in_(
            self.snapshot.with_only_columns(self.snapshot.selected_columns.id),
        )
        sources = [select(literal("entity").label("type"), target.id, literal(0).label("position"),
                          target.position.label("entity_order"), target.exposure, literal(None).label("affair")).where(allowed)]
        ids = select(target.id)
        selected = event.entity_id.in_(ids)
        if isinstance(self.identity, Officials):
            selected = or_(selected, event.link.in_(ids))
        if self.identity not in ("audit", "world") and self.snapshot is None:
            nights = ids.where(target.kind == "night", allowed)
            sources.append(FACT_ROWS.with_only_columns(
                literal("turn"), F.entity_id, F.position, ENTITY_ORDER, literal(None), literal(None),
            ).where(F.entity_id.in_(nights), F.kind == "turn").order_by(None))
            selected &= ~(event.entity_id.in_(nights) & (event.kind == "turn"))
        source = union_all(*sources, facts.where(selected, event.in_month)).subquery()
        return select(source).order_by(source.c.type, source.c.entity_order, source.c.position)

    def named_page(self, kind: str | None, keys: list[str], date: Item | None, cursor: RecordCursor) -> Item:
        page = TextPage(self.ledger, cursor, numeric=self.numeric)
        positions, candidates = self.lookup(kind, keys, date)
        if positions is None and candidates is None:
            return {"status": "not_found"}
        query = positions.offset(max(0, cursor.row - 1)) if positions is not None else None
        if candidates is not None:
            near = page.clip(candidates).subquery()
            miss = select(literal("miss").label("type"), literal(None), literal(None), literal(None), literal(None), literal(None), near)
            if query is None:
                self.parameters = {}
                query = miss
            else:
                exact = select(query.subquery(), literal(None).label("kind"), literal(None).label("key"), literal(None, JSON).label("aliases"))
                query = select(union_all(exact, miss).subquery())
        assert query is not None
        with closing(self.ledger.scan(query, self.parameters)) as rows:
            first = next(rows, None)
            if positions is None or first and first["type"] == "miss":
                if first is None or first["kind"] is None:
                    return {"status": "not_found"}
                result: Item = {"status": "not_found"}
                result["names_and_aliases"] = self.candidate_fields(page, catalogue(chain([first], rows)))
                return record_page(lambda position: (page.render(row) for row in (result,)[position.row:]), cursor)
            if first is None and cursor.row:
                return {"status": "invalid_cursor"}
            source = self.material(chain([first] if first and not cursor.row else [], rows), kind, cursor)
            with closing(source):
                if cursor.text is not None:
                    return cast(Item, next(source, {"status": "invalid_cursor"}))
                return record_page(lambda _: source, cursor, positioned=True)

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
                    allowed = {row["id"]: row["exposure"] for _, row in selected}
                    views = stack.enter_context(closing(entities(
                        self.ledger, self.identity, {"kind": kind, "night_turns": False, "ids": list(allowed), "parameters": self.parameters,
                            "query": ENTITY_ROWS.add_columns(case(allowed, value=E.id).label("exposure"))},
                        opening=self.snapshot, prepare=page,
                    )))
                    records = (({"entities": [entity.model_dump(mode="json")], "facts": []}, None) for entity in views)
                elif category == "turn":
                    records = (({"turns": [{"night_id": str(item["entity_id"]), **turn_view(item).model_dump(mode="json")}]}, item)
                               for item in self.ledger.read(page.clip(TURN_ROWS.where(F.position.in_([row["position"] for _, row in selected])))))
                else:
                    exposures = {row["position"]: row["exposure"] for _, row in selected}
                    query = FACT_ROWS.where(F.position.in_(exposures)).add_columns(
                        E.key.label("person"), case(exposures, value=F.position).label("exposure"),
                    )
                    rows = stack.enter_context(closing(self.ledger.scan(page.clip(query))))
                    records = (({"entities": [], "facts": [project(self.identity, dict(item, affair=row["affair"])).model_dump(mode="json")]}, item)
                               for (_, row), item in zip(selected, rows, strict=True))
                for (index, _row), (record, original) in zip(selected, records, strict=True):
                    page.cursor = cursor.model_copy(update={"row": index})
                    if original is not None:
                        projected = record["turns" if category == "turn" else "facts"][0]
                        source = cast(Select[Any], page.source).where(F.position == _row["position"])
                        projected["emperor_words"] = page.whole("emperor_words", payload=(projected["emperor_words"], original["emperor_words"], source))
                        if category == "turn":
                            projected["scene"] = page.whole("detail", payload=(projected["scene"], original["detail"]["scene"], source), path="$.scene")
                        else:
                            projected["detail"] = page.whole("detail", payload=(projected["detail"], original["detail"], source))
                    yield page.render(record if self.numeric else character_input(record))

    def run(
        self, kind: str | None, key: str | list[str] | None, date: Item | None,
        *, scope: RecordScope, cursor: RecordCursor,
    ) -> Item:
        if (scope.department is not None and kind != "office" or
                (scope.region is not None or scope.level is not None) and kind != "territory"):
            return {"status": "invalid_scope"}
        target = "incumbency" if key and kind == "office" else kind
        if target is not None:
            selected = E.kind == target
            self.targets = self.targets.where(selected)
            if target == "affair" and isinstance(self.identity, Officials):
                selected = or_(selected, (E.kind == "person") & PERSONAL & AFFAIR_ID.is_not(None))
            self.facts = self.facts.where(selected)
        source: Callable[[RecordCursor], Generator[PageRow]]
        if key and cursor.text is not None and cursor.text.entity is not None:
            entity = cursor.text.entity
            page = TextPage(self.ledger, cursor, numeric=self.numeric)
            selection = (E.kind == entity[0], E.key == entity[1])
            self.targets = self.targets.where(*selection)
            self.facts = self.facts.where(or_(
                (E.kind == entity[0]) & (E.key == entity[1]),
                PERSONAL & func.replace(AFFAIR_ID, "-", "").in_(self.targets.with_only_columns(E.id)),
            ))
            self.parameters = view_parameters(self.ledger, self.identity, target, targets=self.targets, history=self.facts)
            self.parameters["read_kind"] = kind or "office"
            if cursor.text.column == "aliases":
                visible = CATALOGUE_ROWS if kind in {"office", "incumbency"} else self.visible(kind, visible_facts(self.identity, self.facts, indexed=True).cte())
                aliases = self.ledger.read(page.clip(visible.where(*selection).with_only_columns(ALIASES)), self.parameters)
                page.source = ENTITY_ROWS.where(*selection).with_only_columns(ALIASES)
                source = lambda _: (page.render(row) for row in aliases)
            elif cursor.text.column == "data" and entity[0] == "office" and kind in {None, "office", "incumbency"}:
                source = lambda _: (page.render({"entities": [row.model_dump(mode="json")]}) for row in entities(
                    self.ledger, self.identity,
                    {"kind": "office", "key": entity[1], "query": CATALOGUE_ROWS, "parameters": self.parameters},
                    opening=self.snapshot, prepare=page,
                ))
            else:
                return {"status": "invalid_cursor"}
        elif key and kind in {"office", "incumbency"}:
            self.parameters = view_parameters(self.ledger, self.identity, target)
            names = [key] if isinstance(key, str) else key
            source = partial(self.office_material, names, date)
        elif key:
            return self.named_page(kind, list(dict.fromkeys([key] if isinstance(key, str) else key)), date, cursor)
        else:
            return self.navigation(kind, date, scope, cursor)
        if cursor.text is not None:
            with closing(source(cursor)) as rows:
                return cast(Item, next(rows, {"status": "invalid_cursor"}))
        return record_page(source, cursor, positioned=True)
