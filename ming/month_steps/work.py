"""One world call per independent front; declarations land inside the call."""

from collections.abc import Callable
from uuid import UUID

from pydantic_ai import Agent, Tool
from pydantic_ai.models import Model

from ming.middle.calendar import previous_month
from ming.middle.court import Court
from ming.middle.invoke import ask, invoke
from ming.middle.records import read_records
from ming.middle.view import EntityView
from ming.middle.watch import Watch
from ming.month_steps.agenda import Planning, Task, planner
from ming.month_steps.bench import DECLARING, Bench, declare
from ming.month_steps.materials import bounded, desk_day, linked_state


class Works:
    agent = Agent(
        name="work", deps_type=Bench, output_type=str, retries=1,
        tools=[read_records, Tool(declare, sequential=True)],
        instructions="""你推演真实世界，办本线 items，从 since 推到 today。各件按序在一轮 declare 里批交，每件全部改动一份 declaration，只归本件，decree 留空。返回 recorded 已直落实账，不重复；有 next 的只改交该件；blocked_by 未办，不算改交，跟前项一起再交。每批交齐尚未落账各件，缺件也算一次拒收。无变动也交 facts 空表。交齐回完，不写回话。缺材料用 read_records。
petitions 是各人的疏和皇帝逐疏独批，几疏所批不同就各照各的办，同一处置只办一次；根据 answer.disposition 判定处置，held 留中、withdrawn 收回、returned 发回改票的原拟不办，null 为普通票拟。verdict 驳的没有颁行，不执行；强颁则照办。旨意办了什么用 decree_events 记经办；本旨交代已毕才记 completed。跨月之事用 affair，记明 theater 战区或 region 主地区。事务 remaining_taels 是专款实余（两），只读，从本案给散不再扣库。同线旨与案相涉只做一次，各按本件记明。completed 只结本旨，事务平息记往事，波澜再起记在办；结案不转余银、不停拨。密件后果只归本件，不混入公开事务、提案或天下事。""" + DECLARING,
    )

    def __init__(self, court: Court, calendar: EntityView, model: Callable[[], Model]) -> None:
        self.court, self.calendar, self.model = court, calendar, model

    async def plan(self, tasks: list[Task], activity: bool, watch: Watch) -> list[dict[UUID, Task]]:
        items = {task.entity.id: task for task in tasks}
        world = self.calendar.id if activity else None
        inputs = {"items": [task.outline() for task in tasks], "world_id": str(world) if world else None,
                  "balances": {e.key: e.data["taels"] for e in self.court.read.entities("world", kind="account")}}
        deps = Planning(self.court, "world", items, world)
        plan = await ask(planner, bounded(inputs, deps), deps, self.model(), watch)
        if plan.activity and world:
            items[world] = Task(self.calendar.model_copy(update={"data": {"text": plan.activity}}), "天下事")
        for front in plan.fronts:
            for order in front:
                items[order.id].after = tuple(order.after)
        return [{order.id: items[order.id] for order in front} for front in plan.fronts if front]

    async def run(self, front: dict[UUID, Task], watch: Watch) -> None:
        bench = Bench(self.court, "world", self.calendar.id, front.copy(), watch=watch)
        await watch.run(lambda: self.call(bench))
        if bench.pending:
            raise RuntimeError(f"未交齐事项：{list(bench.pending)}")

    async def call(self, bench: Bench) -> None:
        if not bench.pending:
            return
        date = self.calendar.data
        tasks = bench.pending.values()
        affairs = [t.entity for t in tasks if t.kind == "事务"]
        balances = self.court.read.balances(affairs)
        links = self.court.read.links([t.entity for t in tasks if t.kind != "天下事"])
        about = self.court.read.named_entities((kind, key) for t in tasks if t.matter for kind, key in t.matter.about)
        ids = [*(a.id for a in affairs), *(entity for found in links.values() for entity in found), *about]
        result = await invoke(self.agent, bounded({
            "today": desk_day(date), "since": desk_day(previous_month(date)),
            "items": [task.material() | ({"remaining_taels": balances[task.entity.key]} if task.kind == "事务" else {}) for task in tasks], "linked": linked_state(self.court, ids, date),
            "arrivals": self.court.read.arrivals("world", date),
        }, bench), deps=bench, model=self.model())
        self.court.log.info("model output: %s", result.output)
