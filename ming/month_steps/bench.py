"""One batch tool, one atomic landing per business item (ADR 0165, 0167)."""

import json
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Annotated, Any, ClassVar, Literal, cast
from uuid import UUID

from pydantic import AfterValidator, Field, PlainValidator, ValidationError
from pydantic_ai import ModelRetry, RunContext

from ming.middle.concepts import (
    ACTING, AUDIENCE, DECREE_EVENT, DISCOVERED, HANDLER, HELD, IMPERIAL_PUSH, INTERIM, SECRET,
)
from ming.middle.declaration import Declaration, EntityRef, Fact, StrictModel, Unhandled
from ming.middle.records import Materials
from ming.middle.rules import fail
from ming.middle.translate import APPOINTMENT_RULES, FIELD_TABLE
from ming.month_steps.agenda import Task
from ming.month_steps.materials import COST_RULES, single_line

FIGURES = "军心民心这类数值化作人情景象。"
UNDERWAY = "到 today 为止还没到、没查清、没散完的，写成还在途、在办，照行期说几时能有回音。"
WORDS = "内廷奏报口吻，直说朝政实情，不用「账上」「账本」「未见记录」「#1」等系统用语；银两实付实收、官职任免、生死下狱、行程皆以 landed 所载为准，付不足的写实付，未发生的变动不写成已办。"
DECLARING = "\n".join((
    f"""声明只用 allowed_fields 里的字段，嵌套对象照 field_schemas。官职 office、属地 territory、账户 account、财政科目 fiscal、历史剧情事件 historical_event 不许新建。人名、官名、事务名用账本正名；同一桩事沿用已有的事务，不另立一桩。任免、人物状态与启程是各自独立的事实。人事任免、拨款、定罪凭旨意。
facts 的 text 写何人何日做了什么，四十字内；经手人的为难、争执、请求也是事实，挑要紧的记。{FIGURES}
消息和人走路照行期，用 read_records 查 distance。{UNDERWAY}""",
    APPOINTMENT_RULES, SECRET, HANDLER, ACTING, INTERIM, DISCOVERED, AUDIENCE, DECREE_EVENT, HELD, IMPERIAL_PUSH, COST_RULES,
    json.dumps(FIELD_TABLE, ensure_ascii=False),
))
Line = Annotated[str, Field(min_length=1, description="一句话说清办到哪一步。")]
Known = Annotated[Literal["public", "official"], Field(description="public 外间都知道，official 只在衙门里知道。")]


class Submission(StrictModel):
    id: UUID
    declaration: Declaration
    proposal: str = Field(default="", description="公开请裁提案及取舍依据，不必请裁留空。")
    proposal_about: list[EntityRef] = Field(default_factory=list[EntityRef], description="公开请裁提案直接牵涉的实体正名（人、官缺、军队、地方、库、事务），供排案头核对现状；无提案或密件留空。")
    ask: Annotated[str, AfterValidator(single_line)] | None = Field(default=None, description="仅密件需请裁时交单行题目。")


def _reaction_only(fact: Fact) -> bool:
    return not fact.create and fact.entity_type in ("faction", "class", "power") and all(
        c.field == "satisfaction" for c in fact.changes
    )


def _check_rejected_facts(task: Task, forced: bool, facts: list[Fact]) -> None:
    if not task.verdict or task.verdict["verdict"] == "准" or forced:
        return
    if task.entity.data.get("interim"):
        disallowed = [f for f in facts if not _reaction_only(f)]
        if disallowed:
            fail("facts", [f.model_dump() for f in disallowed], [],
                 "预先中旨被驳且未强颁，不得执行旨意或扣皇威，facts 只可记派系／阶级／势力满意度反应。")
    elif facts:
        fail("facts", [f.model_dump() for f in facts], [], "外廷已驳且未颁行，不得执行，facts 须交空列表。")


@dataclass
class Bench(Materials):
    numeric: ClassVar[bool] = True
    calendar: UUID
    pending: dict[UUID, Task]
    refused: set[UUID] = field(default_factory=set[UUID])

    def propose(self, task: Task, rows: list[Any]) -> dict[str, Any]:
        if self.court.read.game_over() is not None:
            self.pending.clear()
            return {"recorded": False, "game_over": True}
        entity = task.entity
        raw = rows[0] if len(rows) == 1 else rows
        try:
            if len(rows) != 1:
                fail("items", rows, {"id": str(entity.id)}, "此 id 必须恰交一件，补缺或去重后重交。")
            item = Submission.model_validate(raw)
            if (item.ask and not task.secret) or (task.secret and item.proposal):
                fail("ask", item.ask, "密件只交 ask，公开件只交 proposal", "分开明密重交。")
            declaration = item.declaration
            forced = bool(task.matter and any(a.get("disposition") == "forced" for a in task.matter.answers.values()))
            _check_rejected_facts(task, forced, declaration.facts)
            if task.origin or entity.kind == "decree":
                for part in (*declaration.facts, *declaration.decree_events):
                    if part.decree is None:
                        part.decree = 0
            work, result = self.court.propose(declaration, entity, self.calendar, task.origin)
        except (ModelRetry, ValidationError) as error:
            return self.refuse(task, raw, error)
        detail: dict[str, Any] = {"secret": task.secret, "ask": item.ask, "proposal": item.proposal}
        if not task.secret and item.proposal:
            detail["proposal_about"] = [[a.entity_type, a.entity] for a in item.proposal_about]
        kind = "world_activity" if task.kind == "天下事" else "worked"
        self.court.land_item(work, entity, kind, detail)
        del self.pending[entity.id]
        return {"recorded": True, "result": result}

    def refuse(self, task: Task, raw: Any, error: ModelRetry | ValidationError) -> dict[str, Any]:
        item = task.entity.id
        reason = json.loads(error.message) if isinstance(error, ModelRetry) else [{
            "field": "".join(f"[{part}]" if isinstance(part, int) else f".{part}" for part in found["loc"]).lstrip("."),
            "current": None if found["type"] == "missing" else found["input"], "expected": found["msg"],
            "action": "照 expected 改好这一处，重交这一件。",
        } for found in error.errors(include_url=False, include_context=False)]
        if item not in self.refused:
            self.refused.add(item)
            return {"refused": reason, "next": "照 action 改交一次。"}
        failure = Unhandled(model_text=json.dumps(raw, ensure_ascii=False), failure_point=json.dumps(reason, ensure_ascii=False))
        date = self.court.read.calendar().data
        self.court.record(item, [
            ("refused", {"result": failure.model_dump(), "date": date}), ("unhandled", {"date": date}),
            ("world_activity" if task.kind == "天下事" else "worked",
             {"secret": task.secret, "ask": None, "proposal": "", "unhandled": True, "date": date}),
        ])
        del self.pending[item]
        return {"refused": reason, "unhandled": True}


async def declare(ctx: RunContext[Bench], items: list[Annotated[
    Any, PlainValidator(lambda value: value, json_schema_input_type=Submission),
]]) -> dict[str, Any]:
    """批交本线事项，每项用输入 id，declaration 只属本件，内部 decree 省略。recorded 已入真账，不可重交；可分批交齐。"""
    bench = ctx.deps
    batch: dict[str, list[Any]] = defaultdict(list)
    for raw in items:
        if isinstance(raw, dict):
            batch[str(cast(dict[str, Any], raw).get("id"))].append(raw)
    results: dict[str, Any] = {}
    for key, rows in batch.items():
        task = next((t for item, t in bench.pending.items() if str(item) == key), None)
        if task is None:
            results[key] = {"refused": "本线无此未办件"}
        else:
            results[key] = bench.propose(task, rows)
    return results
