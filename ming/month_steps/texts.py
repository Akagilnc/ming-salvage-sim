"""The month's streamed texts: private opening narration and public gazette."""

import asyncio
from collections.abc import Callable
from functools import partial

from pydantic_ai import Agent
from pydantic_ai.exceptions import ModelAPIError, UnexpectedModelBehavior
from pydantic_ai.models import Model
from tenacity import AsyncRetrying, RetryError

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
        self, court: Court, model: Callable[[], Model], on_delta: Callable[[str, TextUpdate, dict[str, str] | None], None],
    ) -> None:
        self.court, self.model, self.on_delta = court, model, on_delta

    async def narrate(self, calendar: EntityView) -> None:
        reader = asyncio.current_task()
        assert reader is not None
        live: dict[str, str] = {}

        def deliver(update: TextUpdate) -> None:
            if not reader.cancelling():
                self.on_delta("narration", update, live)

        try:
            await self.write(calendar, self.narrator, Materials(
                self.court, Officials(people=["王承恩"], withhold_month=calendar.data),
            ), deliver)
        except Exception as error:
            self.court.log.exception("narration failed")
            cause = error.last_attempt.exception() if isinstance(error, RetryError) else error
            notice = {"error": str(cause) or type(cause).__name__}
            if not isinstance(error, (RetryError, ModelAPIError, UnexpectedModelBehavior)):
                notice["log"] = str(self.court.error_path)
            deliver(notice)

    async def issue_gazette(self, calendar: EntityView) -> None:
        if not self.court.read.has_facts(calendar.id, "gazette", date=calendar.data):
            text = await self.write(calendar, self.gazette, Materials(self.court, "public"), lambda update: self.on_delta("gazette", update, None))
            record_product(self.court, calendar.id, "gazette", {"text": text, "date": calendar.data})

    async def write(
        self, calendar: EntityView, agent: Agent[Materials, str], materials: Materials, deliver: Callable[[TextUpdate], None],
    ) -> str:
        inputs = prompt(self.court, materials.identity, calendar.model_dump(mode="json"), date=calendar.data)
        result = await invoke(
            agent, inputs, deps=materials, model=self.model(), event_stream_handler=partial(stream_text, deliver),
            retrying=partial(AsyncRetrying, before_sleep=lambda _: deliver({"replace": ""}), reraise=agent is not self.narrator),
        )
        self.court.log.info("model output: %s", result.output)
        deliver({"replace": result.output})
        return result.output
