"""One writer for the month's news: the answers to every open item, then the world beyond the emperor's orders."""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from pydantic import Field
from pydantic_ai import Agent, PromptedOutput, RunContext
from pydantic_ai.models import Model

from ming.middle.calendar import previous_month
from ming.middle.concepts import FISCAL_SUBSTRATE
from ming.middle.court import Court
from ming.middle.declaration import StrictModel
from ming.middle.invoke import ask
from ming.middle.records import Materials, read_records
from ming.middle.rules import fail
from ming.middle.translate import answer_format
from ming.middle.view import FactView
from ming.middle.watch import Watch
from ming.month_steps.bench import FIGURES, UNDERWAY, WORDS, Known, Line
from ming.month_steps.desk import Desk
from ming.month_steps.materials import TITLES, desk_day, encode_inputs, linked_state, recent_months
from ming.month_steps.petitions import stood


class Echo(StrictModel):
    entity_id: UUID
    folded: list[UUID] = Field(default_factory=list[UUID])
    title: str
    line: Line
    known: Known
    detail: str


class News(StrictModel):
    line: Line
    known: Known
    priority: Literal["头条", "大事", "琐事"] = "大事"


class WorldBrief(StrictModel):
    echoes: list[Echo]
    world: list[News]
    waiting: Line
    waiting_people: list[str] = Field(default_factory=list)
    whisper: str = ""


@dataclass
class Answers(Materials):
    ids: set[UUID]


class World:
    agent = Agent(
        name="world", deps_type=Answers, output_type=PromptedOutput(WorldBrief, template=False), retries=1, tools=[read_records],
        instructions=[f"""一次写完本月呈皇帝的两部分：先写 echoes（旨意回音），再接着写 world（天下事）。
echoes 把本月 items 逐件回禀皇帝。合写须是同案，且发生在同一地或属于同一事项。合写时以一件为 entity_id，其余合写件列入 folded。凡 folded 非空，title、line、detail 各自都须涵盖全部合写事项，不得只以其中一件为题、正文却只写另一件。每件 id 在 entity_id 或 folded 恰好出现一次。title 简明点出皇帝实际裁定，同案一疏已批、他疏留中时标题只写实裁。凡发回改票，只报已发回内阁改票，标题、简报和详情均不得臆造或预告改拟内容。未确认案头已有对应请裁件，不得虚构或预告「另疏请旨」「另请」等后续奏请。各库现银以结算后的 fiscal_pressure.treasury_wan（万两）为准，勿沿用月内早先的余额。具名简报 line 和详情 detail 说清成败、受阻与后患。只写本月实况，驳而未颁、unhandled 未办的照实回报。御批文字以皇帝实际裁定为准；举主、署名与原请立场逐疏核对 petitions 的 signer 和 text，原疏署名人只是具疏者，其原请可能与御批相反，切勿将皇帝否决或另行裁定之旨写成「依某某所请」。据各件的 landed 回报，taels 与 region.fund_transfer 均以 paid 实付、received 实收为准（两），勿把 asked 原拟当实拨。未足照 limit_reason 说明出款余额不足（balance）或仅需补清所欠（obligation）。
world 写皇帝未过问的天下事，由该管的人具名简报，不越过 on_desk 代裁。着重报本月新进展，前月旧况未变的不复述。京中例报须由在京者具名，不得署 location 不在京师的外官。
各件之外的奏报与实变在输入顶层的 landed，据此区分奏报（reported）与实变（changed）。对照 fiscal_pressure.last_month_payments_wan，只报饷情新变与切身后果，军饷未变勿逐月复抄应发、实发、欠发三数，paid_wan > 0 不称全月未发。官俸久欠，着重报已见的部务稽迟、科道封驳、挂冠请辞。对照 fiscal_pressure.provincial_fiscal 的省库余银 store_wan、外官欠俸 salary_arrears_wan、宗禄积欠 stipend_arrears_wan与中饱 embezzled_wan。晋藩、周藩索禄，官肥库空，江南存留丰而边省竭，有要紧变化才入天下事，报事不抄月账。
句首要有变化。只据公开实况。按消息轻重标 priority，分头条、大事、琐事。头条优先本月最轰动、动摇朝纲或关乎存亡的剧变，常规空缺及未变旧事勿占头条。
王承恩在御案旁替皇爷留心奏疏背后未明说的实情。previous_whispers 是近月说过的私话。确能帮皇爷看清症结或知道该问谁时才贴耳低语，否则 whisper 填空串。
waiting 用内侍口吻禀明谁在殿外求见、为什么。输入 waiting_people 是已抵京候见者，另有求见者从 in_capital 中选。输出 waiting_people 列出实际候见者的账本正名，无人则交空名单。
两部分都只报截至 today 已传至京师的消息。缺材料直接用 read_records 查。
{FISCAL_SUBSTRATE}
{TITLES}{WORDS}{FIGURES}{UNDERWAY}""", answer_format(WorldBrief)],
    )

    def __init__(self, court: Court, model: Callable[[], Model]) -> None:
        self.court, self.model = court, model

    async def run(self, desk: Desk, prior: Desk, announce: Callable[[], None], watch: Watch) -> None:
        if desk.section("waiting"):
            return
        ids = [f.entity_id for f in desk.facts["worked"] if not f.detail["secret"]]
        output = await ask(self.agent, encode_inputs(self.court, {
            "today": desk_day(desk.date), "since": desk_day(prior.date), "date": {k: desk.date[k] for k in ("year", "month")},
            **self.answered(ids, desk, prior), **self.beyond(desk),
        }), Answers(self.court, "open", set(ids)), self.model(), watch)
        notes = [(FactView(entity_id=e.entity_id, kind="desk", emperor_words="", detail={
            "section": "echo", "line": e.line, "title": e.title, "detail": e.detail, "audience": e.known,
            "text": e.line + e.detail, "folded": list(map(str, e.folded)), "date": desk.date,
        }), None) for e in output.echoes]
        rows: list[dict[str, Any]] = [
            *({"section": "world", "line": news.line, "priority": news.priority, "audience": news.known} for news in output.world),
            {"section": "waiting", "line": output.waiting, "waiting_people": output.waiting_people},
        ]
        if whisper := output.whisper.strip():
            rows.append({"section": "whisper", "line": whisper, "audience": "personal"})
        self.court.record(("calendar", "world"), [("desk", {**row, "text": row["line"], "date": desk.date}) for row in rows], related=notes)
        announce()

    def answered(self, ids: list[UUID], desk: Desk, prior: Desk) -> dict[str, Any]:
        """The items to answer, each with what came of it."""
        entities = self.court.read.entities("open", ids=ids)
        events = self.court.read.decree_events(ids, prior.date)
        results = self.court.read.open_results(ids, desk.date)
        undone = {f.entity_id for f in desk.facts["worked"] if f.detail.get("unhandled")}
        return {
            "items": [{"id": str(e.id), "key": e.key, "kind": e.kind, "unhandled": e.id in undone,
                       **(stood(e, events[e.id]) if e.kind == "decree" else {"text": e.key}),
                       **({"petitions": prior.matters[ruled["detail"]["matter_id"]].answered_petitions()}
                          if (ruled := events.get(e.id, {}).get("ruled")) else {}),
                       "landed": results.get(e.id, [])} for e in entities],
            "linked": linked_state(
                self.court, (key for found in self.court.read.links(entities).values() for key in found), desk.date, "open",
                landed={(str(item), row["event"]) for item, rows in results.items() for row in rows},
            ),
        }

    def beyond(self, desk: Desk) -> dict[str, Any]:
        """What the month brought besides those items."""
        activity = [f.entity_id for f in desk.facts["world_activity"] if not f.detail.get("secret")]
        landed = [row for rows in self.court.read.open_results(activity, desk.date).values() for row in rows]
        landed.extend({"event": f.kind, "text": f.detail["text"]}
                      for f in self.court.read.facts("open", kind="reported", date=desk.date)
                      if f.detail.get("text") and f.detail.get("section") != "rumour")
        people = self.court.read.capital_people()
        return {
            "on_desk": [{"id": m.id, "title": m.title} for m in desk.matters.values() if not m.secret],
            "landed": landed,
            "arrivals": self.court.read.arrivals("open", desk.date), "in_capital": list(people),
            "fiscal_pressure": self.court.read.arrears_summary(desk.date, "open"),
            "waiting_people": [name for name, (_, queued) in people.items() if queued],
            "previous_whispers": [f.detail["line"] for month in recent_months(previous_month(desk.date))
                                  for f in self.court.read.facts("audit", kind="desk", date=month, detail={"section": "whisper"})],
        }


@World.agent.output_validator
def coverage(ctx: RunContext[Answers], output: WorldBrief) -> WorldBrief:
    ids = [item for echo in output.echoes for item in (echo.entity_id, *echo.folded)]
    if Counter(ids) != Counter(ctx.deps.ids):
        fail("echoes", list(map(str, ids)), list(map(str, ctx.deps.ids)), "各件恰好一次，合写的列入 folded。")
    return output
