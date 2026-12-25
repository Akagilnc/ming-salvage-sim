"""The ledger's door: identity reads, event recording, translation and landing."""

import json
import logging
from collections.abc import Sequence
from pathlib import Path
from shutil import copyfileobj
from uuid import UUID, uuid4

from pydantic_ai import Agent
from pydantic_ai.models import Model

from ming.ledger import (
    ENTITY_COLUMNS as E,
    ENTITY_ROWS,
    Entity, Item, Ledger,
)
from ming.middle import queries
from ming.middle.dispatch import Translation, find_entity, prepare
from ming.middle.fiscal import Accounts
from ming.middle.calendar import CAPITAL, journeys_due
from ming.middle.declaration import Declaration, Unhandled
from ming.middle.records import TranslationMaterials
from ming.middle.outcome import outcome
from ming.middle.reading import Records
from ming.middle.opening import opening_template
from ming.middle.night import INITIAL_HALL, NightHeader, NightView, change_hall, read_nights
from ming.middle.scene import HallResult
from ming.middle.travel import CLEARED_JOURNEY
from ming.middle.translate import check, translate
from ming.middle.view import EntityView, FactView, character_input

class Court:
    def __init__(self, db_path: Path, *, log: logging.Logger | None = None) -> None:
        if not db_path.is_file():
            raise FileNotFoundError(db_path)
        self.db_path = db_path
        self.error_path = db_path.with_suffix(".errors.log")
        self.log = log or logging.getLogger(f"ming.{db_path.stem}")
        # A side copy writes to its own game's log.
        self._log_handler = None if log else logging.FileHandler(self.error_path, encoding="utf-8")
        if self._log_handler:
            self.log.addHandler(self._log_handler)
            self.log.setLevel(logging.INFO)
            self.log.propagate = False
        self._ledger = Ledger(db_path)
        self.read = Records(self._ledger)

    @classmethod
    def new_game(
        cls, directory: Path, template: Path | None = None
    ) -> "Court":
        template = template if template is not None else opening_template()
        try:
            source = template.open("rb")
        except FileNotFoundError as exc:
            raise FileNotFoundError(
                f"{template}: run `python -m ming build-opening` first"
            ) from exc
        with source:
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / f"{uuid4()}.sqlite"
            with path.open("xb") as destination:
                copyfileobj(source, destination)
        return cls(path)

    def create_night(self, date: Item) -> NightView:
        night = Entity(
            "night", str(uuid4()), "", {"closed": False, "hall": list(INITIAL_HALL), "setting": None,
                                      "date": {k: date[k] for k in ("year", "month")}}
        )
        self._ledger.commit([night])
        return NightView(id=night.id, **night.data)

    def set_hall(self, night_id: UUID, add: list[str], remove: list[str]) -> tuple[HallResult, bool]:
        """Apply a hall change and report whether the list actually differs."""
        night = self._ledger.get(night_id)
        people = {
            e["key"]: e
            for e in self._ledger.entities(kind="person", query=ENTITY_ROWS.with_only_columns(
                E.id, E.key, E.data["location"].as_string().label("location"),
                E.data["transit_to"].as_string().label("transit_to"),
                E.data["waiting_audience"].as_boolean().label("waiting_audience"),
            ).where(E.key.in_(add)))
        } if add else {}
        failures: list[Item] = []
        for name in add:
            person = people.get(name)
            if (
                person is None
                # ADR 0096: an empty location counts as in the capital (fail-open).
                or (person["location"] or CAPITAL) != CAPITAL
                or person["transit_to"]
            ):
                failures.append({
                    "name": name,
                    "found": person is not None,
                    "location": person["location"] if person else None,
                    "required_location": CAPITAL,
                })
        if failures or night.data["closed"]:
            return HallResult(ok=False, hall=night.data["hall"], failures=failures), False
        hall = change_hall(night.data["hall"], add, remove)
        changed = hall != night.data["hall"]
        night.record("hall", "", {"add": add, "remove": remove}, {"hall": hall})
        admitted = [
            self._ledger.get(people[name]["id"])
            for name in dict.fromkeys(add)
            if name in hall and people[name]["waiting_audience"]
        ]
        for person in admitted:
            person.record("audience_admitted", "", {"night_id": str(night_id)}, {"waiting_audience": False})
        self._ledger.commit([night, *admitted])
        return HallResult(ok=True, hall=hall), changed

    def settle_journeys(self, date: Item) -> None:
        changed: list[Entity] = []
        for row in self._ledger.read(journeys_due(date).with_only_columns(E.id)):
            person = self._ledger.get(row["id"])
            destination = person.data["transit_to"]
            changes: Item = {
                **CLEARED_JOURNEY,
                "location": destination,
                "waiting_audience": destination == CAPITAL,
            }
            person.record("arrived", "", {"date": person.data["arrival_date"], **changes}, changes)
            changed.append(person)
        self._ledger.commit(changed)

    def night(self, night: UUID | NightHeader, *, complete: bool = True) -> NightView:
        rows = (self._ledger.entities(entity_id=night) if isinstance(night, UUID) else
                ({"id": night.id, "data": night.model_dump(exclude={"id"})},))
        return read_nights(self._ledger, rows, complete=complete)[0]

    def latest_night(self) -> NightHeader | None:
        return next((NightHeader(id=row["id"], **row["data"]) for row in self._ledger.read(queries.LATEST_NIGHT)), None)

    def nights(self) -> tuple[NightView, ...]:
        return read_nights(self._ledger, self._ledger.read(queries.LATEST_NIGHT))

    def pending_nights(self) -> tuple[UUID, ...]:
        return tuple(
            e["id"]
            for e in self._ledger.read(
                queries.NIGHT_ROWS.with_only_columns(E.id).where(
                    E.data["closed"].as_boolean().is_(True),
                    queries.NIGHT_RESULT.is_(None),
                )
            )
        )

    def scene_material(self, calendar: EntityView | None = None) -> dict[str, object]:
        """What everyone in the hall may already know: the public lines last told, or the opening's."""
        calendar = self.read.calendar() if calendar is None else calendar
        told = self.read.facts("public", kind="desk", date=calendar.data)
        return {
            "date": calendar.data,
            "imperial_prestige": character_input(
                self.read.entities("audit", kind="world")[0].data
            )["imperial_prestige"],
            "news": [fact.detail["text"] for fact in told],
        }

    def settle(self, calendar: EntityView, following: Item) -> None:
        """Close a month in code: decrees in force, accounts, arrivals, then the next month's date."""
        self.enforce(calendar.data, self.read.month_decrees(calendar.data))
        self.settle_accounts(calendar)
        self.settle_journeys(calendar.data)
        self.record(calendar.id, [("advanced", {"date": calendar.data})], following)

    def enforce(self, date: Item, decrees: Sequence[EntityView]) -> None:
        """Mark which of the month's decrees its reviews and rulings put in force."""
        marked: list[Entity] = []
        for row, mode, attempt in self.read.in_force(date, decrees):
            decree = self._ledger.get(row.id)
            if attempt:
                decree.record("interim", "", {"text": decree.data["text"], "date": date})
            decree.record(mode, "", {"date": date})
            marked.append(decree)
        self._ledger.commit(marked)

    def settle_accounts(self, calendar: EntityView) -> None:
        if self.read.has_facts(calendar.id, "month_accounts", date=calendar.data):
            return
        accounts = Accounts(self._ledger)
        accounts.taxes()
        accounts.revenues()
        accounts.production()
        accounts.expenses()
        accounts.record(accounts.calendar, "month_accounts", {"date": accounts.date})
        self._ledger.commit(list(accounts.changed.values()))

    def record(
        self,
        entity: UUID | tuple[str, str] | Entity,
        events: list[tuple[str, Item]],
        changes: Item | None = None,
        *,
        words: str = "",
        related: Sequence[tuple[FactView, Item | None]] = (),
    ) -> Entity:
        """Commit all supplied events together, including related entities."""
        if isinstance(entity, Entity):
            target = entity
        elif isinstance(entity, UUID):
            target = self._ledger.get(entity)
        else:
            target = find_entity(self._ledger, *entity) or Entity(*entity, "", {})
        targets = {target.id: target}
        for fact, update in related:
            if fact.entity_id not in targets:
                targets[fact.entity_id] = self._ledger.get(fact.entity_id)
            targets[fact.entity_id].record(fact.kind, fact.emperor_words, fact.detail, update)
        for kind, detail in events:
            target.record(kind, words, detail, changes)
        self._ledger.commit(list(targets.values()))
        return target

    async def translate(
        self, agent: Agent[TranslationMaterials, Translation], prompt: str, night: NightView, *, model: Model,
    ) -> Translation:
        result = await translate(agent, prompt, TranslationMaterials(self, "world", night, self._ledger), model)
        if isinstance(result, Unhandled):
            result = prepare(self._ledger, result, night)
        self.log.info("translation output: %s", json.dumps(result.snapshot, ensure_ascii=False, separators=(",", ":")))
        return result

    def land(self, result: Translation) -> None:
        result.owner.record(
            "unhandled" if result.unhandled else "translated", result.words,
            {"origin_ref": str(result.owner.id), "date": result.date, "result": result.snapshot},
        )
        self._commit(result)

    def _commit(self, result: Translation) -> None:
        for kind, detail, changes in result.owner_events:
            result.owner.record(kind, result.words, detail, changes)
        self._ledger.commit(list(result.targets.values()))

    def propose(
        self, declaration: Declaration, decrees: Sequence[UUID], calendar: UUID,
    ) -> tuple[Declaration, Translation, list[Item]]:
        """Check one item's declaration on the ledger as it stands and work out its result; nothing lands."""
        declaration = declaration.model_copy(deep=True)
        rows = {row["id"]: row for row in self._ledger.entities(entity_id=list(decrees))} if decrees else {}
        numbered = [rows[decree] for decree in decrees]
        check(self._ledger, declaration, numbered)
        work = prepare(self._ledger, declaration, calendar, numbered)
        return declaration, work, outcome(self._ledger, work)

    def land_item(self, work: Translation, notes: Sequence[tuple[UUID | tuple[str, str], str, Item]]) -> None:
        """Land a proposal together with the words told of it, as one commit."""
        targets = {entity.id: entity for entity in work.targets.values()}
        for target, kind, detail in notes:
            entity = targets.get(target) or self._ledger.get(target) if isinstance(target, UUID) else (
                work.targets.get(target) or find_entity(self._ledger, *target))
            assert entity is not None
            targets[entity.id] = work.targets[entity.kind, entity.key] = entity
            if entity is work.owner:
                work.owner_events.append((kind, {**detail, "date": work.date}, None))
            else:
                entity.record(kind, "", {**detail, "date": work.date})
        self._commit(work)

    def side(self, directory: Path) -> "Court":
        """Another ledger file with everything recorded so far, for work not yet shown (ADR 0167)."""
        path = directory / f"{uuid4()}.sqlite"
        self._ledger.backup(path)
        return Court(path, log=self.log)

    def returned_petitions(self) -> tuple[FactView, ...]:
        return tuple(FactView(**f) for f in self._ledger.read(queries.returned_petitions()))

    def interactions(self, date: Item) -> dict[str, Item]:
        return {
            f["detail"]["key"]: f["detail"]
            for f in self._ledger.read(queries.interactions(date))
        }

    def close(self) -> None:
        self._ledger.close()
        if self._log_handler:
            self.log.removeHandler(self._log_handler)
            self._log_handler.close()
