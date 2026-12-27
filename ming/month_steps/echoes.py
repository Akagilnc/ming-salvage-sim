"""Open answers cover exactly the unanswered items of one finished front."""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from pydantic import Field
from pydantic_ai import Agent, PromptedOutput, RunContext
from pydantic_ai.models import Model

from ming.middle.calendar import previous_month
from ming.middle.court import Court
from ming.middle.declaration import StrictModel
from ming.middle.invoke import invoke
from ming.middle.records import Asked, Materials, read_records
from ming.middle.rules import fail
from ming.middle.view import FactView
from ming.middle.watch import Watch
from ming.month_steps.agenda import History
from ming.month_steps.bench import FIGURES, UNDERWAY, WORDS, Known, Line
from ming.month_steps.desk import Desk
from ming.month_steps.materials import bounded, desk_day, linked_state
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
    date: dict[str, int]
    missing: dict[str, object]

    def query(self, asked: Asked) -> dict[str, object]:
        result = super().query(asked)
        kind, key, date, scope = asked
        if kind == "landed" and isinstance(key, str) and key in self.missing and date == self.date:
            position = scope.after.model_dump() if scope.after else None
            if position == self.missing[key] and ("landed" in result or "fragment" in result):
                if "next" in result:
                    self.missing[key] = result["next"]
                else:
                    del self.missing[key]
        return result


class Echoes:
    agent = Agent(
        name="echo", output_type=PromptedOutput(EchoBatch), deps_type=Answers, tools=[read_records], retries=1,
        instructions=f"""把本线 items 里已经办完的事按脉络归并回禀皇帝。每件 id 在 entity_id 或 folded 恰好出现一次。写完整题目 title、具名简报 line 和详情 detail，说清成败、受阻与后患。只写本月实况，驳而未颁、unhandled 未办的照实回报。landed 为实账，asked 原拟、paid 实付、received 实收、limit_reason 不足之因；omitted 的必须用 read_records(kind='landed',key=id,date=date) 查到末页再写。{WORDS}{FIGURES}{UNDERWAY}""",
    )

    def __init__(self, court: Court, model: Callable[[], Model]) -> None:
        self.court, self.model = court, model

    async def write(self, desk: Desk, ids: set[UUID], watch: Watch) -> None:
        date = desk.date
        closing = previous_month(date)
        entities = self.court.read.entities("open", ids=list(ids))
        events = self.court.read.decree_events(list(ids), ("ruled", "decreed", "deliberation"))
        results = self.court.read.open_results(list(ids), date)
        links = self.court.read.links(entities)
        undone = {f.entity_id for f in desk.facts["worked"] if f.detail.get("unhandled")}
        inputs = bounded({
            "today": desk_day(date), "since": desk_day(closing), "date": {k: date[k] for k in ("year", "month")},
            "items": [{"id": str(e.id), "key": e.key, "kind": e.kind, "unhandled": e.id in undone,
                       **(stood(e, History(events[e.id]), closing) if e.kind == "decree" else {"text": e.key}),
                       "landed": results.get(e.id, [])} for e in entities],
            "linked": linked_state(self.court, (key for found in links.values() for key in found), date, "open"),
        })
        result = await watch.run(lambda: invoke(self.agent, inputs, model=self.model(), deps=Answers(
            self.court, "open", ids, inputs["date"], {i["id"]: None for i in inputs["items"] if i.get("omitted")})))
        notes = [(FactView(entity_id=e.entity_id, kind="desk", emperor_words="", detail={
            "section": "echo", "line": e.line, "title": e.title, "detail": e.detail, "audience": e.known,
            "text": e.line + e.detail, "folded": list(map(str, e.folded)), "date": date,
        }), None) for e in result.output.echoes]
        self.court.record(notes[0][0].entity_id, [], related=notes)


@Echoes.agent.output_validator
def coverage(ctx: RunContext[Answers], output: EchoBatch) -> EchoBatch:
    if ctx.deps.missing:
        fail("landed", ctx.deps.missing, ctx.deps.date, "先按 id 用 read_records 查齐当月实账，续取至末页。")
    ids = [item for echo in output.echoes for item in (echo.entity_id, *echo.folded)]
    if Counter(ids) != Counter(ctx.deps.ids):
        fail("echoes", list(map(str, ids)), list(map(str, ctx.deps.ids)), "各件恰好一次，合写的列入 folded。")
    return output
