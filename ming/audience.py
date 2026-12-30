"""Audience user: scene rounds and the sole whole-night translation path."""

import asyncio
import json
from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid5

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
from ming.middle.invoke import TextUpdate, invoke
from ming.middle.night import NightHeader, NightSetting, NightView
from ming.middle.opening import CONTENT
from ming.middle.records import Materials, read_records
from ming.middle.view import EntityView, Officials
from ming.middle.watch import Watch


def speech(text: str, label: str | None = None, excerpt: str = "") -> str:
    words = f"皇帝口谕：「{text}」"
    if label is None:
        return words
    document = f"[皇帝指着案头「{label}」问道]"
    if excerpt:
        document += f"\n{excerpt}"
    return f"{document}\n\n{words}"


class Audience:
    # Speakers read people and things as they would know them, not the ledger's figures.
    numeric = False
    query = Materials.query
    translation = declaration_agent(
        "\n".join((INSTRUCTIONS, DECREE, SECRET, HANDLER, PEOPLE, ACTING, INTERIM, DISCOVERED, AUDIENCE, DECREE_EVENT, HELD)),
    )

    def __init__(self, court: Court, on_dismiss: Callable[[], None], on_hall: Callable[[list[str]], object]) -> None:
        self.court = court
        self.on_dismiss = on_dismiss
        self.on_hall = on_hall
        self.model: Model
        # Set by the game: a translation may take its time until the month waits for it.
        self.watch: Watch
        self._night_id: UUID | None = None
        self._system: ModelRequest | None = None
        self._turn: asyncio.Task[str] | None = None
        self.turn_setting: NightSetting | None = None
        self._dismiss_requested: UUID | None = None

    @property
    def identity(self) -> Officials:
        return Officials(people=self.court.read.entities("audit", ids=[self.night_id])[0].data["hall"])

    @property
    def night_id(self) -> UUID:
        if self._night_id is None:
            raise ValueError("open an audience night first")
        return self._night_id

    def pending_actions(
        self, items: dict[str, Any], night: NightHeader | None, *, pending_nights: tuple[UUID, ...], show_turns: bool,
    ) -> tuple[dict[str, Any], NightHeader | None]:
        pending: dict[str, Any] = {}
        if (item := items.get("say")) and item["status"] != "discarded":
            payload = item["payload"]
            if night and not night.closed and str(night.id) == payload["night_id"]:
                if show_turns:
                    night = self.court.night(night)
                said = (any(t.id == payload["turn_id"] for t in night.turns) if isinstance(night, NightView)
                        else self.court.read.has_facts(night.id, "turn", date=None, detail={"id": payload["turn_id"]}))
                if not said or self.court.read.has_facts(night.id, "dismiss_requested", date=None):
                    pending["say"] = item
        if item := items.get("translation"):
            if set(item["payload"]["nights"]) & {str(n) for n in pending_nights}:
                pending["translation"] = item
        return pending, night

    def open(self, night: NightHeader, calendar: EntityView | None = None) -> None:
        if night.id != self._night_id:
            self._night_id = night.id
            self._system = None
        if not night.closed and self._system is None:
            self._system = ModelRequest(parts=[
                SystemPromptPart(SCENE_RULES),
                SystemPromptPart(json.dumps(self.court.scene_material(calendar), ensure_ascii=False)),
            ])

    def dismiss(self, night_id: UUID) -> None:
        if (
            self._turn is not None
            and not self._turn.done()
            and self._dismiss_requested is None
        ):
            self.court.record(night_id, [("dismiss_requested", {})])
        self._dismiss_requested = night_id
        if self._turn is None or self._turn.done():
            self._finish_dismiss()

    def _finish_dismiss(self) -> None:
        if self._dismiss_requested is not None:
            self.court.record(self._dismiss_requested, [("dismissed", {})], {"closed": True})
            self._dismiss_requested = None
            self.on_dismiss()

    async def translate_pending(self) -> None:
        for night_id in self.court.pending_nights():
            night = self.court.night(night_id)
            result = await self.watch.run(lambda: self.court.translate(
                self.translation, night, model=self.model, watch=self.watch,
            ))
            self.court.land(result)

    async def say(
        self, night: NightView, words: str, turn_id: str, on_delta: Callable[[TextUpdate], None] | None = None,
        *, context: dict[str, str] | None = None,
    ) -> str:
        # A recovered turn may still owe the dismissal, even if its reply landed.
        if not night.closed and self.court.read.has_facts(night.id, "dismiss_requested", date=None):
            self._dismiss_requested = night.id
        for turn in night.turns:
            if turn.id == turn_id:
                self._finish_dismiss()
                return turn.scene
        if night.closed:
            raise ValueError("night already closed")
        self._turn = asyncio.create_task(self._generate(words, turn_id, on_delta, night, context))
        return await self._turn

    async def _generate(
        self, words: str, turn_id: str, on_delta: Callable[[TextUpdate], None] | None,
        night: NightView, context: dict[str, str] | None = None,
    ) -> str:
        assert self._system is not None
        history: list[ModelMessage] = [self._system]
        for turn in night.turns:
            history.extend([
                ModelRequest(parts=[UserPromptPart(speech(turn.emperor_words, turn.context_label, turn.context_excerpt))]),
                ModelResponse(parts=[TextPart(turn.scene)]),
            ])
        count = len(self.court.read.facts("audit", entity_id=self.night_id, kind="discarded_turn", date=None))
        session = uuid5(self.night_id, f"discard:{count}") if count else self.night_id
        self.turn_setting = None  # A resumed inference belongs to this turn, not the next one.
        try:
            result = await invoke(
                scene,
                speech(words, **(context or {})),
                deps=self, model=self.model, conversation_id=str(session),
                message_history=history,
                on_delta=on_delta,
            )
            declared = self.turn_setting
            self.court.record(
                self.night_id,
                [("turn", {"id": turn_id, "scene": result.output, **{f"context_{k}": v for k, v in (context or {}).items()}})],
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
    ctx.deps.dismiss(ctx.deps.night_id)


SCENE_RULES = "\n".join(((CONTENT / "prompts/scene_agent.md").read_text(), DECREE, SECRET, HANDLER, PEOPLE, ACTING, INTERIM))

scene = Agent(
    name="scene",
    output_type=str,
    deps_type=Audience,
    tools=[read_records, get_hall, set_hall, dismiss, declare_setting],
)
