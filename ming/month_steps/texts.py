"""The month's streamed texts: private opening narration and public gazette."""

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
    ) -> None:
        self.court, self.model, self.on_delta = court, model, on_delta

    async def narrate(self, calendar: EntityView) -> None:
        try:
            await self.write(calendar, self.narrator, Materials(
                self.court, Officials(people=["王承恩"], withhold_month=calendar.data),
            ))
        except Exception as error:
            self.court.log.exception("narration failed")
            notice = {"error": str(error) or type(error).__name__}
            if not isinstance(error, (ModelAPIError, UnexpectedModelBehavior, TimeoutException, TimeoutError)):
                notice["log"] = str(self.court.error_path)
            self.on_delta("narration", notice)

    async def issue_gazette(self, calendar: EntityView) -> None:
        if not self.court.read.has_facts(calendar.id, "gazette", date=calendar.data):
            text = await self.write(calendar, self.gazette, Materials(self.court, "public"))
            record_product(self.court, calendar.id, "gazette", {"text": text, "date": calendar.data})

    async def write(
        self, calendar: EntityView, agent: Agent[Materials, str], materials: Materials,
    ) -> str:
        channel = agent.name
        assert channel is not None
        fragments: list[str] = []

        def deliver(update: TextUpdate) -> None:
            if isinstance(update, str):
                fragments.append(update)
            else:
                fragments[:] = [update["replace"]]
            self.on_delta(channel, update)

        inputs = prompt(self.court, materials.identity, calendar.model_dump(mode="json"), date=calendar.data)
        result = await invoke(
            agent, inputs, deps=materials, model=self.model(), event_stream_handler=partial(stream_text, deliver),
            on_retry=partial(deliver, {"replace": ""}),
        )
        self.court.log.info("model output: %s", result.output)
        if result.output != "".join(fragments):
            self.on_delta(channel, {"replace": result.output})
        return result.output
