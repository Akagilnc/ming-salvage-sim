"""The ledger's door: identity reads, event recording, translation and landing."""

import logging
from collections.abc import Callable, Sequence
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
from ming.middle.calendar import CAPITAL, DESK_DAY, journeys_due
from ming.middle.declaration import Declaration, Unhandled
from ming.middle.events import onset
from ming.middle.records import TranslationMaterials
from ming.middle.watch import Watch
from ming.middle.money import arrived, hand_over, transfer_credit
from ming.middle.outcome import outcome
from ming.middle.reading import Records
from ming.middle.opening import opening_template
from ming.middle.night import INITIAL_HALL, NightHeader, NightView, change_hall, read_nights
from ming.middle.scene import HallResult
from ming.middle.travel import CLEARED_JOURNEY
from ming.middle.translate import check, translate
from ming.middle.view import EntityView, FactView, character_input

class Court:
    def __init__(self, db_path: Path, *, retain_opening: Callable[[Records], bool] | None = None) -> None:
        if not db_path.is_file():
            raise FileNotFoundError(db_path)
        self.db_path = db_path
        self.error_path = db_path.with_suffix(".errors.log")
        self.log = logging.getLogger(f"ming.{db_path.stem}")
        self._log_handler = logging.FileHandler(self.error_path, encoding="utf-8")
        self.log.addHandler(self._log_handler)
        self.log.setLevel(logging.WARNING)
        self.log.propagate = False
        self._ledger = Ledger(db_path)
        self.read = Records(self._ledger, retain_opening)

    @classmethod
    def new_game(
        cls, directory: Path, template: Path | None = None, *, retain_opening: Callable[[Records], bool] | None = None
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
        return cls(path, retain_opening=retain_opening)

    def create_night(self, date: Item) -> NightView:
        night = Entity(
            "night", str(uuid4()), "", {"closed": False, "hall": list(INITIAL_HALL), "setting": {"location": "乾清宫西暖阁", "time_of_day": "戌时"},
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
        admitted = [
            self._ledger.get(people[name]["id"])
            for name in dict.fromkeys(add)
            if name in hall and name not in night.data["hall"]
        ]
        night.record("hall", "", {"add": add, "remove": remove}, {"hall": hall})
        for person in admitted:
            person.record("audience_admitted", "", {"night_id": str(night_id)}, {"waiting_audience": False})
        self._ledger.commit([night, *admitted])
        return HallResult(ok=True, hall=hall), changed

    def settle_journeys(self, date: Item) -> None:
        changed: list[Entity] = []
        recipients: dict[UUID, Entity] = {}
        region = E.id.table.alias()
        due = journeys_due(date).outerjoin(
            region, (region.c.kind == "region") & (region.c.key == E.data["transit_to"].as_string()),
        ).with_only_columns(E.id, region.c.data["controlled_by"].as_string().label("controller"))
        for row in self._ledger.read(due):
            traveller = self._ledger.get(row["id"])
            if traveller.kind == "transfer":
                cargo = traveller.data
                target = UUID(cargo["target_id"])
                if target not in recipients:
                    recipients[target] = self._ledger.get(target)
                recipient = recipients[target]
                arrival = {"date": cargo["arrival_date"], "transfer_id": str(traveller.id)}
                credit = transfer_credit(recipient, cargo["taels"])
                recipient.record("received", "", {**cargo["receipt"], **arrival}, credit)
                traveller.record("arrived", "", arrival, arrived(recipient, cargo["transit_to"]))
                hand_over(traveller, row["controller"], lambda cargo, kind, detail, changes: cargo.record(
                    kind, "", {**detail, "date": arrival["date"]}, changes))
                changed.append(traveller)
                continue
            destination = traveller.data["transit_to"]
            changes: Item = {
                **CLEARED_JOURNEY,
                "location": destination,
                "waiting_audience": destination == CAPITAL,
            }
            traveller.record("arrived", "", {"date": traveller.data["arrival_date"], **changes}, changes)
            changed.append(traveller)
        self._ledger.commit([*changed, *recipients.values()])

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
        """What everyone in the hall may already know: public news and decrees this month."""
        calendar = self.read.calendar() if calendar is None else calendar
        told = self.read.facts("public", kind="desk", date=calendar.data)
        issued = self.read.facts("public", kind="decreed", date=calendar.data)
        decrees = [fact.detail["text"] for fact in issued if fact.detail["text"]]
        material: dict[str, object] = {
            "date": calendar.data,
            "today": f"{calendar.data['year']}年{calendar.data['month']}月{DESK_DAY}日",
            "era": self.read.era(),
            "imperial_prestige": character_input(
                self.read.entities("audit", kind="world")[0].data
            )["imperial_prestige"],
            "news": [fact.detail["text"] for fact in told],
        }
        if decrees:
            material["decrees"] = decrees
        return material

    def settle(self, calendar: EntityView, following: Item, *, accounts: bool = True) -> None:
        """Rulings already stand. Night secrets take effect with the advance, without review."""
        if accounts:
            self.settle_accounts(calendar)
        orders = self.read.facts("audit", kind="decreed", date=calendar.data, detail={"secret": True})
        waiting = ENTITY_ROWS.with_only_columns(E.id).where(
            E.kind == "person", E.data["waiting_audience"].as_boolean().is_(True),
        )
        expired = [
            (FactView(entity_id=row["id"], kind="audience_expired", emperor_words="", detail={"date": calendar.data}),
             {"waiting_audience": False})
            for row in self._ledger.read(waiting)
        ]
        self.record(calendar.id, [("advanced", {"date": calendar.data})], following, related=expired + [
            (FactView(entity_id=f.entity_id, kind="landed", emperor_words="", detail={"date": calendar.data}), None)
            for f in orders if f.detail["night_id"]
        ])

    def settle_accounts(self, calendar: EntityView, date: Item | None = None) -> None:
        if date is None:
            date = calendar.data
        if self.read.has_facts(calendar.id, "month_accounts", date=date):
            return
        accounts = Accounts(self._ledger, date)
        accounts.taxes()
        accounts.revenues()
        accounts.production()
        accounts.expenses()
        accounts.record(accounts.calendar, "month_accounts", {"date": accounts.date})
        self._ledger.commit(list(accounts.changed.values()))

    def strike(self, calendar: EntityView) -> None:
        """Land each event the engine decides, with all it does, in one commit (ADR 0014)."""
        for event in self.read.events_due(calendar.data, engine=True)[0]:
            self._commit(self.propose(onset(self._ledger, event), calendar, calendar.id)[0])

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
        self, agent: Agent[TranslationMaterials, Translation], night: NightView, *, model: Model, watch: Watch,
    ) -> Translation:
        result = await translate(agent, night.model_dump_json(), TranslationMaterials(self, "world", night, self._ledger, watch=watch), model)
        if isinstance(result, Unhandled):
            result = prepare(self._ledger, result, night)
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
        self, declaration: Declaration, item: EntityView, calendar: UUID, origin: EntityView | None = None,
    ) -> tuple[Translation, list[Item]]:
        """Check one item's declaration on the ledger as it stands and work out its result; nothing lands."""
        decree = origin or (item if item.kind == "decree" else None)
        check(self._ledger, declaration, decree is not None)
        work = prepare(self._ledger, declaration, calendar, decree, item.id)
        return work, outcome(work)

    def land_item(self, work: Translation, item: EntityView, kind: str, detail: Item) -> None:
        """Land one checked item and its business result in the same commit."""
        pair = item.kind, item.key
        entity = work.targets.get(pair) or self._ledger.get(item.id)
        work.targets[pair] = entity
        entity.record(kind, "", {**detail, "date": work.date})
        self._commit(work)

    def returned_petitions(self) -> tuple[FactView, ...]:
        return tuple(FactView.model_validate(f | {"detail": f["detail"] | {"note": f["note"]}})
                     for f in self._ledger.read(queries.returned_petitions()))

    def interactions(self, date: Item) -> dict[str, Item]:
        return {
            f["detail"]["key"]: f["detail"]
            for f in self._ledger.read(queries.interactions(date))
        }

    def close(self) -> None:
        self._ledger.close()
        self.log.removeHandler(self._log_handler)
        self._log_handler.close()
