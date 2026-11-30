"""The month's streamed texts: private opening narration and public gazette."""

import asyncio
from collections.abc import Callable
from functools import partial

from pydantic_ai import Agent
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
        name="gazette",
        output_type=str,
        deps_type=Materials,
        tools=[read_records],
        instructions="按输入本月日期，以朝廷公开口径写本月邸报。输入 catalogue 是可查类别的根目录；用 read_records 带本月日期与类别查目录，按需下钻，再点正名并带本月日期取各衙门奏报全文，按 next 和字段的 read 续取。保留官员奏报说法，不套模板。",
    )
    narrator = Agent(
        name="narration", output_type=str, deps_type=Materials, tools=[read_records],
        instructions=(CONTENT / "prompts/scene_agent.md").read_text().split("\n## 王承恩\n", 1)[1].split("\n## ", 1)[0]
        + "\n你是王承恩。核账刚开始，以你本人此刻的见闻低声陪皇帝等候。可按 catalogue 用 read_records 查阅。只交递给皇帝的话，不推演、不预告本月结果。",
    )

    def __init__(
        self, court: Court, model: Callable[[], Model], on_delta: Callable[[str, TextUpdate], None] | None
    ) -> None:
        self.court, self.model, self.on_delta = court, model, on_delta
        self.opening: EntityView | None = None
        self.narrations: set[asyncio.Task[None]] = set()

    def start_narration(self, calendar: EntityView) -> None:
        self.opening = calendar
        # Enter the read transaction before any concurrent monthly write, not
        # after the new task's first scheduled turn.
        task = asyncio.Task(self.narrate(calendar), loop=asyncio.get_running_loop(), eager_start=True)
        self.narrations.add(task)
        task.add_done_callback(self.narrations.discard)

    def publish(self, calendar: EntityView, event: str, update: TextUpdate) -> None:
        if self.on_delta and (event == "gazette" or self.opening is calendar):
            self.on_delta(event, update)

    async def narrate(self, calendar: EntityView) -> None:
        try:
            with self.court.reading_now() as opening:
                await self.write(calendar, self.narrator, Materials(opening, Officials(people=["王承恩"])))
        except Exception:
            self.court.log.exception("opening narration failed")
            self.publish(calendar, "narration", {"replace": ""})

    async def issue_gazette(self, calendar: EntityView) -> None:
        if not self.court.read.has_facts(calendar.id, "gazette", date=calendar.data):
            await self.write(calendar, self.gazette, Materials(self.court, "public"))

    async def write(self, calendar: EntityView, agent: Agent[Materials, str], materials: Materials) -> None:
        assert agent.name is not None
        publish = partial(self.publish, calendar, agent.name)
        result = await invoke(
            agent, prompt(materials.court, materials.identity, calendar.model_dump(mode="json"), date=calendar.data),
            deps=materials, model=self.model(),
            event_stream_handler=partial(stream_text, publish) if self.on_delta else None,
        )
        self.court.log.info("model output: %s", result.output)
        record_product(self.court, calendar.id, agent.name, {"text": result.output, "date": calendar.data})
        if agent is self.narrator:
            publish({"replace": result.output})
