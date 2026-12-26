"""The tools a month call works with: declare an item, see its result, hand it over, with words where the call writes them."""

import json
from collections import defaultdict
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from typing import Annotated, Any, ClassVar, Literal
from uuid import UUID

from pydantic import Field, PlainValidator, ValidationError
from pydantic_ai import ModelRetry, RunContext

from ming.middle.concepts import (
    ACTING, AUDIENCE, DECREE_EVENT, DISCOVERED, HANDLER, HELD, IMPERIAL_PUSH, INTERIM, SECRET,
)
from ming.middle.court import Court
from ming.middle.declaration import Declaration, Unhandled
from ming.middle.outcome import effect, pending, touched
from ming.middle.dispatch import Translation
from ming.middle.records import Asked, Materials
from ming.middle.translate import APPOINTMENT_RULES, FIELD_TABLE
from ming.month_steps.agenda import Task
from ming.month_steps.materials import COST_RULES

FIGURES = "军心民心这类数值化作人情景象。"
UNDERWAY = "到 today 为止还没到、没查清、没散完的，写成还在途、在办，照行期说几时能有回音。"
# Shared by every call that writes to the emperor.
WORDS = """话与账相符：话里写到银两付出收到、官职任免、生死下狱、人在哪里、启程到达有变的，这一件的声明里就有同一笔，数目、日期、官职、所在照回报写；付不足的写实付，没有办成的写没有办成。没有记进声明的变动，话里不写成已经发生。"""
# Shared by every call that declares.
DECLARING = "\n".join((
    f"""声明只用输入规则 allowed_fields 里的字段，嵌套对象照 field_schemas。官职 office、属地 territory、账户 account、财政科目 fiscal、历史剧情事件 historical_event 不许新建。人名、官名、事务名用账本正名；同一桩事沿用已有的事务，不另立一桩。任免、人物状态与启程是各自独立的事实。人事任免、拨款、定罪凭旨意。
facts 的 text 写何人何日做了什么，四十字内；经手人的为难、争执、请求也是事实，挑要紧的记。{FIGURES}
消息和人走路照行期，用 read_records 查 distance。输入 arrivals 是账本记定的本月到达；{UNDERWAY}""",
    APPOINTMENT_RULES, SECRET, HANDLER, ACTING, INTERIM, DISCOVERED, AUDIENCE, DECREE_EVENT, HELD, IMPERIAL_PUSH, COST_RULES,
    json.dumps(FIELD_TABLE, ensure_ascii=False),
))

Item = Annotated[int, Field(description="件的编号：办旨意时是它在 items 里的下标；写天下事时自己从 0 编起。")]
Line = Annotated[str, Field(description="一句话说清办到哪一步，四十字内；天下事五十字内。")]
Detail = Annotated[str, Field(description="详情，一段，一百五十字内；天下事留空。")]
Known = Annotated[Literal["public", "official"], Field(description="谁能知道：public 外间都知道，official 只在衙门里知道。")]
Notes = list[tuple[UUID | tuple[str, str], str, dict[str, Any]]]


@dataclass
class Entry:
    """One worked item and the words told of it, landed as one commit and re-checked wherever it lands."""
    # As the model handed it in: a checked declaration carries ledger keys the check does not read again.
    declaration: Declaration
    decrees: tuple[UUID, ...]
    result: list[dict[str, Any]]
    notes: Notes
    touched: set[tuple[str, str]]
    # The decree it answers, as it stood when it was worked.
    task: Task | None = None
    # Its words are still to be written, by a call of their own, from what was looked up for it.
    waits: bool = False
    looked: list[Asked] = field(default_factory=list[Asked])
    # The last ledger event its words take into account.
    basis: int = 0

    @property
    def decree(self) -> UUID | None:
        return self.task.decree.id if self.task else None

    @property
    def told(self) -> bool:
        """It carries words for the emperor."""
        return any(kind == "desk" for _, kind, _ in self.notes)


def enter(court: Court, entry: Entry, calendar: UUID) -> bool:
    """Land the entry if it still does what its words say."""
    try:
        _, work, result = court.propose(entry.declaration, entry.decrees, calendar)
    except ModelRetry:
        return False
    if effect(result) != effect(entry.result):
        return False
    court.land_item(work, entry.notes)
    return True


@dataclass
class Bench(Materials):
    """One call's items. A refused declaration may be handed in once more (ADR 0165)."""
    numeric: ClassVar[bool] = True
    decrees: tuple[UUID, ...]
    # Turns an item and its words into ledger notes, or explains what is wrong with them.
    note: Callable[[int, dict[str, Any], Declaration], Notes | str]
    deliver: Callable[[int, Entry], None]
    # Checked and not yet handed over: as the model wrote it, as it was read, and its result.
    proposed: dict[int, tuple[str, Declaration, list[dict[str, Any]]]] = field(
        default_factory=dict[int, tuple[str, Declaration, list[dict[str, Any]]]])
    refusals: defaultdict[int, list[Unhandled]] = field(default_factory=lambda: defaultdict(list))
    done: set[int] = field(default_factory=set[int])
    # Items handed over as soon as they are checked; their words are not this call's to write.
    wordless: Collection[int] = ()
    looked: list[Asked] = field(default_factory=list[Asked])

    def query(self, asked: Asked) -> dict[str, object]:
        self.looked.append(asked)
        return super().query(asked)

    def closed(self, item: int) -> str | None:
        if self.decrees and not 0 <= item < len(self.decrees):
            return f"没有这一件，编号只有 0 到 {len(self.decrees) - 1}。"
        return "这一件已经交过了。" if item in self.done else None

    def refuse(self, item: int, text: str, refusal: ModelRetry) -> dict[str, Any]:
        self.refusals[item].append(Unhandled(model_text=text, failure_point=refusal.message))
        self.proposed.pop(item, None)
        return {"refused": json.loads(refusal.message)}

    def propose(self, item: int, text: str, declaration: Declaration | ModelRetry) -> dict[str, Any]:
        spent = "这一件已经改交过一次，仍没有办成；照没有办成写话。" if len(self.refusals[item]) > 1 else None
        if reason := self.closed(item) or spent:
            return {"refused": reason}
        try:
            if isinstance(declaration, ModelRetry):
                raise declaration
            if self.decrees:
                # Whatever is handed in for an item came of that item's decree, numbered or not.
                for part in (*declaration.facts, *declaration.decree_events):
                    part.decree = item if part.decree is None else part.decree
            checked = self.court.propose(declaration, self.decrees, self.court.read.calendar().id)
        except ModelRetry as refusal:
            refused = self.refuse(item, text, refusal)
            if len(self.refusals[item]) == 1:
                return {**refused, "next": "照 action 改过，这一件再交一次。"}
            if item in self.wordless:
                self.hand_over(item, {})
                return {**refused, "next": "已经改交过一次；这一件记作没有办成，接着办下一件。"}
            return {**refused, "next": "已经改交过一次；照没有办成写话。"}
        if item in self.wordless:
            return {**self.land(item, {}, declaration, checked), "result": checked[2]}
        self.proposed[item] = text, declaration, checked[2]
        return {"would_be": checked[2], "note": "账上这一件只有 would_be 这些改动，话里只写这里有的。"}

    def hand_over(self, item: int, words: dict[str, Any]) -> dict[str, Any]:
        if reason := self.closed(item):
            return {"refused": reason}
        text, declaration, seen = self.proposed.get(item, ("", Declaration(facts=[]), []))
        try:
            checked = self.court.propose(declaration, self.decrees, self.court.read.calendar().id)
        except ModelRetry as refusal:
            return self.refuse(item, text, refusal)
        if effect(checked[2]) != effect(seen):
            self.proposed[item] = text, declaration, checked[2]
            return {"refused": "账在核对之后变了，照新的结果重写这段话。", "would_be": checked[2]}
        return self.land(item, words, declaration, checked)

    def land(
        self, item: int, words: dict[str, Any], declaration: Declaration,
        checked: tuple[Declaration, Translation, list[dict[str, Any]]],
    ) -> dict[str, Any]:
        canonical, work, result = checked
        notes = self.note(item, words, canonical)
        if isinstance(notes, str):
            return {"refused": notes}
        if len(self.refusals[item]) > 1:
            # Nothing came of it: what was last handed in, and why it was turned down, lands with the item (ADR 0165).
            notes.append((self.decrees[item] if self.decrees else work.owner.id, "refused", {"result": self.refusals[item][-1].model_dump()}))
        moved = touched(pending(work))
        self.court.land_item(work, notes)
        self.done.add(item)
        self.proposed.pop(item, None)
        self.deliver(item, Entry(declaration, self.decrees, result, notes, moved, looked=self.looked))
        return {"recorded": True}


def handed_in(value: Any) -> tuple[str, Declaration | ModelRetry]:
    """The declaration beside the text the model wrote; a malformed one comes in as its own refusal, so that whichever host carries the
    call it counts against its item (ADR 0165)."""
    text = json.dumps(value, ensure_ascii=False)
    try:
        return text, Declaration.model_validate(value)
    except ValidationError as error:
        return text, ModelRetry(json.dumps([{
            "field": "".join(f"[{part}]" if isinstance(part, int) else f".{part}" for part in found["loc"]).lstrip(".") or "declaration",
            "current": None if found["type"] == "missing" else found["input"], "expected": found["msg"],
            "action": "照 expected 改好这一处，重交整份。",
        } for found in error.errors(include_url=False, include_context=False)], ensure_ascii=False))


async def declare(ctx: RunContext[Bench], item: Item, declaration: Annotated[
    tuple[str, Declaration | ModelRetry], PlainValidator(handed_in, json_schema_input_type=Declaration),
    Field(description="这一件的全部改动：facts、reports、decree_events 按先后写在一份里。"),
]) -> dict[str, Any]:
    """把一件事的全部改动写成一份声明交来核对。回报是照此刻的账办下去的结果；带 recorded 的已经入账、这一件交了，带 would_be 的还没有入账，交话或交件时才入账。"""
    return ctx.deps.propose(item, *declaration)


async def tell(
    ctx: RunContext[Bench], item: Item, line: Line, known: Known, detail: Detail = "",
) -> dict[str, Any]:
    """交话：这一件核过的改动连同这段话一次入账，呈给皇帝，收不回来。没有改动的件直接交话。"""
    return ctx.deps.hand_over(item, {"line": line.strip(), "detail": detail.strip(), "audience": known})


async def report_back(
    ctx: RunContext[Bench], item: Item,
    ask: Annotated[str, Field(description="办下来有须皇帝拿主意的，写这件待裁的题目，二十字内；没有就留空。")] = "",
) -> dict[str, Any]:
    """交一件密令：核过的改动当即入账。不写话，承办人自己写密报。"""
    return ctx.deps.hand_over(item, {"ask": ask.strip()})

