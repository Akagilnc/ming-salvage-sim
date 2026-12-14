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
from ming.middle.night import NightHeader, NightView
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
        self, action: str, status: str, payload: dict[str, Any], *, calendar: EntityView,
    ) -> dict[str, Any]:
        key = f"choose:{payload['petition']}" if action == "choose" else action
        item = {"key": key, "action": action, "status": status, "payload": payload, "date": calendar.data}
        self.court.record(calendar.id, [("interaction", item)])
        return item

    def actions(
        self, *, full_night: bool = False, pending_nights: tuple[UUID, ...] | None = None,
        calendar: EntityView | None = None, night: NightHeader | None = None, screen: str | None = None,
    ) -> ActionFacts:
        """Synchronous action materials; never carried into scheduled work."""
        calendar = self.court.read.calendar() if calendar is None else calendar
        items = self.court.interactions(calendar.data)
        choices = self.month.choices(items)
        if full_night:
            night = next(iter(self.court.nights()), None)
        elif night is None and "say" in items:
            night = self.court.latest_night()
        failed = {key: item for key, item in items.items() if item["status"] == "failed"}
        if pending_nights is None and "translation" in items:
            pending_nights = self.court.pending_nights()
        # A turn is pushed on acceptance only on the web. Translation retries
        # and explicit JSONL opens also return a screen before any task runs.
        if screen == "retry":
            show_turns = self.emit is not None if "say" in failed else "translation" in failed
        else:
            show_turns = screen == "open" or (screen == "say" and self.emit is not None and not failed)
        pending, night = self.audience.pending_actions(
            items, night, pending_nights=pending_nights or (), show_turns=show_turns,
        )
        said = failed.get("say")
        reported = said if (said and night and night.closed and said["payload"]["night_id"] == str(night.id)) else None
        items = {key: item for key, item in items.items() if key in pending or key == "month"}
        failures = tuple(sorted((failed[key] for key in items if key in failed),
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
        self, facts: ActionFacts | None = None, *,
        resume: Callable[[ActionFacts, tuple[dict[str, Any], ...]], None] | None = None,
    ) -> dict[str, Any]:
        facts = self.actions(full_night=True) if facts is None else facts
        calendar, latest, interactions, choices, _, failures, reported = facts
        petitions = self.month.pending(calendar, choices)
        running = self.running(interactions, waiting=bool(petitions))
        if resume is not None:
            resume(facts, running)
        if latest is not None and not isinstance(latest, NightView):
            latest = self.court.night(latest)
        night = latest.model_dump(mode="json") if latest else None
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

    def reopen(self, facts: ActionFacts, running: tuple[dict[str, Any], ...] | None = None) -> None:
        if facts.failures:
            return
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
        if action == "month" and (not item or facts.failures):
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
        return_state: bool = False,
    ) -> tuple[asyncio.Task[Any] | None, dict[str, Any] | None]:
        payload = dict(payload or {})
        if action in {"open", "dismiss"}:
            return None, self.night_action(action, return_state=return_state)
        if action == "choose":
            return None, self.choose(payload)
        if self.busy():
            raise InvalidAction("这一步还在进行")
        blank = action == "say" and not payload.get("words", "").strip()
        if facts is None:
            facts = self.actions(screen=None if blank else action)
        immediate = return_state and action == "month"
        waiting = action == "month" and "month" in facts.interactions and not facts.failures
        retry = self.accept(action, payload, facts, retry_same=retry_same)
        action, payload = retry or (action, payload)
        immediate = immediate or action == "translation"
        fresh = not waiting and retry is None
        if facts.night is None and (immediate or (fresh and not blank)):
            facts = facts._replace(night=self.court.latest_night())
        if waiting:
            return None, self.presentation(facts) if immediate else None
        if fresh and action == "say":
            if blank or facts.night is None or facts.night.closed:
                raise InvalidAction("请在召对中说话")
            payload.update(night_id=str(facts.night.id), turn_id=str(uuid4()))
        elif fresh and facts.night and not facts.night.closed:
            raise InvalidAction("请先退朝")
        item = self.interaction(action, "accepted", payload, calendar=facts.calendar)
        task = asyncio.create_task(self.execute(action, payload, starting=action == "month", return_state=return_state))
        if action == "translation":
            self.translation = task
            self.start_background()
            self.track(task)
        else:
            self.active = task
        state = None
        if immediate or (self.emit is not None and action == "say"):
            # Only this interaction changed before handing control to the task.
            facts.interactions[action] = item
            failures = tuple(i for i in facts.failures if i["action"] != action)
            state = self.presentation(facts._replace(failures=failures))
            self.notify("state", state)
        return (None if immediate else task), state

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
        state = self.presentation(self.accept_choice(payload, full_night=True), resume=self.resume)
        self.notify("state", state)
        return state

    def open_night(self, facts: ActionFacts, *, automatic: bool = False) -> tuple[NightHeader | None, bool]:
        latest = facts.night
        if (automatic and facts.failures) or self.face(facts) == "month":
            if automatic:
                return latest, False
            raise InvalidAction("核账期间不能新开召对")
        night = self.court.create_night(facts.calendar.data) if latest is None or latest.closed else latest
        self.audience.open(night, facts.calendar)
        return night, night is not latest

    def night_action(self, action: str, *, return_state: bool = False) -> dict[str, Any] | None:
        if action == "open" and self.busy():
            raise InvalidAction("这一步还在进行")
        latest = self.court.latest_night()
        if action == "dismiss":
            if latest is None:
                raise InvalidAction("请先召对")
            if latest.closed:
                return self.presentation(self.actions(night=latest)) if return_state else None
            self.audience.dismiss(latest.id)
            if not self.busy():
                state = self.presentation(resume=self.resume)
                if not self.busy():
                    self.notify("state", state)
                return state
        elif latest and not latest.closed and not return_state:
            # An explicit web open in the current night only needs the scene.
            self.audience.open(latest)
        else:
            facts = self.actions(night=latest, screen=action if return_state else None)
            night, created = self.open_night(facts)
            if created or return_state:
                state = self.presentation(facts._replace(night=night, reported=None))
                if created:
                    self.notify("state", state)
                return state
        return None

    def accept(
        self, action: str, payload: dict[str, Any], facts: ActionFacts, *, retry_same: bool,
    ) -> tuple[str, dict[str, Any]] | None:
        """Return the work to retry, or date a new request for night validation."""
        failures = facts.failures
        failure = (next(iter(failures), None) if action == "retry" else
                   next((i for i in failures if same_call(i, action, payload)), None) if retry_same else None)
        if action == "retry" and failure is None:
            raise InvalidAction("没有待重试的动作")
        if failure:
            action, payload = failure["action"], dict(failure["payload"])
            if action == "translation":
                if pending := facts.interactions.get("month"):
                    return "month", dict(pending["payload"])
                payload["nights"] = [str(n) for n in facts.pending_nights or ()]
            return action, payload
        if any(action != "month" or i["action"] != "translation" for i in failures):
            raise InvalidAction("请重试未完成的动作")
        payload["date"] = facts.calendar.data
        return None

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
                    calendar = calendar or self.court.read.calendar()
                    self.interaction("translation", "accepted", payload, calendar=calendar)
                    self.translation = asyncio.create_task(self.execute("translation", payload))
            # Register translation retry before showing month acceptance.
            if starting:
                # Registration changes interactions, not the pending night set;
                # scheduled translation cannot run until the await below.
                if self.emit is not None:
                    facts = self.actions(full_night=True, pending_nights=pending, calendar=calendar)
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
        self, action: str, payload: dict[str, Any], *, starting: bool = False, return_state: bool = False,
    ) -> tuple[str | bool | None, dict[str, Any] | None]:
        calendar = None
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
            calendar = self.court.read.calendar()
            self.interaction(
                action,
                "failed",
                {
                    **payload,
                    "type": type(error).__name__,
                    "message": message,
                    "log": str(self.court.error_path),
                },
                calendar=calendar,
            )
            output = None
        if action in {"say", "month"}:
            self.live.pop("delta" if action == "say" else "gazette", None)
        if self.active is asyncio.current_task():
            self.active = None
        # Only a turn can unblock another action. Month stops at petitions,
        # failure or advancement; its caller presents the result once.
        state = None
        if self.emit is not None or (action == "say" and return_state):
            facts = self.actions(full_night=True, calendar=calendar)
            state = self.presentation(facts, resume=self.resume if action == "say" else None)
        elif action == "say":
            self.resume(self.actions(calendar=calendar))
        self.notify("state", state)
        return output, state if return_state else None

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
