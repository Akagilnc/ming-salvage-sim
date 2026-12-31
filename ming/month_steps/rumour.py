"""The talk of the capital, after settlement."""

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
        instructions="""写一段京中街谈。只据 context.public_reports 和用 read_records 查到的公开见闻，传闻仍作传闻。兵变、破门、罢职抄家、重大新旨等先写街巷反应，乱中不写太平闲景。远事未定不编结果。月令依 today（十一月冬月、十二月腊月），勿沿用 context.recent_rumours 前三月的措辞。""",
    )

    def __init__(self, court: Court, model: Callable[[], Model]) -> None:
        self.court, self.model = court, model

    def reports(self, date: dict[str, Any]) -> list[str]:
        return [f.detail["text"] for f in self.court.read.facts(
            "public", kind="reported", date=date) if f.detail.get("text")]

    async def write(self, date: dict[str, Any], watch: Watch, reports: list[str]) -> str:
        recent: list[str] = []
        month = previous_month(date)
        for _ in range(3):
            prior = Desk(self.court.read, month).rumour
            if not prior:
                break
            recent.append(prior.detail["text"])
            month = previous_month(month)
        context = {
            "recent_rumours": recent,
            "public_reports": reports or [f.detail["text"] for f in self.court.read.facts(
                "public", kind="desk", date=date, detail={"section": ["world", "echo"]})],
        }
        inputs = {**prompt(self.court, "public", context, date=date), "today": desk_day(date)}
        output = await ask(self.agent, inputs, Materials(self.court, "public"), self.model(), watch)
        if not output.strip():
            raise ValueError("模型没有写京中见闻")
        return output.strip()
