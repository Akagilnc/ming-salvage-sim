"""Month user: prepare in the background, close the month in code, then fill the next desk (ADR 0167)."""

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import UUID

from pydantic_ai.models import Model

from ming.middle.court import Court
from ming.middle.invoke import gather_or_raise
from ming.middle.rules import CAPITAL_REGION
from ming.middle.view import FactView
from ming.middle.watch import Watch
from ming.month_steps.agenda import Agenda, Task, agenda
from ming.month_steps.bench import Entry, enter
from ming.month_steps.deliberation import Deliberations
from ming.month_steps.desk import Desk
from ming.month_steps.materials import DESK_DAY, desk_day, next_month, previous_month
from ming.month_steps.matters import Matters
from ming.month_steps.petitions import answer
from ming.month_steps.rumour import Rumour
from ming.month_steps.secrets import Secrets
from ming.month_steps.voices import Voices
from ming.month_steps.work import Works
from ming.month_steps.world import World


@dataclass
class Side:
    """The month as it would stand after a press, and how much of the real ledger it holds."""
    court: Court
    position: int


class Month:
    def __init__(self, court: Court, shown: Callable[[], None] = lambda: None) -> None:
        self.court, self.shown = court, shown
        self.model: Model
        model = lambda: self.model
        self.deliberations, self.secrets = Deliberations(court, model), Secrets(court, model)
        self.matters, self.voices = Matters(court, model), Voices(court, model)
        self.world, self.rumour = World(court, model), Rumour(court, model)
        # Prepared items, in the order they were worked; the ledger holds none of them yet.
        self.entries: list[Entry] = []
        self.again: dict[UUID, str] = {}
        self.reviews: dict[UUID, asyncio.Task[None]] = {}
        self.side: Side | None = None
        self.directory = TemporaryDirectory(prefix="ming-side-")
        self.talk: asyncio.Task[str] | None = None
        self.working = asyncio.Lock()
        # From the press until the next desk is filled there is nothing left to do ahead.
        self.closing = False
        self.delayed: set[str] = set()

    def close(self) -> None:
        self.leave_side()
        self.directory.cleanup()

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

    def choose(self, petition_id: str, option: int) -> bool:
        """An answer stands once given; giving the same one again changes nothing."""
        desk = Desk.current(self.court)
        found = desk.find(petition_id)
        if found is None or not 0 <= option < len(found[1].detail["options"]):
            raise ValueError("not a petition option")
        matter, petition = found
        if (given := matter.answers.get(petition_id)) is not None:
            return given["option"] == option
        answer(self.court, matter, petition, option)
        return True

    # Before the press.

    async def prepare(self) -> None:
        """Everything the next month can have ready; the ledger the emperor sees does not move for it."""
        desk = Desk.current(self.court)
        if self.closing or not desk.filled or not (desk.opened or self.court.latest_night()):
            return
        talk = self.talk
        if desk.closed and talk is None:
            talk = self.talk = asyncio.create_task(self.gossip(desk.date))
        self.review_decrees(desk.date)
        async with self.working:
            if self.court.read.calendar().data == desk.date:
                await self.work(desk.date)
        if talk is not None:
            await asyncio.wait({talk})

    async def gossip(self, closing: dict[str, Any]) -> str:
        return await self.rumour.write(next_month(closing), self.watch("rumour"))

    # From the press on.

    async def advance(self, translated: Callable[[], Awaitable[bool]]) -> bool:
        """Close the month on the desk, or go on filling the one already opened."""
        self.closing = True
        try:
            return await self.close_and_fill(translated)
        finally:
            self.closing = False

    async def close_and_fill(self, translated: Callable[[], Awaitable[bool]]) -> bool:
        desk = Desk.current(self.court)
        if desk.filled:
            self.open()
        closing = desk.date if desk.filled else previous_month(desk.date)
        talk = asyncio.create_task(self.tell(closing))
        try:
            if not await translated():
                return False
            if desk.filled:
                self.court.settle(self.court.read.calendar(), next_month(closing))
                self.shown()
            await self.fill(closing)
        finally:
            await asyncio.wait({talk})
        talk.result()
        return True

    def open(self) -> None:
        """Freeze what the emperor sees of the closing month while it is being closed (ADR 0148)."""
        calendar = self.court.read.calendar()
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

    async def fill(self, closing: dict[str, Any]) -> None:
        if self.working.locked():
            # A preparation still in flight goes on with its call; what it has ready lands now.
            self.court.enforce(closing)
            self.land(self.review_decrees(closing))
        async with self.working:
            self.leave_side()
            await self.work(closing)
        self.review(closing)
        self.arrive()
        await gather_or_raise(
            self.secrets.run(Desk.current(self.court).unreported, self.shown, self.watch),
            self.bring(closing),
        )
        self.arrive()

    def arrive(self) -> None:
        """Whoever set out this month and was due before the emperor sat down is there."""
        self.court.settle_journeys({**self.court.read.calendar().data, "day": DESK_DAY})

    async def bring(self, closing: dict[str, Any]) -> None:
        desk = Desk.current(self.court)
        if not desk.facts["matters_set"]:
            worked = self.court.read.entities("audit", ids=[f.entity_id for f in desk.facts["worked"]]) if desk.facts["worked"] else ()
            linked = [entity for found in self.court.read.links(worked).values() for entity in found]
            await self.matters.run(closing, self.told(self.court, closing), linked, self.watch("matters"))
            self.shown()
            desk = Desk.current(self.court)
        await gather_or_raise(
            self.voices.run(desk, self.shown, self.watch),
            self.world.run(self.told(self.court, closing), self.shown, self.watch("world")),
        )

    def review(self, closing: dict[str, Any]) -> None:
        """Every order in force is gone over; those nothing ever came of are recorded as not taken up."""
        calendar = self.court.read.calendar()
        if self.court.read.has_facts(calendar.id, "decrees_reviewed", date=calendar.data):
            return
        rows = {row["id"]: row for row in self.court.read.month_decrees(closing)}
        events = self.court.read.decree_events(list(rows), ("landed", "handled", "completed", "unhandled"))
        followed = self.court.read.referenced(list(rows))
        self.court.record(calendar.id, [("decrees_reviewed", {"date": calendar.data})], related=[
            (FactView(entity_id=decree, kind="unhandled", emperor_words="", detail={"date": calendar.data}), None)
            for decree, row in rows.items() if decree not in followed
            and (row["data"]["secret"] or events.get(decree)) and all(e["kind"] == "landed" for e in events.get(decree, ()))
        ])

    # The items, one after another, on whichever ledger they are being worked.

    async def work(self, closing: dict[str, Any]) -> None:
        """Work what the month owes, on the side copy until the press and on the ledger after it."""
        try:
            while True:
                due = self.review_decrees(closing)
                if self.pressed(closing):
                    self.court.enforce(closing)
                    if self.land(due):
                        continue
                if tasks := due.ready({e.decree for e in self.entries if e.decree}):
                    await self.do(tasks, due, closing)
                elif due.unreviewed:
                    done, _ = await asyncio.wait(
                        [self.reviews[decree.id] for decree, _ in due.unreviewed], return_when=asyncio.FIRST_COMPLETED)
                    for review in done:
                        review.result()
                else:
                    return
        finally:
            started = dict(self.reviews)
            await asyncio.gather(*started.values(), return_exceptions=True)
            for decree in started:
                del self.reviews[decree]

    def review_decrees(self, closing: dict[str, Any]) -> Agenda:
        """What the month owes; every decree the court has yet to see goes to it at once, whatever else is being worked."""
        due = agenda(self.court, Desk(self.court, closing))
        for decree, decision in due.unreviewed:
            if decree.id not in self.reviews:
                self.reviews[decree.id] = asyncio.create_task(
                    self.deliberations.review(decree, decision, closing, self.watch("echo")))
        return due

    async def do(self, tasks: list[Task], due: Agenda, closing: dict[str, Any]) -> None:
        night = tasks[0] if tasks[0].kind == "night" and not tasks[0].refused else None
        if night:
            self.withdraw(self.court.read.links([night.decree])[night.decree.id].values(), night.position)
        court = self.court if self.pressed(closing) else self.side_court(closing)
        basis = self.court.read.position()
        worked: list[Entry] = []

        def deliver(entry: Entry) -> None:
            worked.append(replace(entry, basis=basis))
            if court is not self.court:
                self.entries.append(worked[-1])
                if not self.pressed(closing):
                    return
                self.land(agenda(self.court, Desk(self.court, closing)))
            self.shown()

        doing = {t.decree.id for t in tasks}
        await Works(court, lambda: self.model, self.again).run(tasks, {
            **self.told(court, closing),
            "tonight": [{"text": t.decree.data["text"], "secret": t.secret} for t in due.tasks
                        if t.kind == "night" and not t.refused and t.decree.id not in doing],
        }, deliver, self.watch("echo"))
        if night:
            self.withdraw(set[tuple[str, str]]().union(*(e.touched for e in worked)), night.position)

    def told(self, court: Court, closing: dict[str, Any]) -> dict[str, Any]:
        return {"since": desk_day(closing), "told": [
            {"line": f.detail["line"], "detail": f.detail["detail"]} for f in Desk.current(court).section("echo")
        ]}

    def withdraw(self, touched: Iterable[tuple[str, str]], before: int) -> None:
        """Take back unshown items a newer decree reaches; each is worked again after it."""
        pairs = set(touched)
        kept = [e for e in self.entries if e.basis >= before or not e.touched & pairs]
        if len(kept) < len(self.entries):
            self.entries = kept
            self.leave_side()

    def land(self, due: Agenda) -> bool:
        """Show what is ready, except what a decree still being settled may overturn; say if any was."""
        ready = {e.decree for e in self.entries}
        unsettled = [(decree, None) for decree, _ in due.unreviewed] + [
            (t.decree, t.position) for t in due.tasks if t.kind == "night" and not t.refused and t.decree.id not in ready]
        links = self.court.read.links([decree for decree, _ in unsettled])
        reach = [(set(links[decree.id].values()), position) for decree, position in unsettled]
        entries, self.entries = self.entries, []
        if not entries:
            return False
        for entry in entries:
            if any(entry.touched & pairs and (position is None or entry.basis < position) for pairs, position in reach):
                self.entries.append(entry)
            else:
                self.enter(self.court, entry)
                self.shown()
        return len(self.entries) < len(entries)

    def enter(self, court: Court, entry: Entry) -> bool:
        assert entry.decree is not None
        if reason := enter(court, entry):
            self.again[entry.decree] = reason
        return reason is None

    def side_court(self, closing: dict[str, Any]) -> Court:
        """The side copy, made again whenever the ledger has gone on or an item was taken back."""
        position = self.court.read.position()
        if self.side is None or self.side.position != position:
            self.leave_side()
            court = self.court.side(Path(self.directory.name))
            self.side = Side(court, position)
            court.settle(court.read.calendar(), next_month(closing))
            self.entries = [entry for entry in self.entries if self.enter(court, entry)]
        return self.side.court

    def leave_side(self) -> None:
        if self.side is not None:
            self.side.court.close()
            self.side = None

    def pressed(self, closing: dict[str, Any]) -> bool:
        return self.court.read.calendar().data != closing

    def watch(self, slot: str, *, armed: bool = True) -> Watch:
        def stalled() -> None:
            self.delayed.add(slot)
            self.shown()

        return Watch(stalled, ended=lambda: self.delayed.discard(slot), armed=armed)
