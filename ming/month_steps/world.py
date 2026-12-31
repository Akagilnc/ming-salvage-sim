"""A read-only brief of the world beyond the emperor's orders."""

from collections.abc import Callable
from typing import Any, Literal

from pydantic import Field
from pydantic_ai import Agent, PromptedOutput
from pydantic_ai.models import Model

from ming.middle.calendar import previous_month
from ming.middle.court import Court
from ming.middle.declaration import StrictModel
from ming.middle.invoke import ask
from ming.middle.records import Materials, read_records
from ming.middle.watch import Watch
from ming.month_steps.bench import FIGURES, WORDS, Known, Line
from ming.month_steps.desk import Desk
from ming.month_steps.materials import TITLES, desk_day, encode_inputs, recent_months


class News(StrictModel):
    line: Line
    known: Known
    priority: Literal["头条", "大事", "琐事"] = "大事"


class WorldBrief(StrictModel):
    world: list[News]
    waiting: Line
    waiting_people: list[str] = Field(default_factory=list)
    whisper: str = ""


class World:
    agent = Agent(
        name="world", deps_type=Materials, output_type=PromptedOutput(WorldBrief), retries=1, tools=[read_records],
        instructions="""皇帝未过问的天下事，由该管的人具名简报，不重报回音，不越过 on_desk 代裁。着重报本月新进展，前月旧况未变的不复述。只报截至 today 已传至京师的消息，不得先泄远事再附「约月底、下月初抵京」。京中例报须由在京者具名，不得署 location 不在京师的外官。
据 landed 区分奏报（reported）与实变（changed），钱粮以 paid 实付、received 实收为准，limit_reason 为不足之因。对照 fiscal_pressure.last_month_payments_wan，只报饷情新变与切身后果，军饷未变勿逐月复抄应发、实发、欠发三数，paid_wan > 0 不称全月未发。官俸久欠，着重报已见的部务稽迟、科道封驳、挂冠请辞。对照 fiscal_pressure.provincial_fiscal 的省库余银 store_wan、外官欠俸 salary_arrears_wan、宗禄积欠 stipend_arrears_wan、火耗羡余 meltage_pool_wan 与中饱黑账 embezzlement_pool_wan。晋藩、周藩索禄，官肥库空，江南存留丰而边省竭，有要紧变化才入天下事，报事不抄月账。
句首要有变化，不逐条套用「某官报：」。只据公开实况，缺的用 read_records 查。按消息轻重标 priority，分头条、大事、琐事。头条优先本月最轰动、动摇朝纲或关乎存亡的剧变，如重大强颁、奇荒、兵变、中枢瘫痪，常规空缺及未变旧事勿占头条。
王承恩在御案旁替皇爷留心奏疏背后未明说的实情。previous_whispers 是近月说过的私话。确能帮皇爷看清症结或知道该问谁时才贴耳低语，否则 whisper 填空串。
waiting 用内侍口吻禀明谁在殿外求见、为什么。输入 waiting_people 是已抵京候见者，另有求见者从 in_capital 中选。输出 waiting_people 列出实际候见者的账本正名，无人则交空名单。""" + TITLES + WORDS + FIGURES,
    )

    def __init__(self, court: Court, model: Callable[[], Model]) -> None:
        self.court, self.model = court, model

    async def run(self, desk: Desk, announce: Callable[[], None], watch: Watch) -> None:
        if desk.section("waiting"):
            return
        deps = Materials(self.court, "open")
        ids = [f.entity_id for kind in ("worked", "world_activity") for f in desk.facts[kind] if not f.detail.get("secret")]
        results = self.court.read.open_results(ids, desk.date)
        landed = [row for rows in results.values() for row in rows]
        landed.extend({"event": f.kind, "text": f.detail["text"]}
                      for f in self.court.read.facts("open", kind="reported", date=desk.date)
                      if f.detail.get("text") and f.detail.get("section") != "rumour")
        people = self.court.read.capital_people()
        output = await ask(self.agent, encode_inputs(self.court, {
            "today": desk_day(desk.date), "on_desk": [{"id": m.id, "title": m.title} for m in desk.matters.values() if not m.secret],
            "landed": landed,
            "arrivals": self.court.read.arrivals("open", desk.date), "in_capital": list(people),
            "fiscal_pressure": self.court.read.arrears_summary(desk.date, "open"),
            "waiting_people": [name for name, (_, queued) in people.items() if queued],
            "previous_whispers": [f.detail["line"] for month in recent_months(previous_month(desk.date))
                                  for f in self.court.read.facts("audit", kind="desk", date=month, detail={"section": "whisper"})],
        }), deps, self.model(), watch)
        rows: list[dict[str, Any]] = [
            *({"section": "world", "line": news.line, "priority": news.priority, "audience": news.known} for news in output.world),
            {"section": "waiting", "line": output.waiting, "waiting_people": output.waiting_people},
        ]
        if whisper := output.whisper.strip():
            rows.append({"section": "whisper", "line": whisper, "audience": "personal"})
        self.court.record(("calendar", "world"), [("desk", {**row, "text": row["line"], "date": desk.date}) for row in rows])
        announce()
