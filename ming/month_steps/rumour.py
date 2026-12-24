"""The talk of the capital, ready before the emperor asks for the next month."""

from collections.abc import Callable
from typing import Any

from pydantic_ai import Agent
from pydantic_ai.models import Model

from ming.middle.court import Court
from ming.middle.invoke import invoke
from ming.middle.records import Materials, read_records
from ming.middle.watch import Watch
from ming.month_steps.materials import desk_day, prompt


class Rumour:
    agent = Agent(
        name="rumour", output_type=str, deps_type=Materials, tools=[read_records],
        instructions="""皇帝刚散朝，正等着案头的文书。你写一段京中见闻先给他看：输入 today 这几天里京城街面、茶肆、衙门口的人在传什么、忙什么。用 read_records 点名查一轮公开材料，查完马上写。只写外间都知道的事和传闻，传闻写成传闻。
一段，八十字内，直接写见闻。""",
    )

    def __init__(self, court: Court, model: Callable[[], Model]) -> None:
        self.court, self.model = court, model

    async def write(self, date: dict[str, Any], watch: Watch) -> str:
        inputs = {**prompt(self.court, "public", {}, date=self.court.read.calendar().data), "today": desk_day(date)}
        result = await watch.run(lambda: invoke(
            self.agent, inputs, deps=Materials(self.court, "public"), model=self.model(),
        ))
        self.court.log.info("model output: %s", result.output)
        if not result.output.strip():
            raise ValueError("模型没有写京中见闻")
        return result.output.strip()
