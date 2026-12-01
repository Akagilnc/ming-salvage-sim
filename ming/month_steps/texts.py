"""The month's streamed texts: private opening narration and public gazette."""

import asyncio
from collections.abc import Callable
from functools import partial

from httpx2 import TimeoutException
from pydantic_ai import Agent
from pydantic_ai.exceptions import ModelAPIError, UnexpectedModelBehavior
from pydantic_ai.models import Model

from ming.middle.court import Court
from ming.middle.invoke import TextUpdate, invoke, stream_text
from ming.middle.opening import CONTENT
from ming.month_steps.materials import prompt
from ming.middle.records import Materials, read_records
from ming.middle.view import EntityView, Officials
from ming.month_steps.products import record_product


class MonthTexts:
    gazette = Agent(
        name="gazette", output_type=str, deps_type=Materials, tools=[read_records],
        instructions="按输入本月日期，以朝廷公开口径写本月邸报。输入 catalogue 是可查类别的根目录；用 read_records 带本月日期与类别查目录，按需下钻，再点正名并带本月日期取各衙门奏报全文，按 next 和字段的 read 续取。保留官员奏报说法，不套模板。",
    )
    narrator = Agent(
        name="narration", output_type=str, deps_type=Materials, tools=[read_records],
        instructions=(CONTENT / "prompts/wang_chengen.md").read_text()
        + "\n你是王承恩。核账刚开始，以你本人此刻的见闻低声陪皇帝等候。可按 catalogue 用 read_records 查阅。只交递给皇帝的话，不推演、不预告本月结果。",
    )

    def __init__(
        self, court: Court, model: Callable[[], Model], on_delta: Callable[[str, TextUpdate], None],
        on_failure: Callable[[Exception, EntityView], None],
    ) -> None:
        self.court, self.model, self.on_delta, self.on_failure = court, model, on_delta, on_failure
        self.narration: asyncio.Task[None] | None = None

    def start_narration(self, calendar: EntityView, *, started: EntityView | None = None) -> asyncio.Task[None]:
        task = asyncio.create_task(self.narrate(calendar, started=started))
        if started is None:  # A manual retry of a past month's failed write has no live destination.
            self.narration = task
        return task

    async def narrate(self, calendar: EntityView, *, started: EntityView | None = None) -> None:
        owner = asyncio.current_task()

        def eligible() -> bool:
            return self.narration is owner if started is None else self.court.read.calendar().data == started.data

        def deliver(update: TextUpdate) -> None:
            if self.narration is owner:
                self.on_delta("narration", update)

        try:
            await self.write(calendar, self.narrator, Materials(
                self.court, Officials(people=["王承恩"], withhold_month=calendar.data),
            ), deliver, eligible=eligible)
        except Exception as error:
            if eligible():
                deliver({"replace": ""})
                self.on_failure(error, calendar)
            else:
                self.court.log.exception("expired narration failed")

    async def issue_gazette(self, calendar: EntityView) -> None:
        if not self.court.read.has_facts(calendar.id, "gazette", date=calendar.data):
            await self.write(calendar, self.gazette, Materials(self.court, "public"), partial(self.on_delta, "gazette"))

    async def write(
        self, calendar: EntityView, agent: Agent[Materials, str], materials: Materials, deliver: Callable[[TextUpdate], None],
        *, eligible: Callable[[], bool] | None = None,
    ) -> None:
        assert agent.name is not None
        inputs = prompt(self.court, materials.identity, calendar.model_dump(mode="json"), date=calendar.data)
        model = self.model()
        try:
            result = await invoke(
                agent, inputs, deps=materials, model=model, event_stream_handler=partial(stream_text, deliver),
                on_retry=partial(deliver, {"replace": ""}),
            )
        except (ModelAPIError, UnexpectedModelBehavior, TimeoutException, TimeoutError):
            if agent is not self.narrator:
                raise
            self.court.log.exception("narration model failed")
            deliver({"replace": ""})
            return
        if eligible is not None and not eligible():
            return
        self.court.log.info("model output: %s", result.output)
        record_product(self.court, calendar.id, agent.name, {"text": result.output, "date": calendar.data})
        deliver({"replace": result.output})
