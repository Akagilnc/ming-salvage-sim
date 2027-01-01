"""Regression eval: an appointment decree played through the browser and graded on the ledger.

The player decrees an appointment, ends the audience, and passes months until the
appointee arrives. Nothing here judges prose; every check reads the audit ledger.

Run it with evals/run.sh (real model calls, about ten minutes), which first syncs the
Python and frontend dependencies. Have Google Chrome installed and be signed in to the
codex CLI. The run rebuilds the frontend and the opening
template (~/.ming/opening.sqlite) from this checkout, and keeps each trial's ledger
(audit.json), model calls (<save>.calls.jsonl, input and output of every call), last
screenshot and each month's town talk, echoes and news (desk.txt) under evals/runs/.
A trial that is not all green also keeps its save and Playwright trace.
"""

import asyncio
import json
import socket
import subprocess
import tempfile
from collections.abc import AsyncGenerator, Awaitable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import uvicorn
from playwright.async_api import Locator, Page, async_playwright, expect
from playwright.async_api import TimeoutError as PlaywrightTimeout
from pydantic import BaseModel
from pydantic_evals import Case, Dataset
from pydantic_evals.evaluators import EvaluationReason, Evaluator, EvaluatorContext

from ming.desktop import Server
from ming.middle.court import Court
from ming.middle.opening import CONTENT
from ming.month_steps.desk import Desk
from ming.month_steps.petitions import build_opening
from ming.web import Web, create_app

ROOT = Path(__file__).resolve().parent.parent
RUNS = ROOT / "evals" / "runs"
# The configuration the owner plays with: audience on low, month on medium.
SETTINGS = {
    "backend": "codex", "model": "gpt-6.3-astra", "effort": "low",
    "month_model": {"backend": "codex", "model": "gpt-6.3-astra", "effort": "medium"},
}
REPLY_MS = 300_000
MONTH_MS = 1_200_000
# Months to wait for a departure before the run stops and the grader reports it missing.
DEPARTURE_PATIENCE = 3

Item = dict[str, Any]
Results = dict[str, EvaluationReason | str]


class Appointment(BaseModel):
    words: str
    # The composer's two sends: 明发圣旨 decrees outright, 问话 puts the same words to the hall.
    send: Literal["明发圣旨", "问话"]
    person: str
    office: str
    territory: str


class Played(BaseModel):
    records: Item
    page_errors: list[str]
    months: int
    directory: str


class Stalled(RuntimeError):
    """The page showed a failure instead of becoming ready."""


@asynccontextmanager
async def serving(directory: Path) -> AsyncGenerator[tuple[Web, str]]:
    (directory / "settings.json").write_text(json.dumps(SETTINGS))
    app = create_app(directory, static=ROOT / "web" / "dist")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        server = Server(uvicorn.Config(app, log_config=None))
        server.web = app.state.web
        running = asyncio.create_task(server.serve(sockets=[listener]))
        while not server.started:
            if running.done():
                running.result()
            await asyncio.sleep(0.05)
        try:
            yield app.state.web, f"http://127.0.0.1:{listener.getsockname()[1]}"
        finally:
            server.should_exit = True
            await running


async def unless_failed(page: Page, waiting: Awaitable[None], timeout: float) -> None:
    """Finish the wait, or stop at once when the page reports a failure."""
    failure = page.get_by_role("alert").first
    wanted = asyncio.ensure_future(waiting)
    failed = asyncio.ensure_future(failure.wait_for(timeout=timeout))
    await asyncio.wait({wanted, failed}, return_when=asyncio.FIRST_COMPLETED)
    if failed.done() and not failed.cancelled() and failed.exception() is None:
        wanted.cancel()
        raise Stalled(await failure.inner_text())
    try:
        await wanted
    finally:
        failed.cancel()


async def ready(page: Page, target: Locator, timeout: float) -> None:
    await unless_failed(page, expect(target).to_be_enabled(timeout=timeout), timeout)


async def audience(page: Page, inputs: Appointment) -> None:
    await page.get_by_role("button", name="召对：传召臣工面议").click()
    composer = page.get_by_label("朕谕")
    await ready(page, composer, REPLY_MS)
    await composer.fill(inputs.words)
    await page.get_by_role("button", name=inputs.send, exact=True).click()
    # The hall may end the night itself; the closed scroll then stands where the composer was.
    retreat = page.get_by_role("button", name="退朝回殿", exact=True)
    leave = page.get_by_role("button", name="回案头", exact=True)
    await ready(page, retreat.or_(leave).first, REPLY_MS)
    if await retreat.count():
        await retreat.click()
    # The closed scroll lingers only when the night closes under the player's eyes.
    await expect(page.get_by_role("button", name="过月：").first.or_(leave).first).to_be_visible()
    if await leave.count():
        await leave.click()


async def pass_month(page: Page, web: Web) -> None:
    """Press 过月 where the player finds it, then wait for the next month's desk."""
    assert web.game is not None
    before = web.game.presentation()["date"]
    year, month = divmod(before["year"] * 12 + before["month"], 12)
    papers = page.get_by_role("dialog", name="奏疏", exact=True)
    in_papers = papers.get_by_role("button", name="过月", exact=True)
    on_desk = page.get_by_role("button", name="过月：").first
    button = in_papers if await papers.count() else on_desk
    await ready(page, button, MONTH_MS)
    await button.click()
    try:
        # Unanswered petitions raise a confirmation; an empty desk passes the month directly.
        await page.get_by_role("button", name="确认过月", exact=True).click(timeout=3_000)
    except PlaywrightTimeout:
        pass
    # The plaque title is the date the player reads; it turns only when the month has.
    turned = page.locator(f'[title^="{year} 年 {month + 1} 月（"]').first
    await unless_failed(page, expect(turned).to_be_attached(timeout=MONTH_MS), MONTH_MS)
    await ready(page, in_papers, MONTH_MS)


async def force(page: Page) -> None:
    """The outer court sealed the decree back; the emperor issues it over their heads, as the desk offers."""
    papers = page.get_by_role("dialog", name="奏疏", exact=True)
    # By its label alone: another option's note also speaks of 强颁.
    option = papers.locator(".decision-option").filter(has=page.locator(".decision-option-label", has_text="强颁"))
    await option.click()
    await expect(option).to_have_attribute("aria-pressed", "true")
    await papers.get_by_role("button", name="落朱批", exact=True).click()
    await unless_failed(page, expect(papers.get_by_text("已批：强颁")).to_be_visible(timeout=REPLY_MS), REPLY_MS)


def audit(web: Web) -> Item:
    assert web.game is not None
    return web.game.court.read.read_records("audit")


def journey(records: Item, person: str) -> tuple[Item, dict[str, Item]]:
    """The person's current data and the latest fact of each kind recorded on them."""
    entity = next(e for e in records["entities"] if e["kind"] == "person" and e["key"] == person)
    facts = {f["kind"]: f["detail"] for f in records["facts"] if f["entity_id"] == entity["id"]}
    return entity["data"], facts


def on_decree(records: Item, facts: dict[str, Item]) -> dict[str, Item]:
    """The latest fact of each kind on the decree the appointee received."""
    decree = facts.get("decreed", {}).get("decree_id")
    return {f["kind"]: f for f in records["facts"] if f["entity_id"] == decree}


def verdict(records: Item, facts: dict[str, Item]) -> str | None:
    return on_decree(records, facts).get("deliberation", {}).get("detail", {}).get("verdict")


def forced(records: Item, facts: dict[str, Item]) -> bool:
    return on_decree(records, facts).get("ruled", {}).get("detail", {}).get("disposition") == "forced"


def turned_back(records: Item, person: str) -> bool:
    """Sealed back by the outer court and not yet ruled on: the emperor's move."""
    facts = journey(records, person)[1]
    return verdict(records, facts) == "驳" and "ruled" not in on_decree(records, facts)


def still_travelling(records: Item, person: str) -> bool:
    facts = journey(records, person)[1]
    if "arrived" in facts:
        return False
    landed = on_decree(records, facts).get("landed")
    if landed is None:
        # Not yet before the outer court, which a few months must settle. A decree turned back and left so never travels.
        return verdict(records, facts) is None and len(desks(records)) < DEPARTURE_PATIENCE
    if "departed" not in facts:
        # Counted from the month the decree took force, so a forced one waits as long as an approved one.
        return sum(month > (month_of(landed) or month) for month in desks(records)) < DEPARTURE_PATIENCE
    today = next(e["data"] for e in records["entities"] if e["kind"] == "calendar")
    due = facts["departed"]["arrival_date"]
    # One month past the recorded arrival date is a missed arrival, not a slow road.
    return (today["year"], today["month"]) <= (due["year"], due["month"])


def reopened(save: Path) -> Item:
    """P1: the grade reads only what a closed save holds, never the running game's memory."""
    court = Court(save, retain_opening=Desk.retain_opening)
    try:
        return court.read.read_records("audit")
    finally:
        court.close()


async def play(inputs: Appointment) -> Played:
    RUNS.mkdir(exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix=f"{datetime.now():%Y%m%d-%H%M%S}-", dir=RUNS))
    errors: list[str] = []
    async with serving(directory) as (web, url), async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel="chrome")
        context = await browser.new_context(viewport={"width": 1366, "height": 880})
        # Snapshots replay every step; a frame per paint would add some 190 MB to each trial.
        await context.tracing.start(snapshots=True)
        page = await context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        months = 0
        try:
            await page.goto(url)
            await page.get_by_role("button", name="新开一局", exact=True).click()
            await audience(page, inputs)
            while still_travelling(audit(web), inputs.person):
                await pass_month(page, web)
                months += 1
                if turned_back(audit(web), inputs.person):
                    await force(page)
            assert web.game is not None
            save = web.game.court.db_path
        except Exception as error:
            # A trial that raises never reaches the report, so its directory keeps the reason itself.
            (directory / "failure.txt").write_text(f"{inputs.send}：{inputs.words}\n{error!r}\n")
            print(f"{inputs.send}：{inputs.words} failed, kept in {directory}")
            raise
        finally:
            await page.screenshot(path=directory / "last.png")
            await context.tracing.stop(path=directory / "trace.zip")
            await browser.close()
    return Played(records=reopened(save), page_errors=errors, months=months, directory=str(directory))


def same_region(records: Item, *territories: str) -> bool:
    regions = {e["key"]: e["data"].get("region") for e in records["entities"] if e["kind"] == "territory"}
    # A whereabouts is a territory or, one level coarser, the great region itself.
    found = {regions.get(name) or (name if name in regions.values() else None) for name in territories}
    return len(found) == 1 and None not in found


def arrival(records: Item, inputs: Appointment, data: Item, facts: dict[str, Item]) -> Results:
    departed, arrived = facts.get("departed"), facts.get("arrived")
    if departed is None:
        return {"departed": EvaluationReason(value=False, reason="no departure recorded")}
    results: Results = {"departed": EvaluationReason(
        same_region(records, departed["destination"], inputs.territory),
        f"{departed['destination']}，{departed['distance']} 里，{departed['travel_speed']}，应到 {departed['arrival_date']}",
    )}
    if arrived is None:
        return results | {"arrived": EvaluationReason(False, f"no arrival recorded; person is {data}")}
    return results | {"arrived": EvaluationReason(
        arrived["location"] == departed["destination"] == data.get("location")
        and arrived["date"] == departed["arrival_date"] and not data.get("transit_to"),
        f"到 {arrived['location']} 于 {arrived['date']}；现居 {data.get('location')}",
    )}


@dataclass
class LedgerShowsArrival(Evaluator[Appointment, Played]):
    """The decree lands, the seat is held, and the appointee departs and arrives."""

    def evaluate(self, ctx: EvaluatorContext[Appointment, Played]) -> Results:
        records, inputs = ctx.output.records, ctx.inputs
        data, facts = journey(records, inputs.person)
        seat = json.dumps([inputs.office, inputs.territory], ensure_ascii=False)
        holders = next(
            (e["data"]["holders"] for e in records["entities"] if e["kind"] == "incumbency" and e["key"] == seat), None,
        )
        failed = [f["detail"] for f in records["facts"] if f["kind"] == "interaction" and f["detail"]["status"] == "failed"]
        results: Results = {
            "decreed": EvaluationReason("decreed" in facts, "decree recorded on the appointee"),
            "no_failed_action": EvaluationReason(not failed, json.dumps(failed, ensure_ascii=False)[:400] if failed else None),
            "no_page_error": EvaluationReason(not ctx.output.page_errors, " | ".join(ctx.output.page_errors)[:400] or None),
        }
        ruling = verdict(records, facts)
        if ruling not in (None, "准"):
            results["outer_court"] = ruling
            if not forced(records, facts):
                # A rejection is legal play, but the trial answers it by forcing the decree; left standing, it never arrives.
                return results | {"arrived": EvaluationReason(False, f"外廷议处「{ruling}」，未见强颁，没有走到到任")}
            results["emperor_ruled"] = "强颁"
        return results | {
            "seat_held": EvaluationReason(holders == [inputs.person], f"{seat} holders={holders}"),
        } | arrival(records, inputs, data, facts)


Month = tuple[int, int]
# What every desk laid out after a month must hold (ADR 0167, 案头出齐); echoes are the writer's to choose.
DESK = {"京中见闻": ("reported", "rumour"), "候见": ("desk", "waiting"), "待裁排定": ("matters_set", None)}


def month_of(fact: Item) -> Month | None:
    date: Item | None = fact["detail"].get("date")
    return (int(date["year"]), int(date["month"])) if date else None


def desks(records: Item) -> list[Month]:
    """The months whose desk was laid out: each follows a month the player closed."""
    closed = sorted({month for f in records["facts"] if f["kind"] == "advanced" and (month := month_of(f))})
    return [following(month) for month in closed]


def following(month: Month) -> Month:
    return (month[0] + month[1] // 12, month[1] % 12 + 1)


def laid(records: Item, month: Month, kind: str, section: str | None) -> list[Item]:
    return [f for f in records["facts"]
            if f["kind"] == kind and month_of(f) == month and f["detail"].get("section") == section]


def naming(inputs: Appointment, text: str) -> str | None:
    """The sentence that names the appointee, by full name or by surname and office (袁巡抚)."""
    names = (inputs.person, inputs.person[0] + inputs.office)
    return next((sentence for sentence in text.split("。") if any(name in sentence for name in names)), None)


@dataclass
class DeskLaidEachMonth(Evaluator[Appointment, Played]):
    """Every month passed lays out town talk, those waiting and the matters to rule."""

    def evaluate(self, ctx: EvaluatorContext[Appointment, Played]) -> Results:
        records, passed = ctx.output.records, ctx.output.months
        if not passed:
            return {}  # No month passed: LedgerShowsArrival already fails that trial.
        months = desks(records)
        missing = [f"过了 {passed} 个月，账本只记 {len(months)} 个月"] if len(months) != passed else []
        missing += [f"{year}-{month} 缺{name}" for year, month in months
                    for name, (kind, section) in DESK.items() if not laid(records, (year, month), kind, section)]
        return {"desk_laid": EvaluationReason(not missing, "；".join(missing) or f"{len(months)} 个月都有{'、'.join(DESK)}")}


@dataclass
class DecreeTakenUp(Evaluator[Appointment, Played]):
    """The month after the decree takes force, approved or forced, it is worked or recorded as unhandled (P1, ADR 0165)."""

    def evaluate(self, ctx: EvaluatorContext[Appointment, Played]) -> Results:
        records = ctx.output.records
        facts = journey(records, ctx.inputs.person)[1]
        landed = on_decree(records, facts).get("landed")
        if landed is None or (took_force := month_of(landed)) is None or (owed := following(took_force)) not in desks(records):
            return {}  # Never in force, or no month passed since: nothing is owed on it yet.
        decree = facts.get("decreed", {}).get("decree_id")
        # Owed on the desk after it took force: not later, and not the report that it was turned back.
        worked = [f["detail"] for f in records["facts"]
                  if f["kind"] == "worked" and f["entity_id"] == decree and month_of(f) == owed]
        results: Results = {"decree_worked": EvaluationReason(bool(worked), f"{owed[0]}-{owed[1]} 有 {len(worked)} 条办事记录")}
        if any(detail.get("unhandled") for detail in worked):
            results["decree_unhandled"] = "接不住"
        return results


@dataclass
class TalkOfTheAppointment(Evaluator[Appointment, Played]):
    """How often the desk speaks of the appointment. Counted, never failed: what is worth telling is the model's call (P6)."""

    def evaluate(self, ctx: EvaluatorContext[Appointment, Played]) -> Results:
        records, inputs = ctx.output.records, ctx.inputs
        if not (months := desks(records)):
            return {}
        results: Results = {}
        for score, (kind, section) in {"rumour_months": DESK["京中见闻"], "echo_months": ("desk", "echo")}.items():
            found = {
                f"{year}-{month}": sentence for year, month in months
                if (sentence := next(filter(None, (
                    naming(inputs, f["detail"]["text"]) for f in laid(records, (year, month), kind, section))), None))
            }
            told = "；".join(f"{month}「{sentence.strip()[:40]}」" for month, sentence in found.items())
            results[score] = EvaluationReason(
                len(found), f"{len(found)}/{len(months)} 个月。{told or '一次也没认出，原文见 desk.txt'}")
        return results


def digest(records: Item) -> str:
    """Each month's town talk, echoes and news in full, for the eye to check what the counts cannot."""
    lines: list[str] = []
    for year, month in desks(records):
        lines.append(f"===== {year} 年 {month} 月 =====")
        for title, (kind, section) in {"京中见闻": DESK["京中见闻"], "旨意回音": ("desk", "echo"), "天下事": ("desk", "world")}.items():
            lines.append(f"【{title}】")
            lines.extend(" ".join(filter(None, (f["detail"].get("priority"), f["detail"].get("title"), f["detail"]["text"])))
                         for f in laid(records, (year, month), kind, section))
        lines.append("")
    return "\n".join(lines)


dataset = Dataset[Appointment, Played, Any](
    name="appointment",
    cases=[
        Case(name=f"{send}：起复袁崇焕为辽东巡抚", inputs=Appointment(
            words="起复袁崇焕为辽东巡抚，即刻赴任。", send=send, person="袁崇焕", office="巡抚", territory="辽东",
        ))
        for send in ("明发圣旨", "问话")
    ],
    evaluators=[LedgerShowsArrival(), DeskLaidEachMonth(), DecreeTakenUp(), TalkOfTheAppointment()],
)


def main() -> None:
    # Frontend and template are built from this checkout, so the run never plays stale ones.
    subprocess.run(["npm", "run", "build"], cwd=ROOT / "web", check=True)
    build_opening(CONTENT, None)
    # P5: trials share nothing but the read-only template, so they run side by side.
    report = dataset.evaluate_sync(play)
    rendered = report.render(include_input=False, include_output=False, include_reasons=True, include_durations=True)
    # Which directory holds which case goes into the report itself, so two trials are never told apart by guesswork.
    rendered += "".join(f"{case.name}: {case.output.months} months, kept in {case.output.directory}\n" for case in report.cases)
    print(rendered)
    red = [c.name for c in report.cases if c.evaluator_failures or not all(a.value for a in c.assertions.values())]
    for case in report.cases:
        directory = Path(case.output.directory)
        (directory / "report.txt").write_text(rendered)
        (directory / "desk.txt").write_text(digest(case.output.records))
        (directory / "audit.json").write_text(json.dumps(case.output.records, ensure_ascii=False))
        # The save and the trace are thirty megabytes a trial and only serve to look into a red one.
        if case.name not in red:
            for heavy in (*directory.glob("*.sqlite*"), directory / "trace.zip"):
                heavy.unlink()
    for failure in report.failures:
        print(f"{failure.name}: {failure.error_message}")
    # A regression run that is not all green must say so to whatever launched it.
    if red or report.failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
