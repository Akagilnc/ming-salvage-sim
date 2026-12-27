"""Open answers cover exactly the unanswered items of one finished front."""

from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from pydantic import Field
from pydantic_ai import Agent, PromptedOutput, RunContext
from pydantic_ai.models import Model

from ming.middle.calendar import previous_month
from ming.middle.court import Court
from ming.middle.declaration import StrictModel
from ming.middle.invoke import ask
from ming.middle.outcome import figures
from ming.middle.records import Materials, read_records
from ming.middle.rules import fail
from ming.middle.view import FactView
from ming.middle.watch import Watch
from ming.month_steps.agenda import History
from ming.month_steps.bench import FIGURES, UNDERWAY, WORDS, Known, Line
from ming.month_steps.desk import Desk
from ming.month_steps.materials import came_of, desk_day, linked_state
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
        instructions=f"""把本线 items 里已经办完的事按脉络归并回禀皇帝。每件 id 在 entity_id 或 folded 恰好出现一次。写完整题目 title、具名简报 line 和详情 detail，说清成败、受阻与后患。只写本月实况，驳而未颁的照实回报。landed 为实账，asked 原拟、paid 实付、received 实收、limit_reason 不足之因；需查用 read_records。{WORDS}{FIGURES}{UNDERWAY}""",
    )

    def __init__(self, court: Court, model: Callable[[], Model]) -> None:
        self.court, self.model = court, model

    async def write(self, desk: Desk, ids: set[UUID], watch: Watch) -> None:
        date = desk.date
        closing = previous_month(date)
        entities = self.court.read.entities("open", ids=list(ids))
        events = self.court.read.decree_events(list(ids), ("ruled", "decreed", "deliberation"))
        results = landed(self.court, list(ids), date)
        links = self.court.read.links(entities)
        inputs = {
            "today": desk_day(date), "since": desk_day(closing),
            "items": [{"id": str(e.id), **stood(e, History(events[e.id]), closing), "landed": results.get(e.id, [])}
                      for e in entities],
            "linked": linked_state(self.court, (key for found in links.values() for key in found), date, "open"),
        }
        output = await ask(self.agent, inputs, Answers(self.court, "open", ids), self.model(), watch)
        notes = [(FactView(entity_id=e.entity_id, kind="desk", emperor_words="", detail={
            "section": "echo", "line": e.line, "title": e.title, "detail": e.detail, "audience": e.known,
            "text": e.line + e.detail, "folded": list(map(str, e.folded)), "date": date,
        }), None) for e in output.echoes]
        self.court.record(notes[0][0].entity_id, [], related=notes)


@Echoes.agent.output_validator
def coverage(ctx: RunContext[Answers], output: EchoBatch) -> EchoBatch:
    ids = [item for echo in output.echoes for item in (echo.entity_id, *echo.folded)]
    if Counter(ids) != Counter(ctx.deps.ids):
        fail("echoes", list(map(str, ids)), list(map(str, ctx.deps.ids)), "各件恰好一次，合写的列入 folded。")
    return output


def landed(court: Court, decrees: list[UUID], date: dict[str, Any]) -> dict[UUID, list[dict[str, Any]]]:
    facts = [(UUID(fact.detail["origin_ref"]), fact) for fact in came_of(
        court, "open", decrees, date, also=("departed", "appointed", "displaced", "handled", "completed", "monthly_payment"))]
    names = {e.id: (e.kind, e.key) for e in court.read.entities("open", ids=list({fact.entity_id for _, fact in facts}))}
    came: dict[UUID, list[dict[str, Any]]] = defaultdict(list)
    for decree, fact in facts:
        kind, key = names.get(fact.entity_id, ("", ""))
        if (said := figures(fact.kind, key, fact.detail)) is not None:
            row = {"kind": kind, "key": key, "event": fact.kind, "text": fact.detail.get("text"), **said,
                   "changes": {field: value for field, value in fact.detail.get("changes", {}).items() if field != "taels"}}
            came[decree].append({name: value for name, value in row.items() if value not in (None, "", {})})
    return came
