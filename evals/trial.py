"""What every eval played through the browser shares: serving the game, driving the page, keeping each trial.

The run rebuilds the frontend and the opening template (~/.ming/opening.sqlite) from this checkout, and
keeps each trial's ledger (audit.json), model calls (<save>.calls.jsonl, input and output of every call), last
screenshot and each month's town talk, echoes and news (desk.txt) under evals/runs/.
A trial that is not all green also keeps its save and Playwright trace.
"""

import asyncio
import json
import socket
import subprocess
import tempfile
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import uvicorn
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import ConsoleSpanExporter, SimpleSpanProcessor
from playwright.async_api import Locator, Page, async_playwright, expect
from playwright.async_api import TimeoutError as PlaywrightTimeout
from pydantic import BaseModel
from pydantic_ai import Agent, InstrumentationSettings
from pydantic_evals import Dataset
from pydantic_evals.evaluators import EvaluationReason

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

Item = dict[str, Any]
Results = dict[str, EvaluationReason | str]
Month = tuple[int, int]
# What every desk laid out after a month must hold (ADR 0167, 案头出齐); echoes are the writer's to choose.
DESK = {"京中见闻": ("reported", "rumour"), "候见": ("desk", "waiting"), "待裁排定": ("matters_set", None)}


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


async def audience(page: Page, *lines: tuple[str, str]) -> None:
    """Hold one audience, sending each (button, words) in turn: 明发圣旨 decrees outright, 问话 puts the words to the hall."""
    await page.get_by_role("button", name="召对：传召臣工面议").click()
    composer = page.get_by_label("朕谕")
    # The hall may end the night itself; the closed scroll then stands where the composer was.
    retreat = page.get_by_role("button", name="退朝回殿", exact=True)
    leave = page.get_by_role("button", name="回案头", exact=True)
    for send, words in lines:
        await ready(page, composer, REPLY_MS)
        await composer.fill(words)
        await page.get_by_role("button", name=send, exact=True).click()
        await ready(page, retreat.or_(leave).first, REPLY_MS)
    if await retreat.count():
        await retreat.click()
    # The closed scroll lingers only when the night closes under the player's eyes.
    await expect(page.get_by_role("button", name="过月：").first.or_(leave).first).to_be_visible()
    if await leave.count():
        await leave.click()


async def approve(page: Page, option_text: str) -> None:
    """Rule on the open petition that offers this option."""
    papers = page.get_by_role("dialog", name="奏疏", exact=True)
    # By its label alone: another option's note can speak of the same words.
    option = papers.locator(".decision-option").filter(has=page.locator(".decision-option-label", has_text=option_text))
    await option.click()
    await expect(option).to_have_attribute("aria-pressed", "true")
    await papers.get_by_role("button", name="落朱批", exact=True).click()
    ruled = papers.get_by_text("已批：").filter(has_text=option_text)
    await unless_failed(page, expect(ruled).to_be_visible(timeout=REPLY_MS), REPLY_MS)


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


def audit(web: Web) -> Item:
    assert web.game is not None
    return web.game.court.read.read_records("audit")


def reopened(save: Path) -> Item:
    """P1: the grade reads only what a closed save holds, never the running game's memory."""
    court = Court(save, retain_opening=Desk.retain_opening)
    try:
        return court.read.read_records("audit")
    finally:
        court.close()


@contextmanager
def rounds(directory: Path) -> Generator[None]:
    """Write every model round and tool call to rounds.jsonl: the calls file holds only a run's first request and last reply."""
    with (directory / "rounds.jsonl").open("w", encoding="utf-8") as file:
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter(
            out=file, formatter=lambda span: json.dumps(json.loads(span.to_json()), ensure_ascii=False) + "\n")))
        Agent.instrument_all(InstrumentationSettings(tracer_provider=provider))
        try:
            yield
        finally:
            Agent.instrument_all(False)
            provider.shutdown()


def jsonl(trial: Played, pattern: str) -> list[Item]:
    return [json.loads(line) for file in Path(trial.directory).glob(pattern) for line in file.read_text(encoding="utf-8").splitlines()]


async def played(label: str, script: Callable[[Page, Web], Awaitable[int]]) -> Played:
    """Open a new game, play the script, which returns the months it passed, and read the closed save."""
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
        try:
            await page.goto(url)
            await page.get_by_role("button", name="新开一局", exact=True).click()
            months = await script(page, web)
            assert web.game is not None
            save = web.game.court.db_path
        except Exception as error:
            # A trial that raises never reaches the report, so its directory keeps the reason itself.
            (directory / "failure.txt").write_text(f"{label}\n{error!r}\n")
            print(f"{label} failed, kept in {directory}")
            raise
        finally:
            await page.screenshot(path=directory / "last.png")
            await context.tracing.stop(path=directory / "trace.zip")
            await browser.close()
    return Played(records=reopened(save), page_errors=errors, months=months, directory=str(directory))


def sound(trial: Played) -> Results:
    """No action failed and the page raised nothing."""
    failed = [f["detail"] for f in trial.records["facts"] if f["kind"] == "interaction" and f["detail"]["status"] == "failed"]
    return {
        "no_failed_action": EvaluationReason(not failed, json.dumps(failed, ensure_ascii=False)[:400] if failed else None),
        "no_page_error": EvaluationReason(not trial.page_errors, " | ".join(trial.page_errors)[:400] or None),
    }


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


def run[Inputs, Trial: Played](dataset: Dataset[Inputs, Trial, Any], play: Callable[[Inputs], Awaitable[Trial]]) -> None:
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


def regrade[Trial: Played](dataset: Dataset[None, Trial, Any], kind: type[Trial], directory: Path) -> None:
    """Grade a kept trial again from its trial.json, without the model."""
    async def kept(inputs: None) -> Trial:
        return kind.model_validate_json((directory / "trial.json").read_text()).model_copy(update={"directory": str(directory)})

    dataset.evaluate_sync(kept).print(width=200, include_reasons=True)
