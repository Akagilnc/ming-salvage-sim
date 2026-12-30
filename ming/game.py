"""Shared action lifecycle between the transport adapters and the two users."""

import asyncio
from collections.abc import Callable
from functools import partial
from typing import Any, Literal, NamedTuple, Self
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, ValidationError, field_validator
from pydantic_ai.exceptions import ModelHTTPError

from ming.audience import Audience
from ming.middle.calendar import CAPITAL, previous_month
from ming.middle.court import Court
from ming.middle.invoke import Settings, configured_model
from ming.middle.reading import in_month
from ming.middle.view import EntityView, FactView
from ming.middle.night import NightHeader, NightView
from ming.month import Month
from ming.month_steps.desk import Desk, petition_view


def same_call(item: dict[str, Any], action: str, payload: dict[str, Any]) -> bool:
    return item["action"] == action and item["payload"].get("context") == payload.get("context") and all(
        item["payload"].get(key) == value for key, value in payload.items()
    )


class InvalidAction(ValueError):
    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


type ActionName = Literal["open", "say", "dismiss", "month", "choose", "retry", "discard"]


class SayContext(BaseModel):
    label: str = ""
    excerpt: str = ""

    @field_validator("label")
    @classmethod
    def short_label(cls, value: str) -> str:
        return value.strip()[:120].rstrip()

    @field_validator("excerpt")
    @classmethod
    def short_excerpt(cls, value: str) -> str:
        return value.strip()[:2500].rstrip()


class Action[Name](BaseModel):
    action: Name
    words: str = ""
    context: SayContext | None = Field(default=None, exclude_if=lambda v: v is None)
    petition: UUID | None = None
    option: int = Field(default=-1, strict=True)

    @field_validator("context")
    @classmethod
    def nonempty_context(cls, value: SayContext | None) -> SayContext | None:
        return value if value and (value.label or value.excerpt) else None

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
    desk: Desk
    game_over: dict[str, Any] | None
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
        light_model: Settings | None = None,
    ) -> None:
        self.court = court
        self.emit: Callable[[dict[str, Any]], None] | None = None
        self.live: dict[str, str] = {}
        self.audience = Audience(court, self.start_background, partial(self.notify, "hall"))
        self.month = Month(court, self.show_desk)
        self.audience.watch = self.month.watch("echo:night", armed=False)
        self.configure(model, month_model=month_model, light_model=light_model)
        self.active: asyncio.Task[Any] | None = None
        self.background: set[asyncio.Task[Any]] = set()
        self.translation: asyncio.Task[Any] | None = None

    def configure(
        self, model: Settings, *, month_model: Settings | None = None, light_model: Settings | None = None,
    ) -> None:
        self.audience.model = configured_model(model)
        self.month.model = (
            configured_model(month_model)
            if month_model is not None else self.audience.model
        )
        self.month.light_model = configured_model(light_model) if light_model is not None else None

    def close(self) -> None:
        self.court.close()

    def show_desk(self, desk: Desk | None = None, *, date: dict[str, Any] | None = None, delay: bool = False) -> None:
        """Push the month /state would show; that a call is late is told only to a player waiting for it."""
        if self.emit is None:
            return
        desk = desk or (Desk(self.court.read, date) if date else Desk.current(self.court.read))
        items = self.court.interactions(desk.date) if desk.filled else {}
        pressed = self.month_item(items.get("month"), desk) is not None
        if pressed or not delay:
            self.notify("desk", self.month.presentation(desk, pressed=pressed))

    def notify(self, event: str, data: Any) -> None:
        if event == "delta":
            self.live[event] = (
                data["replace"] if isinstance(data, dict)
                else self.live.get(event, "") + data
            )
        if self.emit:
            self.emit({"event": event, "data": data})

    def interaction(
        self, action: str, status: str, payload: dict[str, Any], *, calendar: EntityView,
    ) -> dict[str, Any]:
        item = {"key": action, "action": action, "status": status, "payload": payload, "date": calendar.data}
        if action == "month" and status == "accepted" and payload["date"] == calendar.data:
            self.month.open(calendar, item)
        elif action == "say" and status == "discarded" and payload.get("turn_id"):
            discarded = FactView(
                entity_id=UUID(payload["night_id"]), kind="discarded_turn",
                emperor_words="", detail={"turn_id": payload["turn_id"]},
            )
            self.court.record(calendar.id, [("interaction", item)], related=[(discarded, None)])
        else:
            self.court.record(calendar.id, [("interaction", item)])
        return item

    def actions(
        self, *, full_night: bool = False, pending_nights: tuple[UUID, ...] | None = None,
        calendar: EntityView | None = None, night: NightHeader | None = None, screen: str | None = None,
    ) -> ActionFacts:
        """Synchronous action materials; never carried into scheduled work."""
        calendar = self.court.read.calendar() if calendar is None else calendar
        items = self.court.interactions(calendar.data)
        desk = Desk(self.court.read, calendar.data)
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
        game_over = self.court.read.game_over()
        if game_over is None and (month := self.month_item(items.get("month"), desk)):
            pending["month"] = month
        failures = tuple(sorted((failed[key] for key in pending if key in failed),
                                key=lambda i: i["action"] == "translation"))
        return ActionFacts(calendar, night, pending, desk, game_over, pending_nights, failures, reported)

    @staticmethod
    def month_item(item: dict[str, Any] | None, desk: Desk) -> dict[str, Any] | None:
        """A press is under way until the desk it opens is filled; the ledger alone says so after a restart."""
        if desk.filled:
            return item if item and item["payload"]["date"] == desk.date else None
        payload = {"date": previous_month(desk.date)}
        return item or {"key": "month", "action": "month", "status": "accepted", "payload": payload, "date": desk.date}

    def running(self, interactions: dict[str, Any]) -> tuple[dict[str, Any], ...]:
        return tuple(i for i in interactions.values() if i["status"] != "failed" and i["action"] != "translation")

    @staticmethod
    def blocked(facts: ActionFacts) -> bool:
        """The next month waits for every matter to be ruled."""
        return "month" in facts.interactions or not facts.desk.closed

    def face(self, facts: ActionFacts) -> str:
        if facts.game_over is not None:
            return "desk"
        if facts.night and not facts.night.closed:
            return "audience"
        # A month settles only from a press on (ADR 0167); the opening desk waits for its rulings unpressed.
        pressed = "month" in facts.interactions or facts.desk.opened
        return "month" if pressed and self.blocked(facts) else "desk"

    def _waiting_people(self, facts: ActionFacts, desk: dict[str, Any]) -> tuple[list[str], set[str]]:
        read = self.court.read
        people = read.entities("emperor", kind="person")
        waiting = set(read.waiting_audience())
        candidates = {p.id: p.key for p in people if p.key in waiting}
        lines = "\n".join(w["line"] for w in desk["waiting"])
        candidates.update(
            (p.id, p.key) for p in people
            if p.key != "王承恩" and p.key in lines
            and p.data.get("location") == CAPITAL and p.data.get("status") in (None, "active")
            and not p.data.get("transit_to")
        )
        admitted = self._admitted_this_month(facts, list(candidates))
        served = {name for person, name in candidates.items() if person in admitted and name not in waiting}
        return [name for name in candidates.values() if name not in served], served

    def _admitted_this_month(self, facts: ActionFacts, candidate_ids: list[UUID]) -> set[UUID]:
        # The emperor's month-opening snapshot predates live admissions and their nights.
        read = self.court.read
        admissions = read.facts("world", kind="audience_admitted", entity_id=candidate_ids)
        nights = read.entities("world", kind="night", ids=[UUID(f.detail["night_id"]) for f in admissions])
        this_month = {str(n.id) for n in nights if in_month(n.data, facts.calendar.data)}
        return {f.entity_id for f in admissions if f.detail["night_id"] in this_month}

    def records(self) -> dict[str, Any]:
        book = self.court.read.read_records("emperor")
        office_names = {
            appointment["office"]
            for entity in book["entities"] if entity["kind"] == "person"
            for appointment in entity["data"].get("appointments", [])
        }
        offices = self.court.read.entities("open", kind="office", key=sorted(office_names)) if office_names else ()
        book["office_departments"] = {o.key: str(o.data.get("department") or "") for o in offices}
        return book

    def presentation(
        self, facts: ActionFacts | None = None, *,
        resume: Callable[[ActionFacts, tuple[dict[str, Any], ...]], None] | None = None,
    ) -> dict[str, Any]:
        facts = self.actions(full_night=True) if facts is None else facts
        latest, interactions, failures = facts.night, facts.interactions, facts.failures
        running = self.running(interactions)
        if resume is not None:
            resume(facts, running)
        if latest is not None and not isinstance(latest, NightView):
            latest = self.court.night(latest)
        night = latest.model_dump(mode="json") if latest else None
        pending = next((i for i in running if i["action"] == "month"), next(iter(running), None))
        failure = next(iter(failures), None)
        desk = self.month.presentation(facts.desk, pressed="month" in interactions)
        waiting, served = self._waiting_people(facts, desk)
        desk["waiting"] = [
            w for w in desk["waiting"]
            if any(name in w["line"] for name in waiting)
            or not any(name in w["line"] for name in served)
        ]
        state: dict[str, Any] = {
            "night": night, "date": facts.calendar.data,
            "treasury_detail": self.court.read.treasury_breakdown(),
            "treasury": self.court.read.treasury(
                live=facts.game_over is not None or (facts.desk.filled and "month" not in interactions)
            ),
            "petitions": [petition_view(p) for p in facts.desk.pending],
            "waiting_people": waiting,
            "desk": desk,
            # The same answer an action gets: a step still finishing takes no other.
            "game_over": facts.game_over,
            "reign_stats": self.court.read.reign_stats() if facts.game_over is not None else None,
            "running": facts.game_over is None and failure is None and (pending is not None or self.busy()),
            "failure": failure, "pending": pending,
        }
        if self.emit is not None:
            state.update(face=self.face(facts), reported=facts.reported)
        return state

    def reopen(self, facts: ActionFacts, running: tuple[dict[str, Any], ...] | None = None) -> None:
        if facts.game_over is not None or facts.failures:
            return
        self.resume(facts, running)
        pending = facts.pending_nights if facts.pending_nights is not None else self.court.pending_nights()
        if pending:
            self.start_background()

    def resume(self, facts: ActionFacts, running: tuple[dict[str, Any], ...] | None = None) -> None:
        if facts.game_over is not None or facts.failures or self.busy():
            return
        if running is None:
            running = self.running(facts.interactions)
        if running:
            # A recovered turn resumes the month after the turn has landed.
            item = min(running, key=lambda i: i["action"] == "month")
            self.active = asyncio.create_task(self.execute(item["action"], item["payload"]))

    async def command(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        """One action in a process of its own."""
        facts = self.actions()
        self.resume(facts)
        if action == "choose":
            self.choose(payload, facts)
        elif not self.busy():
            self.start(action, payload, retry_same=True, facts=facts)
        await self.drain()
        facts = self.actions()
        return {"date": facts.calendar.data, "petitions": [petition_view(p) for p in facts.desk.pending],
                "game_over": facts.game_over, "failure": next(iter(facts.failures), None)}

    def busy(self) -> bool:
        return self.active is not None and not self.active.done()

    def require_playing(self) -> None:
        if self.court.read.game_over() is not None:
            raise InvalidAction("大明国祚已终，请重开一局或回主菜单", 409)

    def start(
        self,
        action: str,
        payload: dict[str, Any] | None = None,
        *,
        retry_same: bool = False,
        facts: ActionFacts | None = None,
        return_state: bool = False,
    ) -> tuple[asyncio.Task[Any] | None, dict[str, Any] | None]:
        if action == "choose":
            return None, self.choose(payload or {}, facts)
        self.require_playing()
        payload = dict(payload or {})
        if action in {"open", "dismiss"}:
            return None, self.night_action(action, return_state=return_state)
        if self.busy():
            raise InvalidAction("这一步还在进行")
        blank = action == "say" and not payload.get("words", "").strip()
        facts = facts or self.actions(screen=None if blank else action)
        if action == "discard":
            return None, self.discard(facts, payload)
        immediate = return_state and action == "month"
        if action == "month" and not facts.failures and self.blocked(facts):
            raise InvalidAction("案头的事还没批完，不能过月")
        retry = self.accept(action, payload, facts, retry_same=retry_same)
        action, payload = retry or (action, payload)
        immediate = immediate or action == "translation"
        fresh = retry is None
        if facts.night is None and (immediate or (fresh and not blank)):
            facts = facts._replace(night=self.court.latest_night())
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
            self.track(task)
        else:
            self.active = task
        state = None
        if immediate or (self.emit is not None and (action == "say" or (action == "month" and retry is not None))):
            # Only this interaction changed before handing control to the task.
            facts.interactions[action] = item
            cleared = {action, "translation"} if action == "month" and retry is not None else {action}
            failures = tuple(i for i in facts.failures if i["action"] not in cleared)
            state = self.presentation(facts._replace(failures=failures))
            self.notify("state", state)
        return (None if immediate else task), state

    def discard(self, facts: ActionFacts, payload: dict[str, Any]) -> dict[str, Any]:
        failed_say = next((i for i in facts.failures if i["action"] == "say"), None)
        if failed_say is None:
            raise InvalidAction("没有可放弃的发言")
        turn_id = payload.get("turn_id")
        if turn_id is not None and turn_id != failed_say["payload"].get("turn_id"):
            raise InvalidAction("当前失败发言已变更，请刷新后再试")
        self.interaction("say", "discarded", dict(failed_say["payload"]), calendar=facts.calendar)
        facts.interactions.pop("say")
        failures = tuple(i for i in facts.failures if i["action"] != "say")
        state = self.presentation(facts._replace(failures=failures, reported=None))
        self.notify("state", state)
        return state

    def choose(self, payload: dict[str, Any], facts: ActionFacts | None = None) -> dict[str, Any]:
        self.require_playing()
        calendar = facts.calendar if facts else self.court.read.calendar()
        desk = facts.desk if facts else Desk(self.court.read, calendar.data)
        try:
            standing = self.month.choose(desk, str(UUID(str(payload["petition"]))), payload["option"])
        except (ValueError, KeyError) as error:
            raise InvalidAction("无效的批红选项", 400) from error
        if not standing:
            raise InvalidAction("这一疏已经批下，不能改批")
        state = self.presentation(self.actions(full_night=True, calendar=calendar), resume=self.resume)
        self.notify("state", state)
        return state

    def open_night(self, facts: ActionFacts, *, automatic: bool = False) -> tuple[NightHeader | None, bool]:
        latest = facts.night
        if (automatic and facts.failures) or "month" in facts.interactions or not facts.desk.filled:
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
        while self.busy():
            assert self.active is not None
            await asyncio.shield(self.active)
        facts = self.actions()
        if not facts.failures:
            await self.translate(calendar=facts.calendar, pending=facts.pending_nights)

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
        if action == "say":
            self.live.pop("delta", None)
        if self.active is asyncio.current_task():
            self.active = None
        # Only a turn can unblock another action; the month's caller presents its result once.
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
                partial(self.notify, "delta"), context=payload.get("context"),
            )
        if action == "translation":
            await self.audience.translate_pending()
            return True
        # The night's translation is being waited for from now on, so it may no longer hang.
        self.audience.watch.arm()
        try:
            if not await self.month.advance(partial(self.translate, starting=starting)):
                return False
        finally:
            self.audience.watch = self.month.watch("echo:night", armed=False)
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
