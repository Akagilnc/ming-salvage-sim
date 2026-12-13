"""Model navigation and row-wise reads through the existing identity projections."""

from collections import Counter
from collections.abc import Callable, Generator, Iterator
from contextlib import ExitStack, closing
from functools import partial
from itertools import batched, chain, islice
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

from sqlalchemy import ColumnElement, Select, case, column, func, literal, or_, select, true, type_coerce, union_all, values
from sqlalchemy.sql.selectable import CTE

from ming.ledger import ENTITY_COLUMNS as E, FACT_COLUMNS as F, ENTITY_ROWS, ENTITY_ORDER, FACT_ROWS, Item, Ledger, facts_in_month
from ming.middle.appointments import ALIASES, catalogue, exact_names, incumbency_record, office_pairs
from ming.middle.night import TURN_ROWS, turn_view
from ming.middle.record_pages import PageRow, RecordCursor, RecordScope, TextPage, record_page
from ming.middle.rules import CANDIDATE_LIMIT, matching_names
from ming.middle.view import (
    CATALOGUE_ROWS, ENTITY_EXPOSURE, PERSONAL, Officials, appointment_access, character_input, decree_access,
    entities, identity_key, project, view_parameters, visible_appointments, visible_facts, with_exposure,
)

if TYPE_CHECKING:
    from ming.middle.reading import Records
    from ming.middle.view import Identity


def resolved_keys(matches: Select[Any]) -> CTE:
    hits = matches.subquery().c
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

    def eligible(self, kind: str | None, events: CTE, exposed: ColumnElement[bool] | None) -> ColumnElement[bool]:
        ids = select(events.c.entity_id)
        if isinstance(self.identity, Officials) and kind in (None, "affair"):
            links = func.json_each(func.json_array(events.c.entity_id, events.c.link)).table_valued("value")
            ids = ids.join(links, true()).with_only_columns(links.c.value)
        evidence = E.id.in_(ids)
        return evidence if exposed is None else or_(exposed, evidence)

    def visible(self, kind: str | None, events: CTE, *, targets: Select[Any] | None = None, dated: bool = False) -> Select[Any]:
        # Only narrow identity decisions are shared. Bodies stay on the ledger
        # until the pager asks for the corresponding authorized positions.
        query = with_exposure(self.targets if targets is None else targets, ENTITY_EXPOSURE[identity_key(self.identity)], visible_only=False)
        return query.where(self.eligible(kind, events, None if dated else query.selected_columns.exposure.is_not(None)))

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
            if kind is not None:
                self.facts = self.history(kind, targets)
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

    def history(self, kind: str | None, targets: Select[Any], *, linked: bool = True) -> Select[Any]:
        if linked and isinstance(self.identity, Officials) and kind in (None, "affair"):
            rows = targets.with_only_columns(E.id, E.kind).order_by(None).cte("history_targets").prefix_with("MATERIALIZED").c
            return self.facts.where(or_(
                F.entity_id.in_(select(rows.id)),
                PERSONAL & F.affair_id.in_(select(rows.id).where(rows.kind == "affair")),
            ))
        return self.facts.where(F.entity_id.in_(targets.with_only_columns(E.id).order_by(None)))

    def lookup(self, kind: str | None, keys: list[str], date: Item | None, cursor: RecordCursor) -> tuple[Select[Any] | None, set[str]]:
        names = exact_names(self.targets.with_only_columns(E.id, E.key), keys)
        matches = None
        self.direct_names = kind == "person" or (isinstance(self.identity, Officials) and kind in ("account", "faction"))
        if self.direct_names:
            found = self.ledger.read(select(resolved_keys(names)))
            if len(found) != len(keys) or any(row["key"] is None for row in found):
                return None, set()
            if date:
                self.facts = self.facts.where(facts_in_month(date))
                date = None
        else:
            # Keep the exact name relation: visibility can remove an alias owner,
            # and a resolved key may select additional entities of other kinds.
            found = self.ledger.read(names)
            if len({row["requested"] for row in found}) != len(keys):
                return None, set()
            matches = values(column("id", E.id.type), column("requested")).data([
                (row["id"], row["requested"]) for row in found
            ]).cte("matches").c
        checked = {row["key"] for row in found}
        selection = self.targets.where(E.key.in_(checked))
        # A witness's linked experience is not a decree reference of the affair.
        self.parameters = view_parameters(
            self.ledger, self.identity, kind, targets=selection, history=self.history(kind, selection, linked=False),
        )
        self.parameters["read_kind"] = kind or "office"
        events = visible_facts(self.identity, self.history(kind, selection), indexed=True).add_columns(
            (facts_in_month(date) if date else true()).label("in_month"),
        ).cte("events").prefix_with("MATERIALIZED")
        query = self.visible(kind, events, targets=selection)
        visible = query.with_only_columns(
            E.id, E.kind, E.key, ENTITY_ORDER.label("position"), query.selected_columns.exposure,
        ).order_by(None).cte("visible").prefix_with("MATERIALIZED").c
        targets = select(visible.id, visible.kind, visible.exposure, visible.position)
        if matches is not None:
            resolved = resolved_keys(select(visible.key, matches.requested).where(visible.id == matches.id))
            targets = targets.where(
                select(func.count(resolved.c.key)).scalar_subquery() == len(keys),
                visible.key.in_(select(resolved.c.key)),
            )
        selected_rows = targets.cte("targets").prefix_with("MATERIALIZED")
        positions = self.positions(events, selected_rows).offset(max(0, cursor.row - 1))
        if matches is None:
            return positions, checked
        # Distinguish a miss from an empty month, retaining visibility for suggestions.
        miss = select(literal("miss"), visible.id, literal(None), literal(None), literal(None), literal(None)).select_from(
            select(literal(1)).subquery().outerjoin(visible.id.table, true()),
        ).where(~select(selected_rows).exists())
        return select(union_all(select(positions.subquery()), miss).subquery()), checked

    def visible_names(self, kind: str | None, targets: Select[Any], known: set[UUID]) -> Select[Any]:
        """Only names not already visible need evidence from their own or linked events."""
        grants: dict[str, set[UUID]] = {}
        if kind is None and self.parameters["identity"] in ("public", "official"):
            grants["incumbency"] = set()
        if kind in (None, "decree") and isinstance(self.identity, Officials):
            grants["decree"] = set()
        if grants:
            # Only these matches cross statement boundaries. Keep every other
            # candidate in the final visibility query, including long hidden tails.
            matches = targets.where(E.kind.in_(grants)).with_only_columns(E.kind, E.id).order_by(None)
            for row in self.ledger.scan(matches):
                grants[row["kind"]].add(row["id"])
            self.parameters["read_kind"] = kind
            seats = grants.get("incumbency", set()) - known
            decrees = grants.get("decree", set()) - known
            unchecked = seats - self.parameters["checked_seats"]
            appointment_access(
                self.ledger, self.parameters, [E.id.in_(unchecked)] if unchecked else [],
                self.targets.where(E.id.in_(decrees)) if decrees else None,
            )
            if isinstance(self.identity, Officials) and (hidden := seats & self.parameters["hidden_seats"]):
                decree_access(self.ledger, self.parameters, (), history=self.facts.where(F.entity_id.in_(hidden)))
            targets = self.targets.where(case(
                (E.kind.in_(grants), E.id.in_(chain.from_iterable(grants.values()))), else_=targets.whereclause,
            ))
        self.parameters["read_kind"] = kind or "office"
        exposed = ENTITY_EXPOSURE[identity_key(self.identity)].is_not(None)
        if known:
            exposed = case((E.id.in_(known), True), else_=exposed)
        names = targets.with_only_columns(E.id, exposed.label("visible")).order_by(None).cte("names").prefix_with("MATERIALIZED").c
        hidden = self.targets.where(E.id.in_(select(names.id).where(~names.visible)))
        events = visible_facts(self.identity, self.history(kind, hidden), indexed=True).cte()
        return self.targets.join(names.id.table, E.id == names.id).where(self.eligible(kind, events, names.visible))

    def suggestions(self, kind: str | None, keys: list[str], checked: set[str], known: set[UUID]) -> Select[Any]:
        names = self.targets.with_only_columns(E.kind, E.key, ALIASES)
        if self.direct_names:
            return matching_names(names, keys)
        # Apply the suggestion cap to visible names, never to the unfiltered SQL subquery.
        matches = matching_names(names.where(or_(E.key.not_in(checked), E.id.in_(known))), keys)
        visible = self.visible_names(kind, matches.limit(None), known)
        return visible.with_only_columns(E.kind, E.key, ALIASES).limit(CANDIDATE_LIMIT)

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
        events = visible_facts(self.identity, facts, indexed=True).cte("events").prefix_with("MATERIALIZED")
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
        query, checked = self.lookup(kind, keys, date, cursor)
        with ExitStack() as stack:
            if query is None:
                self.parameters = view_parameters(self.ledger, self.identity, kind)
                rows = iter(())
            else:
                rows = stack.enter_context(closing(self.ledger.scan(query, self.parameters)))
            first = next(rows, None)
            if query is None or first and first["type"] == "miss":
                known = {row["id"] for row in chain([first] if first else [], rows) if row["id"]}
                near = self.suggestions(kind, keys, checked, known)
                candidates = catalogue(self.ledger.read(page.clip(near), self.parameters))
                if not candidates:
                    return {"status": "not_found"}
                result: Item = {"status": "not_found", "names_and_aliases": self.candidate_fields(page, candidates)}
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
            self.targets = self.targets.where(E.kind == target)
        source: Callable[[RecordCursor], Generator[PageRow]]
        if key and cursor.text is not None and cursor.text.entity is not None:
            entity = cursor.text.entity
            page = TextPage(self.ledger, cursor, numeric=self.numeric)
            selection = (E.kind == entity[0], E.key == entity[1])
            self.parameters = view_parameters(self.ledger, self.identity, target)
            if cursor.text.column == "aliases":
                if kind in {"office", "incumbency"}:
                    visible = CATALOGUE_ROWS.where(*selection)
                else:
                    visible = self.visible_names(kind, self.targets.where(*selection), set())
                aliases = self.ledger.read(page.clip(visible.with_only_columns(ALIASES)), self.parameters)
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
