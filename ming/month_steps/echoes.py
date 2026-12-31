"""Open answers cover exactly the unanswered items of the month."""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

from pydantic import Field
from pydantic_ai import Agent, PromptedOutput, RunContext
from pydantic_ai.models import Model

from ming.middle.calendar import previous_month
from ming.middle.court import Court
from ming.middle.declaration import StrictModel
from ming.middle.invoke import invoke
from ming.middle.money import WAN
from ming.middle.records import Materials, read_records
from ming.middle.rules import fail
from ming.middle.view import FactView
from ming.middle.watch import Watch
from ming.month_steps.bench import FIGURES, UNDERWAY, WORDS, Known, Line
from ming.month_steps.desk import Desk
from ming.month_steps.materials import desk_day, encode_inputs, linked_state
from ming.month_steps.petitions import stood


class Echo(StrictModel):
    entity_id: UUID
    folded: list[UUID] = Field(default_factory=list[UUID])
    title: str
    line: Line
    known: Known
    detail: str


class EchoBatch(StrictModel):
    echoes: list[Echo]


@dataclass
class Answers(Materials):
    ids: set[UUID]


class Echoes:
    agent = Agent(
        name="echo", output_type=PromptedOutput(EchoBatch), deps_type=Answers, tools=[read_records], retries=1,
        instructions=f"""把本月 items 回禀皇帝。合写须是同案，且发生在同一地或属于同一事项。合写时以一件为 entity_id，其余合写件列入 folded。凡 folded 非空，title、line、detail 各自都须涵盖全部合写事项，不得只以其中一件为题、正文却只写另一件。每件 id 在 entity_id 或 folded 恰好出现一次。title 简明点出皇帝实际裁定，同案一疏已批、他疏留中时标题只写实裁，不附某人疏留中，不用未选之议作标题，不拼接问句。凡发回改票，只报已发回内阁改票，标题、简报和详情均不得臆造或预告改拟内容。未确认案头已有对应请裁件，不得虚构或预告「另疏请旨」「另请」等后续奏请。太仓（国库）、内库现银以结算后的 treasury_wan（万两）为准，勿沿用月内早先的余额。具名简报 line 和详情 detail 说清成败、受阻与后患。只报今日已传至京师的消息，勿将远事当作已知再附「最快下月初抵京」。只写本月实况，驳而未颁、unhandled 未办的照实回报。御批文字以皇帝实际裁定为准；举主、署名与原请立场逐疏核对 petitions 的 signer 和 text，原疏署名人只是具疏者，其原请可能与御批相反，切勿将皇帝否决或另行裁定之旨写成「依某某所请」。据 landed 回报，taels 与 region.fund_transfer 均以 paid 实付、received 实收为准（两），勿把 asked 原拟当实拨。未足照 limit_reason 说明出款余额不足（balance）或仅需补清所欠（obligation）。缺材料直接用 read_records 查。{WORDS}{FIGURES}{UNDERWAY}""",
    )

    def __init__(self, court: Court, model: Callable[[], Model]) -> None:
        self.court, self.model = court, model

    async def write(self, date: dict[str, Any], worked: tuple[FactView, ...], watch: Watch, prior: Desk) -> None:
        closing = previous_month(date)
        ids = [f.entity_id for f in worked]
        entities = self.court.read.entities("open", ids=ids)
        events = self.court.read.decree_events(ids, closing)
        results = self.court.read.open_results(ids, date)
        links = self.court.read.links(entities)
        undone = {f.entity_id for f in worked if f.detail.get("unhandled")}
        deps = Answers(self.court, "open", set(ids))
        linked = linked_state(
            self.court, (key for found in links.values() for key in found), date, "open",
            landed={(str(item), row["event"]) for item, rows in results.items() for row in rows},
        )
        inputs = encode_inputs(self.court, {
            "today": desk_day(date), "since": desk_day(closing), "date": {k: date[k] for k in ("year", "month")},
            "treasury_wan": {k: round(v / WAN, 1) for k, v in self.court.read.treasury(live=True).items()},
            "items": [{"id": str(e.id), "key": e.key, "kind": e.kind, "unhandled": e.id in undone,
                       **(stood(e, events[e.id]) if e.kind == "decree" else {"text": e.key}),
                       **({"petitions": prior.matters[ruled["detail"]["matter_id"]].answered_petitions()}
                          if (ruled := events.get(e.id, {}).get("ruled")) else {}),
                       "landed": results.get(e.id, [])} for e in entities],
            "linked": linked,
        })
        result = await watch.run(lambda: invoke(
            self.agent, inputs, deps=replace(deps, watch=watch), model=self.model()))
        self.court.log.info("model output: %s", result.output)
        notes = [(FactView(entity_id=e.entity_id, kind="desk", emperor_words="", detail={
            "section": "echo", "line": e.line, "title": e.title, "detail": e.detail, "audience": e.known,
            "text": e.line + e.detail, "folded": list(map(str, e.folded)), "date": date,
        }), None) for e in result.output.echoes]
        self.court.record(notes[0][0].entity_id, [], related=notes)


@Echoes.agent.output_validator
def coverage(ctx: RunContext[Answers], output: EchoBatch) -> EchoBatch:
    ids = [item for echo in output.echoes for item in (echo.entity_id, *echo.folded)]
    if Counter(ids) != Counter(ctx.deps.ids):
        fail("echoes", list(map(str, ids)), list(map(str, ctx.deps.ids)), "各件恰好一次，合写的列入 folded。")
    return output
