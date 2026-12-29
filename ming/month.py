"""One real ledger from the press until the desk is filled (ADR 0167)."""

import asyncio
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any
from uuid import UUID

from pydantic_ai.models import Model

from ming.middle.calendar import next_month, previous_month
from ming.middle.court import Court
from ming.middle.invoke import gather_or_raise
from ming.middle.rules import CAPITAL_REGION
from ming.middle.view import EntityView
from ming.middle.watch import Watch
from ming.month_steps.agenda import agenda, partition_fronts, world_front
from ming.month_steps.deliberation import Deliberations
from ming.month_steps.desk import Desk
from ming.month_steps.echoes import Echoes
from ming.month_steps.materials import DESK_DAY
from ming.month_steps.matters import Matters
from ming.month_steps.petitions import answer
from ming.month_steps.rumour import Rumour
from ming.month_steps.secrets import Secrets
from ming.month_steps.voices import Voices
from ming.month_steps.work import Works
from ming.month_steps.world import World


class Month:
    def __init__(self, court: Court, shown: Callable[..., None]) -> None:
        self.court, self.shown = court, shown
        self.model: Model
        self.light_model: Model | None = None
        model = lambda: self.model
        light = lambda: self.light_model if self.light_model is not None else self.model
        self.deliberations, self.secrets = Deliberations(court, model), Secrets(court, model)
        self.matters, self.voices = Matters(court, light), Voices(court, model)
        self.world, self.rumour, self.echoes = World(court, light), Rumour(court, light), Echoes(court, light)
        self.delayed: set[str] = set()

    def presentation(self, desk: Desk, *, pressed: bool) -> dict[str, Any]:
        if pressed and desk.filled:
            desk = Desk(self.court.read, next_month(desk.date))
        told = {f.entity_id for f in desk.facts["secret_report"]}
        handlers = {e.id: e.data["handler"] for e in self.court.read.entities("audit", ids=list(told))} if told else {}
        return {
            "date": desk.date,
            "rumour": desk.rumour.detail["text"] if desk.rumour else None,
            "echoes": [{"decree_id": str(f.entity_id), **{k: f.detail[k] for k in ("title", "line", "detail")}}
                       for f in desk.section("echo")],
            "reports": [{"decree_id": str(f.entity_id), "item_id": f.detail["item_id"], "handler": handlers[f.entity_id], "text": f.detail["text"]}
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
        closing = desk.date if desk.filled else {**desk.date, **previous_month(desk.date)}
        _, result = await gather_or_raise(self.tell(next_month(closing)), self.settle(calendar, closing, translated))
        return bool(result)

    async def tell(self, date: dict[str, Any]) -> None:
        if Desk(self.court.read, date).rumour:
            return
        text = await self.rumour.write(date, self.watch("rumour"))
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
        desk = Desk(self.court.read, calendar.data)
        tasks = agenda(self.court, Desk(self.court.read, closing), desk)
        prestige = self.court.read.entities("audit", kind="world")[0].data["imperial_prestige"]
        # Reviews read the live ledger and must not see this month's work.
        await gather_or_raise(*(self.deliberations.review(
            task, closing, self.watch(f"echo:{task.entity.id}"), prestige=prestige,
        ) for task in tasks))
        fronts = partition_fronts(self.court, tasks)
        work = Works(self.court, calendar, lambda: self.model)
        # A decree's worked row says nothing about a later world item in the same batch.
        activity = not desk.facts["world_activity"] and not desk.facts["matters_set"]
        calls = [asyncio.create_task(work.run(front, self.watch(f"work:{next(iter(front))}"))) for front in fronts]
        await gather_or_raise(
            self.bring(closing, calls, work, activity),
            self.answer(calendar.data, desk.unanswered),
            *(self.answer(calendar.data, set(front), call) for front, call in zip(fronts, calls)),
        )
        return True

    async def answer(self, date: dict[str, Any], items: set[UUID], call: asyncio.Task[None] | None = None) -> None:
        if call:
            await call
        if self.court.read.game_over() is not None:
            return
        # Newly planned items were not previously worked. Only a resumed batch needs the desk's coverage check.
        worked = self.court.read.facts("open", entity_id=list(items), kind="worked", date=date)
        if worked:
            chunks = [worked[i:i + 4] for i in range(0, len(worked), 4)]
            async def write_chunk(chunk: tuple[Any, ...]) -> None:
                await self.echoes.write(date, chunk, self.watch(f"echo:{min(f.entity_id for f in chunk)}"))
                self.shown(date=date)
            await gather_or_raise(*(write_chunk(chunk) for chunk in chunks))

    async def bring(self, closing: dict[str, Any], calls: list[asyncio.Task[None]], work: Works, activity: bool) -> None:
        """Wait for physical work, not for the people writing its answers."""
        calendar = work.calendar
        date = calendar.data
        await gather_or_raise(*calls)
        self.court.settle_accounts(calendar, date=closing)
        self.court.settle_journeys({**date, "day": DESK_DAY})
        if self.court.read.game_over() is not None:
            self.shown(date=date)
            return
        if activity:
            await work.run(world_front(calendar), self.watch(f"work:{calendar.id}"))
            self.court.settle_journeys({**date, "day": DESK_DAY})
            if self.court.read.game_over() is not None:
                self.shown(date=date)
                return
        desk = Desk(self.court.read, date)
        if not desk.facts["matters_set"]:
            await self.matters.run(desk, self.watch("matters"))
            desk = Desk(self.court.read, date)
            if desk.matters:
                self.shown(desk)
        shown = partial(self.shown, date=date)
        await gather_or_raise(self.voices.run(desk, shown, self.watch), self.world.run(desk, shown, self.watch("world")),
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
