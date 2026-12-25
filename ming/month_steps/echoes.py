"""Each open decree's answer, written by a call of its own once it is worked (ADR 0167)."""

import json
from collections import defaultdict
from collections.abc import Callable
from typing import Annotated, Any
from uuid import UUID

from pydantic import Field, StringConstraints
from pydantic_ai import Agent, PromptedOutput
from pydantic_ai.models import Model

from ming.middle.calendar import previous_month
from ming.middle.court import Court
from ming.middle.declaration import StrictModel
from ming.middle.invoke import ask
from ming.middle.outcome import figures
from ming.middle.record_pages import RecordScope
from ming.middle.records import Asked, Materials
from ming.middle.view import EntityView
from ming.middle.watch import Watch
from ming.month_steps.agenda import History, Task
from ming.month_steps.bench import FIGURES, UNDERWAY, WORDS, Detail, Known, Line
from ming.month_steps.desk import Desk
from ming.month_steps.materials import MATERIAL, came_of, desk_day, linked_rows, within
from ming.month_steps.petitions import ruling
from ming.month_steps.work import DECREES, KINDS, material


# Of the forty thousand characters, what the counts of rows left out may take.
ROOM = MATERIAL - 1_000


class Echo(StrictModel):
    line: Annotated[Line, StringConstraints(strip_whitespace=True, min_length=1)]
    known: Known
    detail: Annotated[Detail, StringConstraints(strip_whitespace=True)] = Field(default="")


class Echoes:
    agent = Agent(
        name="echo", output_type=PromptedOutput(Echo), deps_type=Materials, retries=1,
        instructions=f"""你把这个月已经办完的一件旨意的结果写给皇帝看，只写输入 item 这一件的回音。他批完奏疏那天是 since，今天是 today，他又坐到案头。事已经办完、入账，你只写话，不改结果，也不替人再办什么。
landed 是一件办下来入账的结果，也就是这一件的声明和回报：changes 是账上改成了什么，asked 是原拟付的银，paid、received 是实付、实收，limit_reason 是没有付足的缘由；handled 是经办，completed 是办结。御批、夜旨一条也没有的，就是没有办成；带 ruling 的看 ruling；旧旨一条也没有的，是这个月没有新的动静，此前办到哪一步，不由此推断；item 带 unhandled 而一条也没有的，仍是没有办成。
month 是这个月公开的各道御批、夜旨和仍在办的旧旨，照办的先后，都已经定了、办了。话里提到别件的事，照那一件的 landed 写：已经定下的人、拨出的银，不写成未定、未拨；没有办成的，照没有办成写。带 ruling 的，是外廷封驳之后皇帝再批的处置：收回、留中的没有颁行，本来就不办。
linked 和 looked_up 是这一件牵涉的人与事此刻在账上的样子。omitted 是没有附上的条数，那几条写了什么你不知道，不拿它们作文章。
{DECREES}
一定要有一句话给皇帝：没有新的变动，也照实说办到哪一步。
unhandled 的旧旨，到 since 为止没有人经办：话里先照实说上月没有办成，再说这个月办到哪一步。
话由经手的人自己回，口气随他的性情、官守和处境，让人一看就知道是谁在说；line 一句话说清办到哪一步，detail 写详情，只写 today 以前京里已经知道的。
{WORDS}
{FIGURES}{UNDERWAY}""",
    )

    def __init__(self, court: Court, model: Callable[[], Model]) -> None:
        self.court, self.model = court, model

    async def write(self, inputs: dict[str, Any], watch: Watch) -> dict[str, Any]:
        echo = await ask(self.agent, inputs, Materials(self.court, "open"), self.model(), watch)
        return {"line": echo.line, "detail": echo.detail, "audience": echo.known}


def landed(court: Court, decrees: list[UUID], date: dict[str, Any]) -> dict[UUID, list[dict[str, Any]]]:
    """What the month's work on each decree came to, as the ledger holds it."""
    facts = [(UUID(fact.detail["origin_ref"]), fact) for fact in came_of(
        court, "open", decrees, date, also=("departed", "appointed", "displaced", "handled", "completed"))]
    # A fund set up is paid for its first month in the same landing. The payment names the landing; the month's settlement names nothing.
    funds: dict[UUID, UUID | None] = {fact.entity_id: None for _, fact in facts if "monthly_funding" in fact.detail.get("changes", ())}
    for fact in court.read.facts("open", entity_id=list(funds), kind=("changed", "monthly_payment"), date=date):
        if "monthly_funding" in fact.detail.get("changes", ()):
            funds[fact.entity_id] = UUID(fact.detail["origin_ref"])
        elif fact.kind == "monthly_payment" and "origin_ref" in fact.detail and (decree := funds[fact.entity_id]):
            facts.append((decree, fact))
    names = {e.id: (e.kind, e.key) for e in court.read.entities("open", ids=list({fact.entity_id for _, fact in facts}))}
    came: dict[UUID, list[dict[str, Any]]] = defaultdict(list)
    for decree, fact in facts:
        kind, key = names.get(fact.entity_id, ("", ""))
        if (said := figures(fact.kind, key, fact.detail)) is not None:
            row = {"kind": kind, "key": key, "event": fact.kind, "text": fact.detail.get("text"), **said,
                   "changes": {field: value for field, value in fact.detail.get("changes", {}).items() if field != "taels"}}
            came[decree].append({name: value for name, value in row.items() if value not in (None, "", {})})
    return came


def materials(court: Court, wanted: list[tuple[Task, list[Asked]]], date: dict[str, Any]) -> list[dict[str, Any]]:
    """What each of these answers is written from, read once for them all and as one who knows of no secret decree."""
    worked = [f.entity_id for f in Desk(court, date).facts["worked"] if not f.detail["secret"]]
    events = court.read.decree_events(worked, ("ruled", "decreed"))
    month = {e.id: decreed(e, History(events[e.id]), previous_month(date)) for e in court.read.entities("open", ids=worked)}
    came = landed(court, worked, date)
    links = court.read.links([task.decree for task, _ in wanted])
    about = {pair: i for i, pair in court.read.named_entities(
        (kind, key) for task, _ in wanted if task.matter for kind, key in task.matter.about).items()}
    ids = {task.decree.id: [*links[task.decree.id], *(
        about[kind, key] for kind, key in (task.matter.about if task.matter else ()) if (kind, key) in about)] for task, _ in wanted}
    rows = linked_rows(court, (entity for found in ids.values() for entity in found), date, "open")
    looked_up = look_up(court, [asked for _, looked in wanted for asked in looked])
    given: list[dict[str, Any]] = []
    for task, looked in wanted:
        own = task.decree.id
        inputs: dict[str, Any] = {
            "today": desk_day(date), "since": desk_day(previous_month(date)), "item": material(task),
            "month": [{**month[decree]} for decree in worked if decree != own],
        }
        # Its own results first, then the month's others, then what it is about as that now stands, then what was looked up for it.
        fill(inputs["item"], "landed", came.get(own, []), inputs)
        for other, decree in zip(inputs["month"], (d for d in worked if d != own)):
            fill(other, "landed", came.get(decree, []), inputs)
        fill(inputs, "linked", [rows[i] for i in dict.fromkeys(ids[own]) if i in rows], inputs)
        fill(inputs, "looked_up", [looked_up[name] for name in dict.fromkeys(str(one) for asked in looked for one in each(asked)) if name in looked_up], inputs)
        given.append(inputs)
    return given


def decreed(decree: EntityView, history: History, date: dict[str, Any]) -> dict[str, Any]:
    disposed = ruling(history, date)
    return {"kind": KINDS[history.kind(date)], "text": decree.data["text"], **({"ruling": disposed} if disposed else {})}


def each(asked: Asked) -> list[Asked]:
    """The same lookup name by name; a page of several names is no place in any one of them."""
    kind, key, date, _ = asked
    return [(kind, name, date, RecordScope()) for name in key] if isinstance(key, list) and len(key) > 1 else [asked]


def look_up(court: Court, asked: list[Asked]) -> dict[str, dict[str, Any]]:
    """What was looked up, read again as one who knows of no secret decree; what he would not find is not even named."""
    reader, found = Materials(court, "open"), dict[str, dict[str, Any]]()
    for name, one in {str(one): one for several in asked for one in each(several)}.items():
        page = reader.query(one)
        if "status" not in page or "entities" in page:
            found[name] = {"kind": one[0], "key": one[1], "found": page}
    return found


def echo(task: Task, words: dict[str, Any]) -> tuple[UUID, str, dict[str, Any]]:
    return task.decree.id, "desk", {
        "section": "echo", **words, "text": words["line"] + words["detail"],
        "title": task.matter.title if task.matter else "",
    }


def fill(target: dict[str, Any], name: str, rows: list[dict[str, Any]], inputs: dict[str, Any]) -> None:
    """Add the rows there is still room for in the whole input, and say how many were left out."""
    target[name] = []
    target[name], left = within(rows, ROOM - len(json.dumps(inputs, ensure_ascii=False)))
    if left:
        target["omitted"] = target.get("omitted", 0) + len(left)
