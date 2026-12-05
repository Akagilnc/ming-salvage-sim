"""The month's streamed texts: the waiting tip and the public gazette."""

import asyncio
from collections.abc import Callable
from typing import Any

from pydantic_ai import Agent
from pydantic_ai.exceptions import ModelAPIError, UnexpectedModelBehavior
from pydantic_ai.models import Model

from ming.middle.court import Court
from ming.middle.invoke import TextUpdate, invoke
from ming.month_steps.materials import prompt
from ming.middle.records import Materials, read_records
from ming.middle.view import EntityView
from ming.month_steps.products import record_product


class MonthTexts:
    gazette = Agent(
        name="gazette", output_type=str, deps_type=Materials, tools=[read_records],
        instructions="按输入本月日期，以朝廷公开口径写本月邸报。输入 catalogue 是可查类别的根目录；用 read_records 带本月日期与类别查目录，按需下钻，再点正名并带本月日期取各衙门奏报全文，按 next 和字段的 read 续取。保留官员奏报说法，不套模板。",
    )
    narrator = Agent(
        name="narration", output_type=str, deps_type=object,
        instructions="你是王承恩，司礼监随堂太监。皇帝正在等过月（朝廷核账、推演本月），给他递一两句低声的等待提示，例如「史官正在记录」「户部正在拨款」。只是陪等的提示，不报政务进度，不预告本月结果。",
    )

    def __init__(
        self, court: Court, model: Callable[[], Model], on_delta: Callable[[str, TextUpdate], None],
    ) -> None:
        self.court, self.model, self.on_delta = court, model, on_delta

    async def narrate(self) -> None:
        reader = asyncio.current_task()
        assert reader is not None

        def deliver(update: TextUpdate) -> None:
            if not reader.cancelling():
                self.on_delta("narration", update)

        try:
            # deps=self only lets tail connection errors reach this save's error log (stream_text reads deps.court).
            await self.write(self.narrator, "皇帝在等过月。", self, deliver)
        except Exception as error:
            self.court.log.exception("narration failed")
            notice = {"error": str(error) or type(error).__name__}
            if not isinstance(error, (ModelAPIError, UnexpectedModelBehavior)):
                notice["log"] = str(self.court.error_path)
            deliver(notice)

    async def issue_gazette(self, calendar: EntityView) -> None:
        if not self.court.read.has_facts(calendar.id, "gazette", date=calendar.data):
            materials = Materials(self.court, "public")
            inputs = prompt(self.court, materials.identity, calendar.model_dump(mode="json"), date=calendar.data)
            text = await self.write(self.gazette, inputs, materials, lambda update: self.on_delta("gazette", update))
            self.court.log.info("model output: %s", text)
            record_product(self.court, calendar.id, "gazette", {"text": text, "date": calendar.data})

    async def write[D](
        self, agent: Agent[D, str], inputs: str | dict[str, Any], deps: D, deliver: Callable[[TextUpdate], None],
    ) -> str:
        result = await invoke(agent, inputs, deps=deps, model=self.model(), on_delta=deliver)
        deliver({"replace": result.output})
        return result.output
