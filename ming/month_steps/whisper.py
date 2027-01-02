"""What the attendant at the emperor's elbow murmurs, from what the page shows and what he himself may know."""

from collections.abc import Callable
from typing import Any

from pydantic_ai import Agent, PromptedOutput
from pydantic_ai.models import Model

from ming.middle.calendar import previous_month
from ming.middle.court import Court
from ming.middle.declaration import StrictModel, Unhandled
from ming.middle.invoke import ask
from ming.middle.night import INITIAL_HALL
from ming.middle.records import Materials, read_records
from ming.middle.view import Officials
from ming.middle.watch import Watch
from ming.month_steps.bench import UNDERWAY
from ming.month_steps.desk import Desk
from ming.month_steps.materials import TITLES, desk_day, prompt, recent_months


class Murmur(StrictModel):
    whisper: str = ""


class Whisper:
    agent = Agent(
        name="whisper", output_type=PromptedOutput(Murmur), deps_type=Materials, tools=[read_records], retries=1,
        instructions=f"""你演王承恩，在御案旁替皇爷留心奏疏背后未明说的实情。今天是 today。context.on_desk 是案头待裁的题目，papers 是已呈上的奏疏、回音、天下事与见闻，treasury 是各库存银（两），books 是上月各库收支与欠发（万两），short_last_month 是上月没发足的各镇年例等项（万两），army_arrears 是各军积欠，debt_taels 是各库欠他库的银（两），official_salary_arrears 是官俸总欠，fiscal_cuts 是已裁减的开支，previous_whispers 是近月说过的私话。缺材料用 read_records 查。确能帮皇爷看清症结或知道该问谁时才贴耳低语，否则 whisper 填空串。
{TITLES}{UNDERWAY}""",
    )

    def __init__(self, court: Court, model: Callable[[], Model]) -> None:
        self.court, self.model = court, model
        self.asked: dict[str, Any] | None = None

    def inputs(self, desk: Desk, identity: Officials) -> dict[str, Any]:
        read = self.court.read
        pressure = read.arrears_summary(desk.date, "open")
        return {**prompt(self.court, identity, {
            "on_desk": [m.title for m in desk.matters.values() if not m.secret],
            "papers": [f.detail["text"] for f in read.facts(identity, kind=("petition", "desk", "reported"), date=desk.date)],
            # The emperor's own treasury page.
            "treasury": read.treasury(live=True), "books": read.treasury_breakdown(),
            # The books already give the armies' pay; set beside this row, they would tell what the road lost.
            "short_last_month": {k: v for k, v in pressure["last_month_payments_wan"].items() if k != "军饷"},
            "debt_taels": {a.key: debt for a in read.entities(identity, kind="account") if (debt := a.data.get("debt_taels"))},
            **{k: pressure[k] for k in ("army_arrears", "official_salary_arrears", "fiscal_cuts") if k in pressure},
            "previous_whispers": [f.detail["line"] for month in recent_months(previous_month(desk.date))
                                  for f in read.facts("audit", kind="desk", date=month, detail={"section": "whisper"})],
        }, date=desk.date), "today": desk_day(desk.date)}

    async def run(self, desk: Desk, written: Callable[[], None], watch: Watch) -> None:
        if desk.date == self.asked or desk.section("whisper") or self.court.read.has_facts(None, "unhandled", date=desk.date, detail={"section": "whisper"}):
            return
        self.asked, identity = desk.date, Officials(people=list(INITIAL_HALL))
        try:
            output = await ask(self.agent, self.inputs(desk, identity), Materials(self.court, identity), self.model(), watch)
        except Exception as error:
            # The month goes on without his word; the ledger keeps that it was missed (ADR 0165).
            self.court.log.exception("whisper")
            failure, missed = Unhandled(model_text="", failure_point=repr(error)), {"section": "whisper", "date": desk.date}
            self.court.record(("calendar", "world"), [
                ("refused", {"result": failure.model_dump(), **missed}), ("unhandled", missed)])
            return
        if line := output.whisper.strip():
            self.court.record(("calendar", "world"), [("desk", {
                "section": "whisper", "line": line, "text": line, "audience": "personal", "date": desk.date})])
            written()
