"""Each ruling's and old decree's answer, written once all of the month's are worked (ADR 0167)."""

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
from ming.middle.records import Asked, Materials
from ming.middle.view import FactView
from ming.middle.watch import Watch
from ming.month_steps.agenda import Task
from ming.month_steps.bench import FIGURES, UNDERWAY, Detail, Known, Line
from ming.month_steps.desk import Desk
from ming.month_steps.materials import MATERIAL, came_of, desk_day, linked_rows, within
from ming.month_steps.work import ANSWER, DECREES, material


# Of the forty thousand characters, what the counts of rows left out may take.
ROOM = MATERIAL - 1_000
# How the ledger ties a result to its cause; the row already stands under it.
BOOKKEEPING = {"origin_ref", "date", "discovered", "affair_id", "incumbency_id", "audience", "nominal", "actual", "changes", "month_paid"}


class Echo(StrictModel):
    line: Annotated[Line, StringConstraints(strip_whitespace=True, min_length=1)]
    known: Known
    detail: Annotated[Detail, StringConstraints(strip_whitespace=True)] = Field(default="")


class Echoes:
    agent = Agent(
        name="echo", output_type=PromptedOutput(Echo), deps_type=Materials, retries=1,
        instructions=f"""你把这个月已经办完的一件旨意的结果写给皇帝看，只写输入 item 这一件的回音。他批完奏疏那天是 since，今天是 today，他又坐到案头。事已经办完、入账，你只写话，不改结果，也不替人再办什么。
landed 是一件办下来入账的结果，也就是这一件的声明和回报：done 是落在账上的，asked 是原拟的，limit_reason 是没有办足的缘由；handled 是经办，completed 是办结；一条也没有的，就是没有办成。
month 是这个月公开的各道御批、夜旨和仍在办的旧旨，照办的先后，都已经定了、办了。话里提到别件的事，照那一件的 landed 写：已经定下的人、拨出的银，不写成未定、未拨；没有办成的，照没有办成写。
linked 和 looked_up 是这一件牵涉的人与事此刻在账上的样子。omitted 是没有附上的条数，那几条写了什么你不知道，不拿它们作文章。
{DECREES}
{ANSWER}
{FIGURES}{UNDERWAY}""",
    )

    def __init__(self, court: Court, model: Callable[[], Model]) -> None:
        self.court, self.model = court, model

    async def write(self, inputs: dict[str, Any], watch: Watch) -> dict[str, Any]:
        echo = await ask(self.agent, inputs, Materials(self.court, "open"), self.model(), watch)
        return {"line": echo.line, "detail": echo.detail, "audience": echo.known}


def landed(court: Court, decrees: list[UUID], date: dict[str, Any]) -> dict[UUID, list[dict[str, Any]]]:
    """What the month's work on each decree came to, as the ledger holds it."""
    came: dict[UUID, list[FactView]] = defaultdict(list)
    funded: dict[UUID, UUID] = {}
    for fact in came_of(court, "open", decrees, date, also=("departed", "displaced")):
        decree = UUID(fact.detail["origin_ref"])
        came[decree].append(fact)
        if fact.kind == "changed" and "monthly_funding" in fact.detail["actual"]:
            funded[fact.entity_id] = decree
    # A fund is paid for its first month as it is set up; the payment names the fund, not the decree.
    for fact in court.read.facts("open", entity_id=list(funded), kind="monthly_payment", date=date):
        came[funded[fact.entity_id]].append(fact)
    for fact in court.read.facts("open", entity_id=decrees, kind=("handled", "completed"), date=date):
        came[fact.entity_id].append(fact)
    names = {e.id: (e.kind, e.key) for e in court.read.entities(
        "open", ids=list({fact.entity_id for facts in came.values() for fact in facts} - set(decrees)))}
    return {decree: [result_row(fact, names.get(fact.entity_id, ("decree", ""))) for fact in facts] for decree, facts in came.items()}


def result_row(fact: FactView, name: tuple[str, str]) -> dict[str, Any]:
    detail = fact.detail
    row = {"kind": name[0], "key": name[1], "event": fact.kind, **{k: v for k, v in detail.items() if k not in BOOKKEEPING},
           "asked": detail.get("nominal") if detail.get("nominal") != detail.get("actual") else None, "done": detail.get("actual")}
    return {k: v for k, v in row.items() if v is not None and v != "" and v != {}}


def materials(court: Court, wanted: list[tuple[Task, list[Asked]]], date: dict[str, Any]) -> list[dict[str, Any]]:
    """What each of these answers is written from, read once for them all and as one who knows of no secret decree."""
    worked = [f.entity_id for f in Desk(court, date).facts["worked"] if not f.detail["secret"]]
    texts = {e.id: e.data["text"] for e in court.read.entities("open", ids=worked)}
    came = landed(court, worked, date)
    links = court.read.links([task.decree for task, _ in wanted])
    about = {pair: i for i, pair in court.read.named_entities(
        (kind, key) for task, _ in wanted if task.matter for kind, key in task.matter.about).items()}
    ids = {task.decree.id: [*links[task.decree.id], *(
        about[kind, key] for kind, key in (task.matter.about if task.matter else ()) if (kind, key) in about)] for task, _ in wanted}
    rows = linked_rows(court, (entity for found in ids.values() for entity in found), date, "open")
    reader, looked_up = Materials(court, "open"), dict[str, dict[str, Any]]()
    for asked in (a for _, looked in wanted for a in looked):
        if str(asked) not in looked_up:
            looked_up[str(asked)] = {"kind": asked[0], "key": asked[1], "found": reader.query(asked)}
    given: list[dict[str, Any]] = []
    for task, looked in wanted:
        own = task.decree.id
        inputs: dict[str, Any] = {
            "today": desk_day(date), "since": desk_day(previous_month(date)), "item": material(task),
            "month": [{"text": texts[decree]} for decree in worked if decree != own],
        }
        # Its own results first, then the month's others, then what it is about as that now stands, then what was looked up for it.
        fill(inputs["item"], "landed", came.get(own, []), inputs)
        for other, decree in zip(inputs["month"], (d for d in worked if d != own)):
            fill(other, "landed", came.get(decree, []), inputs)
        fill(inputs, "linked", [rows[i] for i in dict.fromkeys(ids[own]) if i in rows], inputs)
        fill(inputs, "looked_up", [looked_up[name] for name in dict.fromkeys(map(str, looked))], inputs)
        given.append(inputs)
    return given


def fill(target: dict[str, Any], name: str, rows: list[dict[str, Any]], inputs: dict[str, Any]) -> None:
    """Add the rows there is still room for in the whole input, and say how many were left out."""
    target[name] = []
    target[name], left = within(rows, ROOM - len(json.dumps(inputs, ensure_ascii=False)))
    if left:
        target["omitted"] = target.get("omitted", 0) + len(left)
