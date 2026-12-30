"""A read-only brief of the world beyond the emperor's orders."""

from collections.abc import Callable
from typing import Any

from pydantic_ai import Agent, PromptedOutput
from pydantic_ai.models import Model

from ming.middle.calendar import previous_month
from ming.middle.court import Court
from ming.middle.declaration import StrictModel
from ming.middle.invoke import ask
from ming.middle.records import Materials, read_records
from ming.middle.watch import Watch
from ming.month_steps.bench import FIGURES, WORDS, Known, Line
from ming.month_steps.desk import Desk
from ming.month_steps.materials import TITLES, desk_day, encode_inputs


class News(StrictModel):
    line: Line
    known: Known


class WorldBrief(StrictModel):
    world: list[News]
    waiting: Line
    whisper: str = ""


class World:
    agent = Agent(
        name="world", deps_type=Materials, output_type=PromptedOutput(WorldBrief), retries=1, tools=[read_records],
        instructions="""皇帝未过问的天下事，由该管的人具名简报，不重报回音，不越过 on_desk 代裁。着重报本月新进展，前月旧况未变的不复述。只报截至 today 已传至京师的消息，不得先泄远事再附「约月底、下月初抵京」。京中例报须由在京者具名，不得署 location 不在京师的外官。
据 landed 区分奏报（reported）与实变（changed），钱粮以 paid 实付、received 实收为准，limit_reason 为不足之因。对照 fiscal_pressure.last_month_payments_wan，只报饷情新变与切身后果，军饷未变勿逐月复抄应发、实发、欠发三数，paid_wan > 0 不称全月未发。官俸久欠，着重报已见的部务稽迟、科道封驳、挂冠请辞。对照 fiscal_pressure.provincial_fiscal 的省库余银 store_wan、外官欠俸 salary_arrears_wan、宗禄积欠 stipend_arrears_wan、火耗羡余 meltage_pool_wan 与中饱黑账 embezzlement_pool_wan。晋藩、周藩索禄，官肥库空，江南存留丰而边省竭，有要紧变化才入天下事，报事不抄月账。
句首要有变化，不逐条套用「某官报：」。只据公开实况，缺的用 read_records 查。whisper 是乾清宫里王承恩在御案旁只说给皇爷听的一两句贴身话，八十字以内。仅当有实据且明疏不便点破下列症结之一时才写，否则填空串 ""，不猜测、不复述公报：
一、弹劾或政案久拖，魏忠贤或阉党仍把持司礼监或东厂，点出案子卡在谁手上。
二、清丈查出的隐田（hidden_land）与全省田亩相比微乎其微，乡绅只拿零星田亩应付。
三、省饷先供别军，本省守军月月添欠，点出可问户部如何京运补、裁兵或调饷。
四、北省缺饷，别省却有厚积的火耗羡余或省库余银，可暗点哪一省尚有余力。
waiting 用内侍口吻禀明今夜谁求见、为什么，waiting_people 非空时须逐一禀报这些官员在殿外候见，不得报无人；名单为空时只从 in_capital 中选在京行动自由者，无人也须禀明。外廷臣工只称「陛下」或「皇上」，「皇爷」仅限内侍；自行选人时，除有新急务，勿再选上月已召见的 admitted_last_month 中人，也避开 waiting_last_month 中候见而未获召者。""" + TITLES + WORDS + FIGURES,
    )

    def __init__(self, court: Court, model: Callable[[], Model]) -> None:
        self.court, self.model = court, model

    async def run(self, desk: Desk, announce: Callable[[], None], watch: Watch) -> None:
        if desk.section("waiting"):
            return
        deps = Materials(self.court, "open")
        ids = [f.entity_id for kind in ("worked", "world_activity") for f in desk.facts[kind] if not f.detail.get("secret")]
        results = self.court.read.open_results(ids, desk.date)
        landed = [row for rows in results.values() for row in rows]
        landed.extend({"event": f.kind, "text": f.detail["text"]}
                      for f in self.court.read.facts("open", kind="reported", date=desk.date)
                      if f.detail.get("text") and f.detail.get("section") != "rumour")
        output = await ask(self.agent, encode_inputs({
            "today": desk_day(desk.date), "on_desk": [{"id": m.id, "title": m.title} for m in desk.matters.values() if not m.secret],
            "landed": landed,
            "arrivals": self.court.read.arrivals("open", desk.date), "in_capital": self.court.read.in_capital(),
            "fiscal_pressure": self.court.read.arrears_summary(desk.date, "open"),
            "waiting_people": self.court.read.waiting_audience(),
            "waiting_last_month": [f.detail["line"] for f in Desk(self.court.read, previous_month(desk.date)).section("waiting")],
            "admitted_last_month": self.court.read.admitted_last_month(desk.date),
        }), deps, self.model(), watch)
        rows: list[dict[str, Any]] = [
            *({"section": "world", "line": news.line, "audience": news.known} for news in output.world),
            {"section": "waiting", "line": output.waiting},
        ]
        if whisper := output.whisper.strip():
            rows.append({"section": "whisper", "line": whisper, "audience": "personal"})
        self.court.record(("calendar", "world"), [("desk", {**row, "text": row["line"], "date": desk.date}) for row in rows])
        announce()
