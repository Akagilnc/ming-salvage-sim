"""One real ledger from the press until the desk is filled (ADR 0167)."""

import asyncio
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

from pydantic_ai.models import Model

from ming.middle.calendar import DESK_DAY, next_month, previous_month
from ming.middle.court import Court
from ming.middle.invoke import gather_or_raise
from ming.middle.rules import CAPITAL_REGION
from ming.middle.view import EntityView, FactView
from ming.middle.watch import Watch
from ming.month_steps.agenda import agenda, partition_fronts, world_front
from ming.month_steps.deliberation import Deliberations
from ming.month_steps.desk import Desk
from ming.month_steps.matters import Matters
from ming.month_steps.petitions import answer
from ming.month_steps.rumour import Rumour
from ming.month_steps.secrets import Secrets
from ming.month_steps.voices import Voices
from ming.month_steps.whisper import Whisper
from ming.month_steps.work import Works
from ming.month_steps.world import World


class Month:
    def __init__(self, court: Court, shown: Callable[..., None], track: Callable[[asyncio.Task[Any]], None]) -> None:
        self.court, self.shown, self.track = court, shown, track
        self.model: Model
        self.light_model: Model | None = None
        model = lambda: self.model
        light = lambda: self.light_model if self.light_model is not None else self.model
        self.deliberations, self.secrets = Deliberations(court, model), Secrets(court, model)
        self.matters, self.voices = Matters(court, light), Voices(court, model)
        self.world, self.rumour, self.whisper = World(court, light), Rumour(court, light), Whisper(court, light)
        self.delayed: set[str] = set()

    def presentation(self, desk: Desk, *, pressed: bool, waiting: set[str] | None = None) -> dict[str, Any]:
        if pressed and desk.filled:
            desk = Desk(self.court.read, next_month(desk.date))
        reports = [f for f in desk.facts["secret_report"] if f.detail["text"]]
        told = {f.entity_id for f in reports}
        handlers = {e.id: e.data["handler"] for e in self.court.read.entities("audit", ids=list(told))} if told else {}
        memorials: dict[tuple[str, str], FactView] = {}
        for f in reports:
            memorials.setdefault((handlers[f.entity_id], f.detail["text"]), f)
        return {
            "date": desk.date,
            "rumour": desk.rumour.detail["text"] if desk.rumour else None,
            "whisper": next((f.detail["line"] for f in desk.section("whisper")), None),
            "echoes": [{"decree_id": str(f.entity_id), **{k: f.detail[k] for k in ("title", "line", "detail")}}
                       for f in desk.section("echo")],
            "reports": [{"decree_id": str(f.entity_id), "item_id": f.detail["item_id"], "handler": handler, "text": text}
                        for (handler, text), f in memorials.items()],
            "matters": [m.presentation() for m in desk.matters.values()],
            "world": [{"line": f.detail["line"], "priority": f.detail["priority"]} for f in desk.section("world")],
            "waiting": [{"line": f.detail["line"]} for f in desk.section("waiting")
                        if waiting is None or not f.detail["waiting_people"] or waiting.intersection(f.detail["waiting_people"])],
            "delayed": sorted(self.delayed) if pressed else [],
            "filled": desk.filled and not pressed, "closed": desk.closed and not pressed,
        }

    def choose(self, desk: Desk, petition_id: str, option: int, note: str = "") -> bool:
        """Rule on one petition; an answer once given stands, and no other is taken."""
        found = desk.find(petition_id)
        if found is None or not 0 <= option < len(found[1].detail["options"]):
            raise ValueError("not a petition option")
        matter, petition = found
        if petition_id in matter.answers:
            return False
        answer(self.court, matter, petition, option, note)
        return True

    def open(self, calendar: EntityView, press: dict[str, Any]) -> None:
        """Freeze the ordinary view in the same commit that accepts the press."""
        events = [("interaction", press)]
        if (snapshot := self.court.read.opening_snapshot()) is not None:
            events.append(("month_open", {
                "date": calendar.data, "entities": [e.model_dump(mode="json") for e in snapshot],
                "treasury": self.court.read.treasury(live=True),
            }))
        self.court.record(calendar.id, events)

    async def advance(self, translated: Callable[..., Awaitable[EntityView | None]]) -> bool:
        calendar = self.court.read.calendar()
        desk = Desk(self.court.read, calendar.data)
        # Resume a confirmed press after interruption, leaving the incoming desk untouched.
        closing = desk.date
        if desk.filled:
            for matter in desk.matters.values():
                for petition in matter.open:
                    answer(self.court, matter, petition, petition.detail["dispositions"].index("held"))
        else:
            closing = {**desk.date, **previous_month(desk.date)}
        return bool(await self.settle(calendar, closing, translated))

    async def tell(self, date: dict[str, Any], reports: list[str]) -> None:
        if Desk(self.court.read, date).rumour:
            return
        text = await self.rumour.write(date, self.watch("rumour"), reports)
        capital = next(iter(self.court.read.named_entities([("region", CAPITAL_REGION)])))
        self.court.record(capital, [("reported", {"section": "rumour", "text": text, "audience": "public", "date": date})])
        self.shown()

    async def settle(self, calendar: EntityView, closing: dict[str, Any], translated: Callable[..., Awaitable[EntityView | None]]) -> bool:
        if calendar.data == closing:
            ready = await translated(calendar=calendar)
            if ready is None:
                return False
            self.court.settle(ready, next_month(closing), accounts=False)
            calendar = self.court.read.calendar()
            self.shown(date=calendar.data)
        self.court.settle_journeys({**calendar.data, "day": DESK_DAY})
        await self.bring(closing, Works(self.court, calendar, lambda: self.model))
        return True

    async def bring(self, closing: dict[str, Any], work: Works) -> None:
        calendar = work.calendar
        date = calendar.data
        desk = Desk(self.court.read, date)
        # Rebuild joint fronts on resume, without reviewing or working a landed item twice.
        resumed = desk.unanswered
        worked = {f.entity_id for f in desk.facts["worked"]}
        done = worked - resumed
        prior = Desk(self.court.read, closing)
        tasks = agenda(self.court, prior, done)
        await self.deliberations.convene([t for t in tasks if t.entity.id not in worked], closing, self.watch)
        public = {t.entity.id: t.public_order() for t in tasks if t.entity.kind == "decree" and not t.secret}
        fronts, provinces = partition_fronts(self.court, [t for t in tasks if t.entity.id not in done])
        pending = ({key: task for key, task in front.items() if key not in resumed} for front in fronts)
        await gather_or_raise(*(work.run(front, self.watch(f"work:{next(iter(front))}"), public, provinces) for front in pending if front))
        if self.court.read.game_over() is not None:
            self.shown(date=date)
            return
        self.court.settle_accounts(calendar, date=closing)
        self.court.settle_journeys({**date, "day": DESK_DAY})
        if not desk.facts["world_activity"] and not desk.facts["matters_set"]:
            await work.run(world_front(calendar), self.watch(f"work:{calendar.id}"))
            self.court.settle_journeys({**date, "day": DESK_DAY})
            if self.court.read.game_over() is not None:
                self.shown(date=date)
                return
        # World activity can still change the armies and regions read by the open reports.
        reports = self.rumour.reports(date)
        jobs = [self.present(Desk(self.court.read, date), prior, headlines=not reports)]
        if reports:
            jobs.append(self.tell(date, reports))
        await gather_or_raise(*jobs)

    async def present(self, desk: Desk, prior: Desk, *, headlines: bool) -> None:
        date = desk.date
        if not desk.facts["matters_set"]:
            await self.matters.run(desk, self.watch("matters"))
            desk = Desk(self.court.read, date)
            if desk.matters:
                self.shown(desk)
        shown = partial(self.shown, date=date)

        async def brief() -> None:
            if not desk.section("waiting"):
                await self.world.run(desk, prior, shown, self.watch("echo"))
                # Once a month, when its news is in. Nobody waits for him: a word that comes late keeps its own month, off the new desk.
                self.track(asyncio.create_task(self.whisper.run(desk, self.shown, self.watch("whisper"))))
            if headlines:
                await self.tell(date, [])

        await gather_or_raise(self.voices.run(desk, shown, self.watch), brief(),
                              self.secrets.run(desk, shown, self.watch))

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
