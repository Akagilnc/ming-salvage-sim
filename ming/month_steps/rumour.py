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
        instructions="""皇帝刚散朝，正等着案头的文书。你写一段京中见闻先给他看：输入 today 这几天里京城街面、茶肆、衙门口的人在传什么、忙什么。用 read_records 点名查一轮公开材料，查完马上写。只写外间都知道的事和传闻，传闻写成传闻。context.recent_rumours 按由近到远列出前三月街谈，任何一条的措辞、切入角度都不可翻用。月称紧扣 today（十一月即冬月、十二月即腊月、正月即元月），京师兵变、围攻宫门或城门或惊人新旨一经传开，先写街巷营伍的反应，琐闻让后。魏忠贤罢职抄家、大臣任免等大事亦优先于闲谈。
若 context.recent_decrees 列有刚颁下的明旨与御批，街谈应围绕这些新旨的动向与议论来写（如衙门赶办、茶肆议论新旨），不得把刚已批示拨发的旧事当成「至今未批、仍无着落」的旧闻来写；也不要编造尚未落定的远方结果。
参照 context.fiscal_pressure 与公开消息，京营或边军若有兵变、闭营、重欠军饷或军心骚动，街谈须透出紧张气氛，不写放风筝、闲赏晴光等粉饰太平的闲景。
一段，八十字内，直接写见闻。""",
    )

    def __init__(self, court: Court, model: Callable[[], Model]) -> None:
        self.court, self.model = court, model

    async def write(self, date: dict[str, Any], watch: Watch) -> str:
        closing = previous_month(date)
        recent: list[str] = []
        month = closing
        for _ in range(3):
            prior = Desk(self.court.read, month).rumour
            if not prior:
                break
            recent.append(prior.detail["text"])
            month = previous_month(month)
        public_ids = {d.id for d in self.court.read.entities("public", kind="decree")}
        decrees = [
            decree.data["text"]
            for decree in self.court.read.month_decrees(closing)
            if decree.id in public_ids
        ]
        context: dict[str, Any] = {"recent_rumours": recent, "fiscal_pressure": self.court.read.arrears_summary(date, "open")}
        if decrees:
            context["recent_decrees"] = decrees
        inputs = {**prompt(self.court, "public", context, date=date), "today": desk_day(date)}
        output = await ask(self.agent, inputs, Materials(self.court, "public"), self.model(), watch)
        if not output.strip():
            raise ValueError("模型没有写京中见闻")
        return output.strip()
