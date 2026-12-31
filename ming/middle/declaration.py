"""One entity/field declaration for immediate facts and monthly consequences."""

from collections.abc import Iterable, Set
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, RootModel, StrictBool


LandingMode = Literal["landed", "attempted"]


class Unhandled(BaseModel):
    model_text: str
    failure_point: str


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EntityRef(StrictModel):
    entity_type: str
    entity: str


class GameOver(StrictModel):
    ending: str = Field(min_length=1, description="终局类型，如边军入关、兵变逼宫、流民破京、宫变反噬、宗藩大乱、朝政瘫痪等，由局势自然命名。")
    title: str = Field(min_length=1, description="终局标题，限十二字。")
    epitaph: str = Field(min_length=1, description="史官论崇祯失去皇位、性命或临朝之权的经过与教训，限150字。")


class Era(StrictModel):
    name: str = Field(min_length=1, description="年号本身，如天启。")
    first_year: int = Field(strict=True, description="此年号元年所在的公元年。")


class FiscalEnd(StrictModel):
    year: int
    month: int = Field(ge=1, le=12)


class RegionTransfer(StrictModel):
    source: Literal["省库", "火耗", "中饱"] = Field(description="出款池：省库/火耗/中饱。")
    amount_wan: float = Field(gt=0, strict=True, allow_inf_nan=False, description="调拨万两，按池余额封顶。")
    target: EntityRef = Field(description="收方：省 region、国库 account 或 army。")


class MonthlyFunding(StrictModel):
    amount: float = Field(strict=True, allow_inf_nan=False, description="每月从出款库付出的正数专款，两数；零为停拨。")
    account: str = Field(description="出款账户的账本正名。")
    until: FiscalEnd | None = Field(default=None, description="止于此月（含）；过期不再应付，无止期一直付。旨文写几个月、几批或总数的，从头一笔那个月数起；写明止于某月的，照那个月。")


class PaymentPolicy(StrictModel):
    factor: float = Field(
        default=1,
        strict=True,
        allow_inf_nan=False,
        description="应付保留比例；折半为0.5，减去部分不记欠。",
    )
    defer: float = Field(
        default=0, strict=True, allow_inf_nan=False, description="先应用 factor，再将应付中此比例暂欠；未付仍记欠。factor、defer 均由引擎夹到0–1。"
    )
    until: FiscalEnd | None = Field(
        default=None, description="止期含当月；过期回原额，无止期一直有效。"
    )


class AffairStatus(RootModel[Literal["在办", "往事"]]):
    """事务现状：在办或往事。"""


class EventState(RootModel[Literal["已发", "避过"]]):
    pass


class OfficeFlag(RootModel[StrictBool]):
    """官职的 external 和 multiple 只接受布尔值。"""


# Value shapes of particular fields, by entity kind and field. Translation input
# and the check of what the model hands back both read this table.
FIELD_SCHEMAS: dict[tuple[str, str], type[BaseModel]] = {
    ("region", "fund_transfer"): RegionTransfer,
    ("world", "game_over"): GameOver,
    ("world", "era"): Era,
    ("affair", "monthly_funding"): MonthlyFunding,
    ("affair", "payment_policy"): PaymentPolicy,
    ("army", "payment_policy"): PaymentPolicy,
    ("fiscal", "payment_policy"): PaymentPolicy,
    ("affair", "status"): AffairStatus,
    ("historical_event", "terminal_state"): EventState,
    ("office", "external"): OfficeFlag,
    ("office", "multiple"): OfficeFlag,
    ("incumbency", "multiple"): OfficeFlag,
}


class Change(StrictModel):
    field: str
    value: Any = Field(description="任意 JSON 值；按输入 allowed_fields 中（实体类型, field）对应行的含义、单位、bounds（落账范围）与写法填写：仅标 [delta] 的交带正负号增减，其余（含 _other(交新值，不交增减)）一律交新值覆盖，勿交增减。")
    purpose: Literal["补欠", "当月饷", "犒赏", "专项"] | None = Field(
        default=None,
        description="账户或事务付军队、财政科目必填：补欠冲减欠额且以欠额封顶；当月饷计当月已付且以本月未付封顶；犒赏、专项不按义务封顶。付给其他收方留空。",
    )
    counterpart: EntityRef | None = Field(
        default=None,
        description="钱粮另一边的实体引用；每笔只声明付方一次，收方由引擎按实际金额记账，不必另写 fact。无出处收入可不填。",
    )


DecreeRef = Annotated[
    int | None,
    Field(
        default=None,
        description="来源旨意的编号，从 0 起：转译整夜时是它在本份 decrees 里的下标，分线办理一律省略，所属旨意由本件 id 决定。",
    ),
]


class Fact(StrictModel):
    entity_type: str = Field(description="账本实体类型，如 person、army、affair")
    entity: str = Field(description="实体的账本正名或新实体的名字。新建事务（affair）按整件事取名，换了阶段仍须名实相符；当下进度写在 text 里，不写进正名。")
    create: bool = Field(description="是否新建；已有实体填 false")
    affair: str | None = Field(
        default=None,
        description="本条后果所属事务的正名；可指同份声明新建的 affair，无所属事务可省略。",
    )
    audience: Literal["world", "personal"] = Field(
        default="world", description="实况用 world；只有人物本人获知的事务进展才用 personal，规则见事务见闻。",
    )
    decree: DecreeRef
    discovered: bool = Field(
        default=False, description="布尔值，含义见 discovered。"
    )
    changes: list[Change]
    text: str = Field(
        description=(
            "发生的事实，原文记在这个实体上；没有字段变化也可以只记文字。密令实况见 discovered。"
        )
    )


def changed_entities(facts: Iterable[Fact], kind: str, *fields: str) -> Set[str]:
    """Distinct targets of these field changes, in first-declaration order."""
    return dict.fromkeys(f.entity for f in facts if f.entity_type == kind
                         and any(c.field in fields for c in f.changes)).keys()


class Report(EntityRef):
    text: str
    audience: Literal["public", "official"] = Field(description="可见范围，含义见 audience。")


class DecreeEvent(StrictModel):
    decree: DecreeRef
    kind: Literal["handled", "completed"] = Field(
        description="经办或办结，含义见 DecreeEvent。"
    )
    text: str


class Declaration(StrictModel):
    facts: list[Fact]
    reports: list[Report] = Field(default_factory=list[Report])
    decree_events: list[DecreeEvent] = Field(default_factory=list[DecreeEvent])


class Endorsement(StrictModel):
    endorser: str = Field(description="背书人账本正名；皇帝亲担写御笔，担名不等于办事")
    form: Literal["会签", "当面站台", "御笔手敕"]
    source_chat_turn_id: str = Field(description="本夜实际背书发生的那一轮 id，不是夜 id")


class Decree(StrictModel):
    text: str = Field(description="旨意全文，忠实保留口谕或定稿；含义见成旨。")
    origin: Literal["emperor", "minister"] = Field(description="旨意来历：emperor 为皇帝所下，minister 为大臣所请。")
    secret: bool = Field(
        description="布尔值，含义见密令。"
    )
    handler: str | None = Field(
        default=None,
        description="密令承办人的人物账本正名，明发旨意为 null；含义见承办人。",
    )
    turn: int = Field(
        ge=1,
        description="成旨轮次，按输入 turns 从 1 起数；引擎取此轮殿上名单记知情。",
    )
    endorsements: list[Endorsement] = Field(default_factory=list[Endorsement])
    interim: bool = Field(default=False, description="布尔值，含义见中旨。")
    people: list[str] = Field(
        description="按「知情」逐道核对涉及的人，只列人物账本正名。查无此人的名字原样保留在旨文中，不填入 people。"
    )


class NightDeclaration(Declaration):
    decrees: list[Decree]
