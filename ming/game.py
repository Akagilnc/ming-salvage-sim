"""Shared action lifecycle between the transport adapters and the two users."""

import asyncio
from collections.abc import Callable
from functools import partial
from typing import Any, Literal, NamedTuple, Self
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, ValidationError
from pydantic_ai.exceptions import ModelHTTPError

from ming.audience import Audience
from ming.middle.court import Court
from ming.middle.invoke import Settings, configured_model
from ming.middle.view import EntityView
from ming.middle.night import NightHeader
from ming.month import Month


def same_call(item: dict[str, Any], action: str, payload: dict[str, Any]) -> bool:
    return item["action"] == action and all(
        item["payload"].get(key) == value for key, value in payload.items()
    )


class InvalidAction(ValueError):
    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


type ActionName = Literal["open", "say", "dismiss", "month", "choose", "retry"]


class Action[Name](BaseModel):
    action: Name
    words: str = ""
    petition: UUID | None = None
    option: int = Field(default=-1, strict=True)

    @classmethod
    def parse(cls, data: str | bytes) -> Self:
        try:
            return cls.model_validate_json(data)
        except ValidationError as error:
            raise InvalidAction("无效的动作", 400) from error


class ActionFacts(NamedTuple):
    calendar: EntityView
    night: NightHeader | None
    interactions: dict[str, Any]
    choices: dict[str, int]
    pending_nights: tuple[UUID, ...] | None
    failures: tuple[dict[str, Any], ...]
    # The last turn that failed on the closed desk night, whoever closed it: reported, never retried (ADR 0158, 2026-12-07).
    reported: dict[str, Any] | None


class Game:
    def __init__(
        self,
        court: Court,
        model: Settings,
        *,
        month_model: Settings | None = None,
    ) -> None:
        self.court = court
        self.emit: Callable[[dict[str, Any]], None] | None = None
        self.live: dict[str, str] = {}
        self.audience = Audience(court, self.start_background, partial(self.notify, "hall"))
        self.month = Month(court, partial(self.notify, "gazette"))
        self.configure(model, month_model=month_model)
        self.active: asyncio.Task[Any] | None = None
        self.background: set[asyncio.Task[Any]] = set()
        self.translation: asyncio.Task[Any] | None = None

    def configure(
        self, model: Settings, *, month_model: Settings | None = None,
    ) -> None:
        self.audience.model = configured_model(model)
        self.month.model = (
            configured_model(month_model)
            if month_model is not None else self.audience.model
        )

    def notify(self, event: str, data: Any) -> None:
        if event in {"delta", "gazette"}:
            self.live[event] = (
                data["replace"] if isinstance(data, dict)
                else self.live.get(event, "") + data
            )
        if self.emit:
            self.emit({"event": event, "data": data})

    def interaction(
        self, action: str, status: str, payload: dict[str, Any], *, calendar: EntityView | None = None,
    ) -> None:
        key = f"choose:{payload['petition']}" if action == "choose" else action
        calendar = self.court.read.calendar() if calendar is None else calendar
        self.court.record(
            calendar.id,
            [
                (
                    "interaction",
                    {
                        "key": key,
                        "action": action,
                        "status": status,
                        "payload": payload,
                        "date": calendar.data,
                    },
                )
            ],
        )

    def actions(
        self, *, full_night: bool = False, pending_nights: tuple[UUID, ...] | None = None,
        calendar: EntityView | None = None,
    ) -> ActionFacts:
        """Synchronous action materials; never carried into scheduled work."""
        calendar = self.court.read.calendar() if calendar is None else calendar
        items = self.court.interactions(calendar.data)
        choices = self.month.choices(items)
        night = (next(iter(self.court.nights()), None) if full_night else
                 self.court.latest_night() if "say" in items else None)
        if pending_nights is None and "translation" in items:
            pending_nights = self.court.pending_nights()
        pending = self.audience.pending_actions(
            items, night, pending_nights=pending_nights or (),
        )
        said = items.get("say")
        reported = said if (said and said["status"] == "failed" and night and night.closed
                            and said["payload"]["night_id"] == str(night.id)) else None
        items = {key: item for key, item in items.items() if key in pending or key == "month"}
        failures = tuple(sorted((i for i in items.values() if i["status"] == "failed"),
                                key=lambda i: i["action"] == "translation"))
        return ActionFacts(calendar, night, items, choices, pending_nights, failures, reported)

    def running(self, interactions: dict[str, Any], *, waiting: bool) -> tuple[dict[str, Any], ...]:
        return tuple(i for i in interactions.values()
                     if i["status"] != "failed" and i["action"] != "translation"
                     and not (i["action"] == "month" and waiting))

    def face(self, facts: ActionFacts) -> str:
        if facts.night and not facts.night.closed:
            return "audience"
        if "month" in facts.interactions:
            return "month"
        return "month" if self.month.opened(facts.calendar) else "desk"

    def presentation(
        self, facts: ActionFacts | None = None, petitions: list[dict[str, Any]] | None = None,
        running: tuple[dict[str, Any], ...] | None = None,
    ) -> dict[str, Any]:
        facts = self.actions(full_night=True) if facts is None else facts
        calendar, latest, interactions, choices, _, failures, reported = facts
        night = latest.model_dump(mode="json") if latest else None
        if petitions is None:
            petitions = self.month.pending(calendar, choices)
        if running is None:
            running = self.running(interactions, waiting=bool(petitions))
        pending = next((i for i in running if i["action"] == "month"), next(iter(running), None))
        failure = next(iter(failures), None)
        state: dict[str, Any] = {
            "night": night, "date": calendar.data, "petitions": petitions,
            "running": pending is not None and failure is None,
            "failure": failure, "pending": pending,
        }
        if self.emit is not None:
            state.update(self.month.presentation(calendar), face=self.face(facts), reported=reported)
        return state

    def refresh(self, facts: ActionFacts | None = None, *, reopening: bool = False) -> dict[str, Any]:
        """Resume and present from one synchronous read."""
        facts = self.actions(full_night=True) if facts is None else facts
        petitions = self.month.pending(facts.calendar, facts.choices)
        running = self.running(facts.interactions, waiting=bool(petitions))
        resume = self.reopen if reopening else self.resume
        resume(facts, running)
        return self.presentation(facts, petitions, running)

    def reopen(self, facts: ActionFacts, running: tuple[dict[str, Any], ...] | None = None) -> None:
        self.resume(facts, running)
        if facts.pending_nights if facts.pending_nights is not None else self.court.pending_nights():
            self.start_background()

    def resume(self, facts: ActionFacts, running: tuple[dict[str, Any], ...] | None = None) -> None:
        if facts.failures or self.busy():
            return
        if running is None:
            waiting = "month" in facts.interactions and self.month.waiting(facts.calendar, facts.choices)
            running = self.running(facts.interactions, waiting=waiting)
        if running:
            # A recovered turn resumes the month after the turn has landed.
            item = min(running, key=lambda i: i["action"] == "month")
            self.active = asyncio.create_task(self.execute(item["action"], item["payload"]))

    async def command(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        facts = self.accept_choice(payload, full_night=False) if action == "choose" else self.actions()
        item = facts.interactions.get("month")
        petitions = self.month.pending(facts.calendar, facts.choices) if item else []
        self.reopen(facts, self.running(facts.interactions, waiting=bool(petitions)))
        if action == "month" and (not item or item["status"] == "failed"):
            if self.busy() or self.background:
                await self.drain()
                facts = self.actions()
            self.start(action, payload, retry_same=True, facts=facts)
        if self.busy() or self.background:
            await self.drain()
            facts = self.actions()
            petitions = self.month.pending(facts.calendar, facts.choices)
        return {"date": facts.calendar.data, "petitions": petitions, "failure": next(iter(facts.failures), None)}

    def busy(self) -> bool:
        return self.active is not None and not self.active.done()

    def start(
        self,
        action: str,
        payload: dict[str, Any] | None = None,
        *,
        retry_same: bool = False,
        facts: ActionFacts | None = None,
    ) -> asyncio.Task[Any] | None:
        payload = dict(payload or {})
        if action in {"open", "dismiss"}:
            self.night_action(action)
            return None
        if action == "choose":
            self.choose(payload)
            return None
        if self.busy():
            raise InvalidAction("这一步还在进行")
        facts = self.actions() if facts is None else facts
        calendar, night, interactions, _, pending_nights, failures, _ = facts
        if action == "month" and "month" in interactions and not failures:
            return None
        failure = (next(iter(failures), None) if action == "retry" else
                   next((i for i in failures if same_call(i, action, payload)), None) if retry_same else None)
        if action == "retry" and failure is None:
            raise InvalidAction("没有待重试的动作")
        if failure:
            action, payload = failure["action"], dict(failure["payload"])
            if action == "translation":
                payload["nights"] = [str(n) for n in pending_nights or ()]
                if pending := interactions.get("month"):
                    action, payload = "month", dict(pending["payload"])
        else:
            self.accept(action, payload, calendar, night=night, failures=failures)
        self.interaction(action, "accepted", payload, calendar=calendar)
        task = asyncio.create_task(self.execute(action, payload, starting=True))
        if action == "translation":
            self.translation = task
            self.start_background()
            self.track(task)
            self.notify("state", None)
            return None
        self.active = task
        if action != "month":
            self.notify("state", None)
        return task

    def accept_choice(self, payload: dict[str, Any], *, full_night: bool) -> ActionFacts:
        calendar = self.court.read.calendar()
        payload["date"] = calendar.data
        try:
            petition = payload["petition"] = str(UUID(str(payload["petition"])))
            self.month.validate(payload, calendar)
        except (ValueError, KeyError) as error:
            raise InvalidAction("无效的批红选项", 400) from error
        facts = self.actions(full_night=full_night, calendar=calendar)
        self.interaction("choose", "accepted", payload, calendar=calendar)
        if facts.choices.get(petition) != payload["option"]:
            self.month.revise()
        facts.choices[petition] = payload["option"]
        return facts

    def choose(self, payload: dict[str, Any]) -> dict[str, Any]:
        state = self.refresh(self.accept_choice(payload, full_night=True))
        self.notify("state", state)
        return state

    def open_night(self, facts: ActionFacts, *, automatic: bool = False) -> bool:
        if self.face(facts) == "month":
            if automatic:
                return False
            raise InvalidAction("核账期间不能新开召对")
        return self.audience.open(facts.calendar)

    def night_action(self, action: str) -> dict[str, Any] | None:
        if action == "dismiss":
            night = self.court.latest_night()
            if night is None:
                raise InvalidAction("请先召对")
            if night.closed:
                return
            self.audience.open(night)
            self.audience.dismiss()
            if not self.busy():
                state = self.refresh()
                if not self.busy():
                    self.notify("state", state)
                return state
        else:
            if self.busy():
                raise InvalidAction("这一步还在进行")
            facts = self.actions()
            if self.open_night(facts):
                state = self.presentation(facts._replace(night=self.court.night(self.audience.night_id), reported=None))
                self.notify("state", state)
                return state
        return None

    def accept(
        self, action: str, payload: dict[str, Any], calendar: EntityView, *,
        night: NightHeader | None, failures: tuple[dict[str, Any], ...],
    ) -> None:
        payload["date"] = calendar.data
        if any(action != "month" or i["action"] != "translation" for i in failures):
            raise InvalidAction("请重试未完成的动作")
        night = self.court.latest_night() if night is None else night
        opened = night is not None and not night.closed
        if action == "say":
            if not payload.get("words", "").strip() or night is None or not opened:
                raise InvalidAction("请在召对中说话")
            payload.update(night_id=str(night.id), turn_id=str(uuid4()))
        elif opened:
            raise InvalidAction("请先退朝")

    def track(self, task: asyncio.Task[Any]) -> None:
        self.background.add(task)

    def start_background(self) -> None:
        task = asyncio.create_task(self.precompute())
        self.track(task)

    async def translate(
        self, *, starting: bool = False, calendar: EntityView | None = None,
        pending: tuple[UUID, ...] | None = None,
    ) -> EntityView | None:
        while True:
            if self.translation is None or self.translation.done():
                pending = self.court.pending_nights() if pending is None else pending
                if pending:
                    payload = {"nights": [str(n) for n in pending]}
                    self.interaction("translation", "accepted", payload, calendar=calendar)
                    self.translation = asyncio.create_task(self.execute("translation", payload))
            # Register translation retry before showing month acceptance.
            if starting:
                # Registration changes interactions, not the pending night set;
                # scheduled translation cannot run until the await below.
                if self.emit is not None:
                    facts = self.actions(full_night=True, pending_nights=pending)
                    calendar = facts.calendar
                    self.notify("state", self.presentation(facts))
                starting = False
            if self.translation is None or self.translation.done():
                return self.court.read.calendar() if calendar is None else calendar
            output, _ = await asyncio.shield(self.translation)
            if not output:
                return None
            calendar, pending = None, None

    async def precompute(self) -> None:
        while self.active is not None and not self.active.done():
            await asyncio.shield(self.active)
        facts = self.actions()
        if facts.failures:
            return
        calendar = await self.translate(calendar=facts.calendar, pending=facts.pending_nights)
        if calendar is None:
            return
        try:
            await self.month.draft(calendar, speculative=True)
        except Exception:
            # Night speculation has a documented non-blocking failure contract.
            self.court.log.exception("night precomputation failed")

    async def execute(
        self, action: str, payload: dict[str, Any], *, starting: bool = False,
    ) -> tuple[str | bool | None, dict[str, Any] | None]:
        try:
            output = await self.work(action, payload, starting=starting)
            if output is False:  # Translation already reported its failure.
                return None, None
        except Exception as error:
            self.court.log.exception("action=%s", action)
            match error:
                case ModelHTTPError(body=str(reason) | {"message": str(reason)} | {"detail": str(reason)}) if reason:
                    message = reason
                case ModelHTTPError(status_code=status):
                    message = f"HTTP {status}"
                case _:
                    message = str(error)
            self.interaction(
                action,
                "failed",
                {
                    **payload,
                    "type": type(error).__name__,
                    "message": message,
                    "log": str(self.court.error_path),
                },
            )
            output = None
        if action in {"say", "month"}:
            self.live.pop("delta" if action == "say" else "gazette", None)
        if self.active is asyncio.current_task():
            self.active = None
        # Only a turn can unblock another action. Month stops at petitions,
        # failure or advancement; its caller presents the result once.
        state = None
        if action == "say":
            if starting or self.emit is not None:
                state = self.refresh()
            else:
                # A recovered turn without a subscriber has no screen to deliver.
                self.resume(self.actions())
        self.notify("state", state)
        return output, state

    async def work(
        self, action: str, payload: dict[str, Any], *, starting: bool = False,
    ) -> str | bool | None:
        if action == "say":
            night = self.court.night(UUID(payload["night_id"]), complete=False)
            self.audience.open(night)
            return await self.audience.say(
                night, payload["words"],
                payload["turn_id"],
                partial(self.notify, "delta"),
            )
        if action == "translation":
            await self.audience.translate_pending()
            return True
        calendar = await self.translate(starting=starting)
        if calendar is None:
            return False
        await self.month.advance(calendar)
        return None

    async def drain(self) -> None:
        while True:
            if self.active is not None:
                await asyncio.shield(self.active)
            while self.background:
                tasks = list(self.background)
                try:
                    await asyncio.gather(*tasks)
                finally:
                    # Drain itself retires what it awaited: gather over finished tasks
                    # returns without yielding, so a done callback could never run.
                    self.background.difference_update(t for t in tasks if t.done())
            if self.translation is not None:
                await asyncio.shield(self.translation)
            # Reentry can accept work in an earlier lane while a later one waits.
            # No await separates this completion check from the caller's close.
            if not self.busy() and not self.background and (
                self.translation is None or self.translation.done()
            ):
                return
