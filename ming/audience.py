"""Audience user: scene rounds and the sole whole-night translation path."""

import asyncio
import json
from collections.abc import Callable
from typing import Any
from uuid import UUID

from pydantic_ai import Agent, RunContext
from pydantic_ai.models import Model
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    SystemPromptPart,
    UserPromptPart,
)

from ming.middle.court import Court
from ming.middle.concepts import ACTING, AUDIENCE, DECREE, DECREE_EVENT, DISCOVERED, HANDLER, HELD, INTERIM, PEOPLE, SECRET
from ming.middle.translate import INSTRUCTIONS, declaration_agent
from ming.middle.declaration import NightDeclaration
from ming.middle.invoke import TextUpdate, invoke
from ming.middle.night import NightHeader, NightSetting, NightView
from ming.middle.opening import CONTENT
from ming.middle.records import read_records
from ming.middle.view import Officials


class Audience:
    translation = declaration_agent(
        NightDeclaration,
        "\n".join((INSTRUCTIONS, DECREE, SECRET, HANDLER, PEOPLE, ACTING, INTERIM, DISCOVERED, AUDIENCE, DECREE_EVENT, HELD)),
    )

    def __init__(self, court: Court, on_dismiss: Callable[[], None], on_hall: Callable[[list[str]], object]) -> None:
        self.court = court
        self.on_dismiss = on_dismiss
        self.on_hall = on_hall
        self.model: Model
        self._night_id: UUID | None = None
        self._system: ModelRequest | None = None
        self._turn: asyncio.Task[str] | None = None
        self.turn_setting: NightSetting | None = None
        self.turn_id: str | None = None
        # The night awaiting dismissal and the turn whose scene model asked for it (None for the button).
        self._dismiss_requested: tuple[UUID, str | None] | None = None

    @property
    def identity(self) -> Officials:
        return Officials(people=self.court.read.entities("audit", ids=[self.night_id])[0].data["hall"])

    @property
    def night_id(self) -> UUID:
        if self._night_id is None:
            raise ValueError("open an audience night first")
        return self._night_id

    def pending_actions(
        self, items: dict[str, Any], night: NightHeader | None, *, pending_nights: tuple[UUID, ...],
    ) -> dict[str, Any]:
        pending: dict[str, Any] = {}
        if item := items.get("say"):
            payload = item["payload"]
            if night and not night.closed and str(night.id) == payload["night_id"]:
                said = (any(t.id == payload["turn_id"] for t in night.turns) if isinstance(night, NightView)
                        else self.court.read.has_facts(night.id, "turn", date=None, detail={"id": payload["turn_id"]}))
                if not said or self.court.read.has_facts(night.id, "dismiss_requested", date=None):
                    pending["say"] = item
        if item := items.get("translation"):
            if set(item["payload"]["nights"]) & {str(n) for n in pending_nights}:
                pending["translation"] = item
        return pending

    def open(self, night: NightHeader | None = None, *, date: dict[str, Any] | None = None) -> bool:
        previous = self._night_id
        if night is None:
            self._night_id, created = self.court.open_night(date=date)
            closed = False
        else:
            self._night_id, created, closed = night.id, False, night.closed
        if previous != self._night_id:
            self._system = None
        if not closed and self._system is None:
            self._system = ModelRequest(parts=[
                SystemPromptPart(SCENE_RULES),
                SystemPromptPart(json.dumps(self.court.scene_material(), ensure_ascii=False)),
            ])
        requests = self.court.read.facts("audit", entity_id=self.night_id, kind="dismiss_requested") if not closed and not created else ()
        if requests:
            self._dismiss_requested = (self.night_id, next((f.detail["turn_id"] for f in requests if "turn_id" in f.detail), None))
        return created

    def dismiss(self, turn_id: str | None = None) -> None:
        """turn_id names the turn whose scene model dismissed the night; the button passes none."""
        if self._turn is not None and not self._turn.done() and (turn_id or self._dismiss_requested is None):
            self.court.record(self.night_id, [("dismiss_requested", {"turn_id": turn_id} if turn_id else {})])
        self._dismiss_requested = (self.night_id, turn_id or (self._dismiss_requested and self._dismiss_requested[1]))
        if self._turn is None or self._turn.done():
            self._finish_dismiss()

    def _finish_dismiss(self) -> None:
        if self._dismiss_requested is not None:
            night_id, turn_id = self._dismiss_requested
            self.court.record(night_id, [("dismissed", {})], {"closed": True, "dismissed_turn": turn_id})
            self._dismiss_requested = None
            self.on_dismiss()

    async def translate_pending(self) -> None:
        for night_id in self.court.pending_nights():
            night = self.court.night(night_id)
            result = await self.court.translate(
                self.translation, night.model_dump_json(), night_id,
                model=self.model,
            )
            self.court.land(result)

    async def say(
        self, night: NightView, words: str, turn_id: str, on_delta: Callable[[TextUpdate], None] | None = None
    ) -> str:
        for turn in night.turns:
            if turn.id == turn_id:
                self._finish_dismiss()
                return turn.scene
        if night.closed:
            raise ValueError("night already closed")
        self._turn = asyncio.create_task(self._generate(words, turn_id, on_delta, night))
        return await self._turn

    async def _generate(
        self, words: str, turn_id: str, on_delta: Callable[[TextUpdate], None] | None,
        night: NightView,
    ) -> str:
        assert self._system is not None
        history: list[ModelMessage] = [self._system]
        for turn in night.turns:
            history.extend([
                ModelRequest(parts=[UserPromptPart(turn.emperor_words)]),
                ModelResponse(parts=[TextPart(turn.scene)]),
            ])
        self.turn_setting, self.turn_id = None, turn_id  # A resumed inference belongs to this turn, not the next one.
        try:
            result = await invoke(
                scene,
                words,
                deps=self, model=self.model, conversation_id=str(self.night_id),
                message_history=history,
                on_delta=on_delta,
            )
            declared = self.turn_setting
            self.court.record(
                self.night_id,
                [("turn", {"id": turn_id, "scene": result.output})],
                {"setting": declared.model_dump()} if night.setting is None and declared is not None else None,
                words=words,
            )
            return result.output
        finally:
            self._finish_dismiss()


async def declare_setting(ctx: RunContext[Audience], setting: NightSetting) -> NightSetting:
    """首轮回话前声明本夜实际时辰、地点；随成功回话落账。已定的本夜时地保持不变。"""
    ctx.deps.turn_setting = setting
    return setting


async def get_hall(ctx: RunContext[Audience]) -> tuple[str, ...]:
    """看今夜殿上名单。"""
    return tuple(ctx.deps.identity.people)


async def set_hall(
    ctx: RunContext[Audience], add: list[str], remove: list[str]
) -> dict[str, object]:
    """有人入殿或退下时先改名单；不在京师的人加不进殿。成功时对本次加入且在殿者附档案。

    附档与 read_records 同一固定页预算：结果带 ok、kind=person、key=本次加入且在殿者及首屏；超预算时 next 或字段
    read 用 read_records 按同一 kind、key 续取。附档成功时不回显殿上名单，要看名单用 get_hall。
    """
    result, changed = ctx.deps.court.set_hall(ctx.deps.night_id, add, remove)
    if changed:
        ctx.deps.on_hall(result.hall)
    if result.ok and (admitted := [name for name in add if name in result.hall]):
        page = ctx.deps.court.read.query(ctx.deps.identity, "person", admitted)
        return {"ok": True, "kind": "person", "key": admitted, **page}
    return result.model_dump()


async def dismiss(ctx: RunContext[Audience]) -> None:
    """退朝：结束今夜召对。"""
    ctx.deps.dismiss(ctx.deps.turn_id)


SCENE_RULES = "\n".join(((CONTENT / "prompts/scene_agent.md").read_text(), DECREE, SECRET, HANDLER, PEOPLE, ACTING, INTERIM))

scene = Agent(
    name="scene",
    output_type=str,
    deps_type=Audience,
    tools=[read_records, get_hall, set_hall, dismiss, declare_setting],
)
