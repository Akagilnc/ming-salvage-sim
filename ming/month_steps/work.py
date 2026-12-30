"""One world call per independent front; declarations land directly inside the call."""

from collections.abc import Callable
from uuid import UUID

from pydantic_ai import Agent, RunContext, Tool
from pydantic_ai.models import Model

from ming.middle.calendar import previous_month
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
        instructions="""你推演真实世界，办本线 items，从 since 推到 today。调用 declare 交 declaration（尽量一次交齐本线全部 items，也可分批交）；每件全部改动一份 declaration，只归本件，decree 留空。返回 recorded 已直落实账，不重复；有 next 的只改交该件即可，未交件不会受损。无变动也交 facts 空表。缺材料用 read_records。
事务附 started 与 months_open；抄没、追赃、输捐以人物 taels 为底数，付方记负数并配 counterpart（国库或内库）实扣入库。家产清讫、查案水落石出或已转入常态之事务，及时记 status 为往事。
凡报已到任、接印、交印、罢免、升迁或复职，须在同一份 declaration 的 facts 中交齐相关官职的 incumbency（正任 holders、暂署 acting）。transit_to 尚示赴任在途的，只报在途或待抵，不得报「已到部接印」。
本件若有须皇帝决断的关口、任免、定罪、续拨或两难取舍，公开件在 proposal 简写请裁事由与取舍方向，并在 proposal_about 列出直接牵涉的实体正名，任免须列人和官缺。密件在 ask 写单行题目；常务有司自办留空。items 含天下事时，若欠饷、流民饥荒、阉党专权、借帑未还、边警等公开危机尚未解决，在天下事的 proposal 中列出一至两件须皇帝决断的具体取舍。
将 due_events 中的政治节点按局势推演为本月天下事并写入 proposal，新建或更新 affair，触发或办结时从该节点 terminal_reason_labels 选一项记入 historical_event.terminal_reason，免得重复触发。
fiscal_pressure 显示太仓见底或军饷、官俸持续累欠时，依局势沿三线分三档递进，不原地踏步：①边军哗变入关，关宁、蓟镇、山海关等累欠严重，索饷请愿→哗变弃防→皇太极率清兵破关直抵京师；②军队哗变造反，京营、宣大、东江等长期无饷，闹饷→营啸杀将倒戈→兵变逼宫；③流民破京入宫，陕灾未解，陕西流民起、陕边官军无饷不战→破州县席卷中原→直入皇宫。
京官欠俸（official_salary_arrears）日久，如达三月或累欠二三十万两，依人情利害推演文官从上疏催俸转向拖延部务、切谏封驳乃至挂冠请辞。
州府或京师陷落改写 region.controlled_by，军镇哗变倒戈改写 army.owner_power。危急时先在 proposal 红急请裁。京师核心防线已破（乱兵破午门、清兵破关抵京或流民入京），皇帝未出逃或迁都、也未挽回局势，即失中枢，立即在同一份 declaration 如实交齐易手、倒戈和 world.game_over 定格终局，不得再编下一道宫门续命。
petitions 是各人的疏和皇帝逐疏独批，几疏所批不同就各照各的办，同一处置只办一次；根据 answer.disposition 判定处置，held 留中、withdrawn 收回、returned 发回改票的原拟不办，null 为普通票拟。verdict 驳的没有颁行，不执行；强颁则照办。旨意办了什么用 decree_events 记经办；本旨交代已毕才记 completed。跨月之事用 affair，记明 theater 战区或 region 主地区。事务 remaining_taels 是专款实余（两），只读，从本案给散不再扣库。同线旨与案相涉只做一次，各按本件记明。completed 只结本旨，事务平息记往事，波澜再起记在办；结案不转余银、不停拨。密件后果只归本件，不混入公开事务、提案或天下事。""" + DECLARING,
    )

    def __init__(self, court: Court, calendar: EntityView, model: Callable[[], Model]) -> None:
        self.court, self.calendar, self.model = court, calendar, model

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
        material = self.court.read.affair_material(affairs, date)
        links = self.court.read.links([t.entity for t in tasks if t.kind != "天下事"])
        about = self.court.read.named_entities((kind, key) for t in tasks if t.matter for kind, key in t.matter.about)
        ids = [*(a.id for a in affairs), *(entity for found in links.values() for entity in found), *about]
        inputs = {
            "today": desk_day(date), "since": desk_day(previous_month(date)),
            "items": [task.material() | material.get(task.entity.id, {}) for task in tasks],
            "linked": linked_state(self.court, ids, date),
            "arrivals": self.court.read.arrivals("world", date),
        }
        if any(t.kind == "天下事" for t in tasks):
            inputs["fiscal_pressure"] = self.court.read.arrears_summary(date)
            if due_events := self.court.read.political_events_due(date):
                inputs["due_events"] = due_events
        result = await invoke(self.agent, encode_inputs(inputs), deps=bench, model=self.model(), done=lambda: not bench.pending)
        if result is not None:
            self.court.log.info("model output: %s", result.output)


@Works.agent.output_validator
def all_declared(ctx: RunContext[Bench], output: str) -> str:
    if ctx.deps.pending:
        fail("items", [], sorted(map(str, ctx.deps.pending)), "还有未交件，请继续调 declare 交齐。")
    return output
