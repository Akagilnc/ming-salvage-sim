"""One world call per independent front; declarations land directly inside the call."""

from collections.abc import Callable
from typing import Any
from uuid import UUID

from pydantic_ai import Agent, RunContext, Tool
from pydantic_ai.models import Model

from ming.middle.calendar import previous_month
from ming.middle.concepts import FISCAL_SUBSTRATE, LAND_SURVEY
from ming.middle.court import Court
from ming.middle.invoke import invoke
from ming.middle.records import read_records
from ming.middle.rules import fail
from ming.middle.view import EntityView
from ming.middle.watch import Watch
from ming.month_steps.agenda import Task
from ming.month_steps.bench import DECLARING, Bench, declare
from ming.month_steps.materials import desk_day, encode_inputs, linked_state


class Works:
    agent = Agent(
        name="work", deps_type=Bench, output_type=str, retries=1,
        tools=[read_records, Tool(declare, sequential=True)],
        instructions="""你推演真实世界，只办本线 items，从 since 推到 today。public_decrees 是他线本月明旨，仅供参照，不代表已执行。调用 declare 交 declaration（尽量一次交齐本线全部 items，也可分批交）；每件全部改动一份 declaration，只归本件。返回 recorded 已直落实账，不重复；有 next 的只改交该件即可，未交件不会受损。无变动也交 facts 空表。缺材料用 read_records。
事务附 started 与 months_open；个人抄没、追赃、输捐按 person.taels 规则交实款，核对 declare 回执，查封、起解与验收入库分开记，未实收不得写成已入库。家产清讫、查案水落石出或已转入常态之事务，及时记 status 为往事。
凡报已到任、接印、交印、卸署、罢免、升迁或复职，须在同一份 declaration 的 facts 中交齐相关官职的 incumbency（正任 holders、暂署 acting）。transit_to 尚示赴任在途的，只报在途或待抵，不得报「已到部接印」。
本件若有须皇帝决断的关口、任免、定罪、续拨或两难取舍，公开件在 proposal 简写请裁事由与取舍方向，并在 proposal_about 列出直接牵涉的实体正名，任免须列人和官缺。密件在 ask 写单行题目；常务有司自办留空。天下事须把真正要紧的危机与取舍呈请皇帝。
due_events 是本月可能发生的天下事，history 是史实参考，linked 是本局实况和前事结局。是否发生、如何演变由本局局势而定。已定的事在同一份 facts 里有本局实变和 historical_event 的 terminal_state、terminal_reason，尚无定局的仍是候选。三饷加派与议停由皇帝裁定，大臣上疏是请裁提案，留中仍未定。
凡兵变、破门、城陷、抄家、罢免、大赦、废科举、重大改制等京城坊间可知之事，须在 declaration.reports 另交 audience="public" 的传闻或告示，只写已传开的部分。
截留起运济饷须在 facts 改该省 remittance_retention，填截留后的比例。
region.fund_transfer 的 target 为 affair 时银包归该事务代管，封存在该省，独立于省库例支。跨省解运有押运行程，起解与实收分记。
叙事须与实变相称。欠俸欠禄、仓堡失修、屡次强颁、抽空省库、坐视饥荒的后果要在 facts 据实落账，按实情改变 arrears_rate、unrest、public_support、condition，记下挂冠、罢署、兵变、易主等实变，不可只写危言而数字如故。兵变破宫、废帝另立、软禁退位、宫廷遇弑、京师陷落等，凡崇祯本人已无法继续临朝为君，立即写 world.game_over，即使大明仍在。
petitions 是各人的疏和皇帝逐疏独批，几疏所批不同就各照各的办，同一处置只办一次；根据 answer.disposition 判定处置，held 留中、withdrawn 收回、returned 发回改票的原拟不办（answer.note 是给原署名人的改拟要求），null 为普通票拟。verdict 为「驳」而未强颁（驳而未颁）时，不得按原旨执行改支、削俸、调款、任免、抄没等条款，只记驳还引发的朝野反应、状态与已实际发生的消耗。其它明旨（verdict 为「准」、皇帝强颁、或尚无外廷 verdict 的御批/在办明旨）均据实推演落账。旨意办了什么用 decree_events 记经办；本旨交代已毕才记 completed。跨月之事用 affair，记明 theater 战区或 region 主地区。事务 remaining_taels 是专款实余（两），只读，从本案给散不再扣库。同线旨与案相涉只做一次，各按本件记明。completed 只结本旨，事务平息记往事，波澜再起记在办；结案不转余银、不停拨。密件后果只归本件，不混入公开事务、提案或天下事。
""" + "\n".join((LAND_SURVEY, FISCAL_SUBSTRATE, DECLARING)),
    )

    def __init__(self, court: Court, calendar: EntityView, model: Callable[[], Model]) -> None:
        self.court, self.calendar, self.model = court, calendar, model

    async def run(self, front: dict[UUID, Task], watch: Watch, public: dict[UUID, dict[str, str]] | None = None,
                  provinces: list[dict[str, Any]] | None = None) -> None:
        bench = Bench(self.court, "world", self.calendar.id, front.copy(), watch=watch)
        world: dict[str, Any] = {}
        if self.calendar.id in front:
            date = self.calendar.data
            due, related = self.court.read.events_due(date)
            # What the engine has just brought about is there for the model to carry on from.
            struck = self.court.read.facts("world", kind="changed", date=date, detail={"item_id": str(self.calendar.id)})
            world = {"fiscal_pressure": self.court.read.arrears_summary(date),
                     "related": [*(e.id for e in related), *(f.entity_id for f in struck)]}
            if due:
                world["due_events"] = [{"entity": e.key, "history": e.data["summary"]} for e in due]
        else:
            world["provincial_fiscal"] = provinces
            if public and (others := [order for key, order in public.items() if key not in front]):
                world["public_decrees"] = others
        await watch.run(lambda: self.call(bench, world))
        if bench.pending:
            raise RuntimeError(f"未交齐事项：{list(bench.pending)}")

    async def call(self, bench: Bench, world: dict[str, Any]) -> None:
        if not bench.pending:
            return
        date = self.calendar.data
        tasks = bench.pending.values()
        affairs = [t.entity for t in tasks if t.kind == "事务"]
        material = self.court.read.affair_material(affairs, date)
        links = self.court.read.links([t.entity for t in tasks if t.kind != "天下事"])
        about = self.court.read.named_entities((kind, key) for t in tasks if t.matter for kind, key in t.matter.about)
        ids = [*(a.id for a in affairs), *(entity for found in links.values() for entity in found), *about]
        inputs = {
            "today": desk_day(date), "since": desk_day(previous_month(date)),
            "items": [task.material() | material.get(task.entity.id, {}) for task in tasks],
            **{k: v for k, v in world.items() if k != "related"},
            "linked": linked_state(self.court, [*ids, *world.get("related", ())], date),
            "arrivals": self.court.read.arrivals("world", date),
        }
        await invoke(self.agent, encode_inputs(self.court, inputs), deps=bench, model=self.model(), done=lambda: not bench.pending)


@Works.agent.output_validator
def all_declared(ctx: RunContext[Bench], output: str) -> str:
    if ctx.deps.pending:
        fail("items", [], sorted(map(str, ctx.deps.pending)), "还有未交件，请继续调 declare 交齐。")
    return output
