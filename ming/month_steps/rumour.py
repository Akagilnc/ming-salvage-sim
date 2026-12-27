"""The talk of the capital, started at the press."""

from collections.abc import Callable
from typing import Any

from pydantic_ai import Agent
from pydantic_ai.models import Model

from ming.middle.calendar import previous_month
from ming.middle.court import Court
from ming.middle.invoke import ask
from ming.middle.records import Materials, read_records
from ming.middle.watch import Watch
from ming.month_steps.desk import Desk
from ming.month_steps.materials import desk_day, prompt


class Rumour:
    agent = Agent(
        name="rumour", output_type=str, deps_type=Materials, tools=[read_records],
        instructions="""皇帝刚散朝，正等着案头的文书。你写一段京中见闻先给他看：输入 today 这几天里京城街面、茶肆、衙门口的人在传什么、忙什么。用 read_records 点名查一轮公开材料，查完马上写。只写外间都知道的事和传闻，传闻写成传闻。若 context.last_month_rumour 有上月旧闻，本月须换新近风声，勿重复上月旧话。
一段，八十字内，直接写见闻。""",
    )

    def __init__(self, court: Court, model: Callable[[], Model]) -> None:
        self.court, self.model = court, model

    async def write(self, date: dict[str, Any], watch: Watch) -> str:
        prior = Desk(self.court.read, previous_month(date)).rumour
        context = {"last_month_rumour": prior.detail["text"]} if prior else {}
        inputs = {**prompt(self.court, "public", context, date=self.court.read.calendar().data), "today": desk_day(date)}
        output = await ask(self.agent, inputs, Materials(self.court, "public"), self.model(), watch)
        if not output.strip():
            raise ValueError("模型没有写京中见闻")
        return output.strip()
