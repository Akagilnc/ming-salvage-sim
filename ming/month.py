"""Month user: prepare in the background, close the month in code, then fill the next desk (ADR 0167)."""

import asyncio
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import UUID

from pydantic_ai.models import Model

from ming.middle.calendar import next_month, previous_month
from ming.middle.court import Court
from ming.middle.invoke import gather_or_raise
from ming.middle.outcome import MOVES, touched
from ming.middle.rules import CAPITAL_REGION
from ming.middle.view import EntityView, FactView
from ming.middle.watch import Watch
from ming.month_steps.agenda import Agenda, Task, agenda
from ming.month_steps.bench import Entry, enter
from ming.month_steps.deliberation import Deliberations
from ming.month_steps.desk import Desk
from ming.month_steps.echoes import Echoes, echo, materials
from ming.month_steps.materials import DESK_DAY, desk_day, linked_state
from ming.month_steps.matters import Matters
from ming.month_steps.petitions import answer
from ming.month_steps.rumour import Rumour
from ming.month_steps.secrets import Secrets
from ming.month_steps.voices import Voices
from ming.month_steps.work import Works
from ming.month_steps.world import World


# The people, armies, affairs and offices something changes, and when. Only a change already in the real ledger has a position.
type Reach = tuple[set[tuple[str, str]], int | None]


def overturned(entry: Entry, reach: Reach) -> bool:
    """Its words no longer stand; what was done does."""
    pairs, position = reach
    return bool(entry.touched & pairs) and (position is None or entry.basis < position)


@dataclass
class Side:
    """The month as it would stand after a press, and how much of the real ledger it holds."""
    court: Court
    position: int
    directory: TemporaryDirectory[str]


class Month:
    def __init__(self, court: Court, shown: Callable[..., None]) -> None:
        self.court, self.shown = court, shown
        self.model: Model
        model = lambda: self.model
        self.deliberations, self.secrets = Deliberations(court, model), Secrets(court, model)
        self.matters, self.voices = Matters(court, model), Voices(court, model)
        self.world, self.rumour, self.echoes = World(court, model), Rumour(court, model), Echoes(court, model)
        # Prepared items, in the order they were worked; the ledger holds none of them yet.
        # A rejected item goes back to being a task in the same place, ahead of everything it preceded.
        self.entries: dict[UUID, Entry | Task] = {}
        self.reviews: dict[UUID, asyncio.Task[None]] = {}
        # Answers being written, each by its own call.
        self.writing: dict[UUID, asyncio.Task[None]] = {}
        self.side: Side | None = None
        self.talk: asyncio.Task[str] | None = None
        self.working = asyncio.Lock()
        # Calls being started again, each by its own name; two at work in one section never clear each other.
        self.delayed: set[str] = set()

    def close(self) -> None:
        self.leave_side()

    # What the emperor sees and answers.

    def presentation(self, desk: Desk, *, pressed: bool) -> dict[str, Any]:
        if pressed and desk.filled:
            desk = Desk(self.court, next_month(desk.date))
        told = {f.entity_id for f in desk.facts["secret_report"]}
        handlers = {e.id: e.data["handler"] for e in self.court.read.entities("audit", ids=list(told))} if told else {}
        return {
            "date": desk.date,
            "rumour": desk.rumour.detail["text"] if desk.rumour else None,
            "echoes": [{"decree_id": str(f.entity_id), **{k: f.detail[k] for k in ("title", "line", "detail")}}
                       for f in desk.section("echo")],
            "reports": [{"decree_id": str(f.entity_id), "handler": handlers[f.entity_id], "text": f.detail["text"]}
                        for f in desk.facts["secret_report"]],
            "matters": [m.presentation() for m in desk.matters.values()],
            **{name: [{"line": f.detail["line"]} for f in desk.section(name)] for name in ("world", "waiting")},
            "delayed": sorted(self.delayed) if pressed else [],
            "filled": desk.filled and not pressed, "closed": desk.closed and not pressed,
        }

    def choose(self, desk: Desk, petition_id: str, option: int) -> bool:
        """Rule on one petition; an answer once given stands, and no other is taken."""
        found = desk.find(petition_id)
        if found is None or not 0 <= option < len(found[1].detail["options"]):
            raise ValueError("not a petition option")
        matter, petition = found
        if petition_id in matter.answers:
            return False
        answer(self.court, matter, petition, option)
        return True

    # Before the press.

    async def prepare(self, calendar: EntityView, desk: Desk | None) -> None:
        """Everything the next month can have ready; the ledger the emperor sees does not move for it."""
        desk = desk or Desk(self.court, calendar.data)
        if not desk.filled:
            return
        talk = self.talk
        if desk.closed and talk is None:
            talk = self.talk = asyncio.create_task(self.gossip(desk.date))
        waited = self.working.locked()
        if waited:
            # Work in hand goes on with its call; new decrees do not wait for it to reach the outer court.
            self.review_decrees(desk)
        async with self.working:
            if waited:
                calendar = self.court.read.calendar()
            if calendar.data == desk.date:
                await self.work(Desk(self.court, desk.date) if waited else desk, calendar)
        if talk is not None:
            await asyncio.wait({talk})

    async def gossip(self, closing: dict[str, Any]) -> str:
        return await self.rumour.write(next_month(closing), self.watch("rumour"))

    # From the press on.

    async def advance(self, translated: Callable[..., Awaitable[EntityView | None]]) -> bool:
        """Close the month on the desk, or go on filling the one already opened."""
        calendar = self.court.read.calendar()
        desk = Desk(self.court, calendar.data)
        if desk.filled:
            self.open(calendar)
        closing = desk.date if desk.filled else previous_month(desk.date)
        talk = asyncio.create_task(self.tell(closing))
        try:
            calendar = await translated(calendar=calendar)
            if calendar is None:
                return False
            if desk.filled:
                self.court.settle(calendar, next_month(closing))
                calendar = self.court.read.calendar()
                self.shown(date=calendar.data)
            await self.fill(closing, calendar)
        finally:
            await asyncio.wait({talk})
        talk.result()
        return True

    def open(self, calendar: EntityView) -> None:
        """Freeze what the emperor sees of the closing month while it is being closed (ADR 0148)."""
        if (snapshot := self.court.read.opening_snapshot()) is not None:
            self.court.record(calendar.id, [("month_open", {
                "date": calendar.data, "entities": [e.model_dump(mode="json") for e in snapshot],
            })])

    async def tell(self, closing: dict[str, Any]) -> None:
        date = next_month(closing)
        if Desk(self.court, date).rumour:
            return
        prepared, self.talk = self.talk, None
        try:
            text = await prepared if prepared else None
        except Exception:
            self.court.log.exception("rumour was not ready at the press")
            text = None
        text = text or await self.gossip(closing)
        capital = next(iter(self.court.read.named_entities([("region", CAPITAL_REGION)])))
        self.court.record(capital, [("reported", {"section": "rumour", "text": text, "audience": "public", "date": date})])
        self.shown()

    async def fill(self, closing: dict[str, Any], calendar: EntityView) -> None:
        if self.working.locked():
            # A preparation still in flight goes on with its call; what it has ready lands now.
            due = self.review_decrees(Desk(self.court, closing))
            self.court.enforce(closing, due.decrees)
            self.land(self.court, calendar, show=self.reach(due))
        async with self.working:
            decrees = await self.work(Desk(self.court, closing), calendar)
            self.leave_side()
        self.review(decrees, calendar)
        # Whoever set out this month and was due before the emperor sat down is there.
        arrivals = {**calendar.data, "day": DESK_DAY}
        self.court.settle_journeys(arrivals)
        desk = Desk(self.court, calendar.data)
        await gather_or_raise(self.secrets.run(desk, partial(self.shown, date=desk.date), self.watch), self.bring(desk))
        self.court.settle_journeys(arrivals)

    async def bring(self, desk: Desk) -> None:
        """Titles, news and those waiting all start from the same month's work and what it touched."""
        worked = self.court.read.entities("audit", ids=[f.entity_id for f in desk.facts["worked"]]) if desk.facts["worked"] else ()
        links = self.court.read.links(worked)
        if not desk.facts["matters_set"]:
            await self.matters.run(desk, [(decree, links[decree.id]) for decree in worked], told(desk), self.watch("matters"))
            desk = Desk(self.court, desk.date)
            if desk.matters:
                self.shown(desk)
        shown = partial(self.shown, date=desk.date)
        linked = [entity for found in links.values() for entity in found]
        inputs = {**told(desk), "linked": linked_state(self.court, linked, desk.date)}
        await gather_or_raise(
            self.voices.run(desk, shown, self.watch),
            self.world.run(inputs, shown, self.watch("world")),
        )

    def review(self, decrees: list[EntityView], calendar: EntityView) -> None:
        """Every order in force is gone over; those nothing ever came of are recorded as not taken up."""
        if self.court.read.has_facts(calendar.id, "decrees_reviewed", date=calendar.data):
            return
        ids = [decree.id for decree in decrees]
        events = self.court.read.decree_events(ids, ("landed", "handled", "completed", "unhandled"))
        followed = self.court.read.referenced(ids)
        self.court.record(calendar.id, [("decrees_reviewed", {"date": calendar.data})], related=[
            (FactView(entity_id=decree.id, kind="unhandled", emperor_words="", detail={"date": calendar.data}), None)
            for decree in decrees if decree.id not in followed
            and (decree.data["secret"] or events.get(decree.id)) and all(e["kind"] == "landed" for e in events.get(decree.id, ()))
        ])

    # The items, one after another, on whichever ledger they are being worked.

    async def work(self, desk: Desk, calendar: EntityView) -> list[EntityView]:
        """Work what the month owes on the side copy and have its answers written; from the press on, land what is ready."""
        closing = desk.date
        try:
            while True:
                due = self.review_decrees(desk)
                nights, unsettled = reach = self.reach(due)
                self.withdraw(nights)
                worked = set(self.entries)
                if calendar.data != closing:
                    self.court.enforce(closing, due.decrees)
                    self.land(self.court, calendar, show=reach)
                tasks = due.ready(worked)
                if tasks and (first := unsettled.get(tasks[0].decree.id)):
                    self.withdraw([first])
                wanted = []
                if desk.ruled and due.worked(worked):
                    wanted = [e for key, e in self.entries.items() if isinstance(e, Entry) and e.waits and key not in self.writing
                              and not any(overturned(e, pending) for pending in unsettled.values())]
                if not await self.do(tasks, due, calendar, wanted):
                    waited = [*(self.reviews[decree.id] for decree, _ in due.unreviewed), *self.writing.values()]
                    if not waited:
                        return due.decrees
                    done, _ = await asyncio.wait(waited, return_when=asyncio.FIRST_COMPLETED)
                    for call in done:
                        call.result()
                desk, calendar = Desk(self.court, closing), self.court.read.calendar()
        finally:
            started = [(calls, dict(calls)) for calls in (self.reviews, self.writing)]
            await asyncio.gather(*(call for _, mine in started for call in mine.values()), return_exceptions=True)
            for calls, mine in started:
                for decree in mine:
                    calls.pop(decree, None)

    def review_decrees(self, desk: Desk) -> Agenda:
        """What the month owes; every decree the court has yet to see goes to it at once, whatever else is being worked."""
        due = agenda(self.court, desk)
        for decree, decision in due.unreviewed:
            if decree.id not in self.reviews:
                self.reviews[decree.id] = asyncio.create_task(
                    self.deliberations.review(decree, decision, desk.date, self.watch(f"echo:{decree.id}")))
        return due

    async def do(self, tasks: list[Task], due: Agenda, calendar: EntityView, wanted: list[Entry]) -> bool:
        """Start the writers and work the next call, unless an earlier item must be redone first."""
        if not tasks and not wanted and not any(isinstance(e, Task) for e in self.entries.values()):
            return False
        side = self.side_court(calendar, due.closing)
        # Either ledger can have turned an entry back into a task, including while rebuilding this copy.
        if retry := next((e for e in self.entries.values() if isinstance(e, Task)), None):
            tasks = [retry]
        elif wanted:
            self.write(wanted, side, due.closing)
        if not tasks:
            return False
        date = next_month(due.closing)

        def deliver(entries: list[Entry]) -> None:
            for entry in entries:
                assert entry.task is not None
                if entry.task.kind == "night":
                    self.withdraw([(entry.touched, None)])
                key = entry.task.decree.id
                self.entries[key] = entry
                if retry:
                    self.land(side.court, calendar, after=key)
            self.land_ready(due.closing)

        await Works(side.court, calendar.id, date, lambda: self.model).run(tasks, {
            "since": desk_day(due.closing),
            "tonight": [{"text": t.decree.data["text"], "secret": t.secret} for t in due.tasks
                        if t.kind == "night" and not t.refused and t not in tasks],
        }, deliver, self.watch(f"echo:{tasks[0].decree.id}"))
        return True

    def write(self, wanted: list[Entry], side: Side, closing: dict[str, Any]) -> None:
        """Write all eligible answers from the same ledger, in parallel."""
        given = materials(side.court, [(e.task, e.looked) for e in wanted if e.task], next_month(closing))
        for entry, inputs in zip(wanted, given):
            assert entry.task is not None
            # The copy includes the nights' immediate changes, not the results of decrees yet to be worked.
            entry.basis = side.position
            self.writing[entry.task.decree.id] = asyncio.create_task(self.answer(entry, entry.task, inputs, closing))

    async def answer(self, entry: Entry, task: Task, inputs: dict[str, Any], closing: dict[str, Any]) -> None:
        words = await self.echoes.write(inputs, self.watch(f"echo:{task.decree.id}"))
        entry.notes, entry.waits = [*entry.notes, echo(task, words)], False
        del self.writing[task.decree.id]
        self.land_ready(closing)

    def land_ready(self, closing: dict[str, Any]) -> None:
        """What came ready while other calls go on lands at once when the press has come, unless the first still wants its words."""
        first = next(iter(self.entries.values()), None)
        if isinstance(first, Entry) and not first.waits and (now := self.court.read.calendar()).data != closing:
            self.land(self.court, now, show=self.reach(agenda(self.court, Desk(self.court, closing))))

    def reach(self, due: Agenda) -> tuple[list[Reach], dict[UUID, Reach]]:
        """What the month's nights already changed, and what each decree still to settle may; nobody asks while no item is ready."""
        if not self.entries:
            return [], {}
        unsettled = [decree for decree, _ in due.unreviewed] + [
            t.decree for t in due.tasks if t.kind == "night" and not t.refused and not isinstance(self.entries.get(t.decree.id), Entry)]
        links = self.court.read.links(unsettled)
        return [
            (touched(moves), position)
            for position, moves in self.court.read.night_moves(due.closing, due.decrees, MOVES).items()
        ], {decree.id: (set(links[decree.id].values()), None) for decree in unsettled}

    def withdraw(self, reaches: Collection[Reach]) -> None:
        """Take back the unshown words these overturn; the items stay as they were worked."""
        for key, entry in self.entries.items():
            if isinstance(entry, Entry) and any(overturned(entry, reach) for reach in reaches):
                self.stop_writing(key)
                if entry.told:
                    entry.notes, entry.waits = [note for note in entry.notes if note[1] != "desk"], True

    def stop_writing(self, key: UUID) -> None:
        if writing := self.writing.pop(key, None):
            writing.cancel()

    def land(
        self, court: Court, calendar: EntityView, *, show: tuple[list[Reach], dict[UUID, Reach]] | None = None,
        after: UUID | None = None,
    ) -> None:
        """Both ledgers stop at the first refusal. On the copy resume after its replacement; on the real one wait for words too."""
        keys = list(self.entries)
        if after is not None:
            keys = keys[keys.index(after) + 1:]
        for key in keys:
            entry = self.entries[key]
            if isinstance(entry, Task):
                break
            if show is not None:
                nights, unsettled = show
                if entry.waits or entry.told and any(overturned(entry, r) for r in (*nights, *unsettled.values())):
                    break
            if not enter(court, entry, calendar.id):
                assert entry.task is not None
                self.stop_writing(key)
                self.entries[key] = entry.task
                break
            if show is not None:
                del self.entries[key]
                if entry.told:
                    self.shown(date=calendar.data)

    def side_court(self, calendar: EntityView, closing: dict[str, Any]) -> Side:
        """The side copy, made again whenever the ledger has gone on or an item was taken back."""
        position = self.court.read.position()
        if self.side is None or self.side.position != position:
            self.leave_side()
            directory = TemporaryDirectory(prefix="ming-side-")
            court = self.court.side(Path(directory.name))
            self.side = Side(court, position, directory)
            if calendar.data == closing:
                court.settle(calendar, next_month(closing))
            self.land(court, calendar)
        return self.side

    def leave_side(self) -> None:
        if self.side is not None:
            self.side.court.close()
            self.side.directory.cleanup()
            self.side = None

    def watch(self, slot: str, *, armed: bool = True) -> Watch:
        def stalled() -> None:
            if slot not in self.delayed:
                self.delayed.add(slot)
                self.shown(delay=True)

        def ended() -> None:
            if slot in self.delayed:
                self.delayed.remove(slot)
                self.shown(delay=True)

        return Watch(stalled, ended=ended, armed=armed)


def told(desk: Desk) -> dict[str, Any]:
    """What the month's own work came to, for the calls that go on from it."""
    return {"since": desk_day(previous_month(desk.date)), "told": [
        {"line": f.detail["line"], "detail": f.detail["detail"]} for f in desk.section("echo")
    ]}
