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
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    TextPart,
    SystemPromptPart,
    UserPromptPart,
)
from pydantic_core import to_jsonable_python

from ming.middle.court import Court
from ming.middle.concepts import ACTING, DECREE, FISCAL_SUBSTRATE, HANDLER, INTERIM, LAND_SURVEY, PEOPLE, SECRET
from ming.middle.translate import declaration_agent
from ming.middle.invoke import TextUpdate, invoke
from ming.middle.night import NightHeader, NightView
from ming.middle.opening import CONTENT
from ming.middle.records import Materials, read_records
from ming.middle.view import EntityView, Officials
from ming.middle.watch import Watch


def speech(text: str, label: str | None = None, excerpt: str = "", public_decree: bool = False) -> str:
    words = f"皇帝口谕：「{text}」"
    if public_decree:
        words = f"[明发圣旨]\n{words}"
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
    translation = declaration_agent("\n".join((DECREE, SECRET, HANDLER, PEOPLE, INTERIM)))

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
                SystemPromptPart(json.dumps(self.court.scene_material(calendar) | {"setting": night.setting.model_dump()}, ensure_ascii=False)),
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
        self, night: NightView, payload: dict[str, Any], on_delta: Callable[[TextUpdate], None],
    ) -> str:
        # A recovered turn may still owe the dismissal, even if its reply landed.
        if not night.closed and self.court.read.has_facts(night.id, "dismiss_requested", date=None):
            self._dismiss_requested = night.id
        for turn in night.turns:
            if turn.id == payload["turn_id"]:
                self._finish_dismiss()
                return turn.scene
        if night.closed:
            raise ValueError("night already closed")
        self._turn = asyncio.create_task(self._generate(night, payload, on_delta))
        return await self._turn

    async def _generate(
        self, night: NightView, payload: dict[str, Any], on_delta: Callable[[TextUpdate], None],
    ) -> str:
        words = payload["words"]
        context = payload.get("context", {})
        public_decree = payload.get("public_decree", False)
        assert self._system is not None
        # Each landed line as it happened: its words and scene, and between them whatever was looked up.
        history: list[ModelMessage] = [self._system]
        exchanges = self.court.read.facts("audit", entity_id=self.night_id, kind="exchange", date=None)
        for turn, exchange in zip(night.turns, exchanges, strict=True):
            history.extend([
                ModelRequest(parts=[UserPromptPart(speech(turn.emperor_words, turn.context_label, turn.context_excerpt, turn.public_decree))]),
                *ModelMessagesTypeAdapter.validate_python(exchange.detail["messages"]),
                ModelResponse(parts=[TextPart(turn.scene)]),
            ])
        count = len(self.court.read.facts("audit", entity_id=self.night_id, kind="discarded_turn", date=None))
        session = uuid5(self.night_id, f"discard:{count}") if count else self.night_id
        try:
            result = await invoke(
                scene,
                speech(words, public_decree=public_decree, **context),
                deps=self, model=self.model, conversation_id=str(session),
                message_history=history,
                on_delta=on_delta,
            )
            self.court.record(
                self.night_id,
                [("turn", {"id": payload["turn_id"], "scene": result.output, "public_decree": public_decree,
                           **{f"context_{k}": v for k, v in context.items()}}),
                 ("exchange", {"messages": to_jsonable_python(result.new_messages()[1:-1])})],
                words=words,
            )
            return result.output
        finally:
            self._finish_dismiss()


async def get_hall(ctx: RunContext[Audience]) -> tuple[str, ...]:
    """看今夜殿上名单。"""
    return tuple(ctx.deps.identity.people)


async def set_hall(
    ctx: RunContext[Audience], add: list[str], remove: list[str]
) -> dict[str, object]:
    """有人入殿或退下时先改名单；不在京师的人加不进殿。成功时附本次加入且在殿者的档案，以及各库此刻的存银。

    treasuries 按此刻殿上众人所知给：有知情者在殿的给银两数，其余为 null；动账来历用 read_records 查。
    档案与 read_records 同一固定页预算：结果带 ok、kind=person、key=本次加入且在殿者，及首屏；超预算时 next 或字段
    read 用 read_records 按同一 kind、key 续取。附档成功时不回显殿上名单，要看名单用 get_hall。
    """
    result, changed = ctx.deps.court.set_hall(ctx.deps.night_id, add, remove)
    if changed:
        ctx.deps.on_hall(result.hall)
    if result.ok and (admitted := [name for name in add if name in result.hall]):
        identity, read = ctx.deps.identity, ctx.deps.court.read
        # The profile carries the balances the hall now knows (#1965), all of them on this first page.
        treasuries = {account.key: account.data.get("taels") for account in read.entities(identity, kind="account")}
        return {"ok": True, "kind": "person", "key": admitted, "treasuries": treasuries, **read.query(identity, "person", admitted)}
    return result.model_dump()


async def dismiss(ctx: RunContext[Audience]) -> None:
    """退朝：结束今夜召对。"""
    ctx.deps.dismiss(ctx.deps.night_id)


SCENE_RULES = "\n".join(((CONTENT / "prompts/scene_agent.md").read_text(), DECREE, SECRET, HANDLER, PEOPLE, ACTING, INTERIM, LAND_SURVEY, FISCAL_SUBSTRATE))

scene = Agent(
    name="scene",
    output_type=str,
    deps_type=Audience,
    tools=[read_records, get_hall, set_hall, dismiss],
)
