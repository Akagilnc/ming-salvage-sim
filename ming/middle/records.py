"""The model's single identity-scoped record tool."""

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar
from uuid import UUID

from pydantic import BaseModel
from pydantic_ai import RunContext

from ming.middle.view import Identity
from ming.middle.watch import Watch
from ming.middle.record_pages import RecordCursor, RecordScope, record_page

if TYPE_CHECKING:
    from ming.middle.court import Court
    from ming.middle.night import NightView
    from ming.ledger import Ledger


class RecordMonth(BaseModel):
    year: int
    month: int


# One lookup: kind, key, month and scope.
type Asked = tuple[str | None, str | list[str] | None, dict[str, int] | None, RecordScope]


@dataclass
class Materials:
    court: "Court"
    identity: Identity
    watch: Watch | None = field(default=None, kw_only=True)
    # Only values withheld from this run's own identity-projected input, never another call's.
    omitted: dict[str, list[Any]] = field(default_factory=dict[str, list[Any]], kw_only=True)
    # Speakers read bands; only a call that writes declarations reads the figures.
    numeric: ClassVar[bool] = False

    def query(self, asked: Asked) -> dict[str, object]:
        kind, key, date, scope = asked
        if kind == "material":
            if not isinstance(key, str) or not self.omitted or key not in self.omitted or date or scope.read:
                return {"status": "invalid_scope"}
            rows = self.omitted[key]
            cursor = RecordCursor.model_validate(scope.after.model_dump() if scope.after else {})
            return record_page(lambda pos: ({"items": [rows[i]]} for i in range(pos.row, len(rows))), cursor, empty={"items": []})
        return self.court.read.query(self.identity, kind, key, date, options=(scope, self.numeric))


@dataclass
class TranslationMaterials(Materials):
    source: "UUID | NightView"
    ledger: "Ledger"
    numeric: ClassVar[bool] = True


async def read_records(
    ctx: RunContext[Materials], kind: str | None = None,
    key: str | list[str] | None = None, date: RecordMonth | None = None,
    *, scope: RecordScope | None = None,
) -> dict[str, object]:
    """空参查根目录，按类别和既有上层筛选，或点正名直达；超出单次预算可续取。

    kind 是实体类，根目录列出本身份可查的类：office 官职，territory 属地，incumbency 任职关系，person 人物，dossier 人物私档，night 起居录；
    account 账户，fiscal 财政科目，army 军队，building 建筑，region 账本地区，distance 地区间里程与行程，power 势力，faction 派系，class 地区阶级；
    world 天下状态，calendar 历法，historical_event 历史事件，relationship 关系事件，relationship_summary 关系底色，affair 事务，decree 圣旨。office 或 incumbency 点名查官职与现任。
    本次输入中 omitted 的名目用 kind=material，key 照填 material 字段，不传 date，按 next 续页取回本身份的 items。
    公开回音查实账用 kind=landed，key 填单个业务项 id，date 填本案头月份，按 next 续取到末页。
    追查进展可按 affair 查目录再点事务名。官员只见本人所知及传开的说法；多人同查时，person 标明谁有此见闻，旁人不因此知情，reported 不保证属实。
    key 是一个或多个账本正名或别名；点名才取实体数据与可读事件全文。date 是月份（year、month）；点名时限定事件月份，否则列该月有事件的实体。
    scope 的筛目录字段：office 用 department（衙门），territory 用 region（账本地区）、level（属地级别）；筛目录字段与 kind 不匹配时返回 invalid_scope。给 key 时按正名或别名查详情，不用这些字段筛选点名结果。
    字段的 read 放入 scope.read 取大字段；next 放入 scope.after 续页，保留 scope.read 及其他查询参数不变；换字段时换 read 并清空 after。没有 next 即本次取阅结束。
    字符串以 text 接齐，数组以 items 追加，对象以 object 合并；fragment.text 是单条 JSON 的片段，接齐再解码。
    官职结果 status：occupied 有正任，vacant 此缺现无人在任，acting 无正任而有暂署（暂署含义见共同概念）；
    appointments 给正任 holders、暂署 acting 及对应历史的 entity_id；批查的 facts 按 entity_id 对应官缺。territory_required 须带属地，territories 给候选属地，pairs 给已解析的官职/属地组合；
    office_not_found 无此官职，names_and_aliases 给相近候选；not_found 未找到，不表示空缺。
    """
    return ctx.deps.query((kind, key, date.model_dump() if date is not None else None, scope or RecordScope()))
