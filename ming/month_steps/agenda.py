"""Business items due across an advance, and the court's ordered fronts."""

from collections import Counter
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from pydantic import Field
from pydantic_ai import Agent, PromptedOutput, RunContext

from ming.middle.court import Court
from ming.middle.declaration import StrictModel
from ming.middle.reading import in_month
from ming.middle.records import Materials, read_records
from ming.middle.rules import fail
from ming.middle.view import EntityView
from ming.month_steps.desk import Desk, Matter


class History:
    def __init__(self, events: list[dict[str, Any]]) -> None:
        self.events = events

    def latest(self, kind: str, date: dict[str, Any]) -> dict[str, Any] | None:
        return next((e for e in reversed(self.events) if e["kind"] == kind and in_month(e["detail"], date)), None)


@dataclass
class Task:
    entity: EntityView
    kind: Literal["御批", "夜旨", "事务", "天下事"]
    matter: Matter | None = None
    verdict: dict[str, Any] | None = None
    backing: dict[str, Any] | None = None
    origin: EntityView | None = None
    after: tuple[UUID, ...] = ()

    @property
    def secret(self) -> bool:
        return bool(self.origin or self.entity.data.get("secret"))

    def outline(self) -> dict[str, Any]:
        data = self.entity.data
        return {"id": str(self.entity.id), "key": self.entity.key, "kind": self.kind, "secret": self.secret,
                "text": self.entity.key if self.kind == "事务" else data["text"],
                **{k: data[k] for k in ("theater", "region", "monthly_funding", "interim", "endorsements") if data.get(k)},
                **({"summary": data["text"]} if self.kind == "事务" and "text" in data else {}),
                **({"verdict": self.verdict["verdict"]} if self.verdict else {}),
                **({"about": self.matter.about} if self.matter else {})}

    def material(self) -> dict[str, Any]:
        matter = self.matter
        return {
            **self.outline(), "after": list(map(str, self.after)),
            **({"handler": (self.origin or self.entity).data["handler"]} if self.secret else {}),
            **({"order": self.origin.data["text"]} if self.origin else {}),
            **({"petitions": [
                {"signer": p.detail["signer"], "text": p.detail["text"],
                 "answer": {k: matter.answers[p.detail["id"]][k] for k in ("title", "note")}}
                for p in matter.petitions
            ]} if matter else {}),
            **({"verdict": self.verdict} if self.verdict else {}),
            **({"endorsed": self.backing} if self.backing else {}),
        }


def agenda(court: Court, closing: Desk, desk: Desk) -> list[Task]:
    done = {f.entity_id for f in desk.facts["worked"]}
    decrees = [d for d in court.read.month_decrees(closing.date) if d.id not in done]
    events = court.read.decree_events([d.id for d in decrees], ("decreed", "ruled", "deliberation", "endorsed"))
    due: list[tuple[int, Task]] = []
    for decree in decrees:
        history = History(events[decree.id])
        ruled, issued, verdict, backing = (history.latest(kind, closing.date) for kind in ("ruled", "decreed", "deliberation", "endorsed"))
        start = ruled or issued
        assert start is not None
        task = Task(decree, "御批" if ruled else "夜旨", closing.matters[ruled["detail"]["matter_id"]] if ruled else None)
        if backing:
            task.backing = backing["detail"]
            task.verdict = next(e["detail"] for e in history.events if e["kind"] == "deliberation")
        if verdict:
            task.verdict = verdict["detail"]
        due.append((start["position"], task))
    affairs = court.read.active_affairs(closing.date, done)
    orders = court.read.secret_orders([a.id for a in affairs])
    return [task for _, task in sorted(due)] + [Task(a, "事务", origin=orders.get(a.id)) for a in affairs]


class Order(StrictModel):
    id: UUID
    after: list[UUID] = Field(default_factory=list[UUID], description="本线共用财源、正职、御定次序或因果相依，须先交成的前项 ID。")


class FrontPlan(StrictModel):
    fronts: list[list[Order]]
    activity: str = Field(default="", description="另有皇帝未过问而须推演的天下事，写题纲并把 world_id 排入相应线；没有留空。")


@dataclass
class Planning(Materials):
    items: dict[UUID, Task]
    world_id: UUID | None


planner = Agent(
    name="front_plan", deps_type=Planning, tools=[read_records], output_type=PromptedOutput(FrontPlan), retries=1,
    instructions="按 items 的稳定 id 排出有序战线，每件恰好一次。同战区、同事务因果相关、可能同争紧张库款（含未定金额）、同争正职或有御定先后的一起顺序办，按旨意和题纲先后列明 after。无关的分线并行。不替外廷改判。天下事仅有实际要办的才列，按牵涉归线；无 world_id 不另列。只规划，不办理，必要时 read_records 查账。",
)


@planner.output_validator
def ordered(ctx: RunContext[Planning], plan: FrontPlan) -> FrontPlan:
    expected = set(ctx.deps.items)
    if plan.activity.strip() and ctx.deps.world_id:
        expected.add(ctx.deps.world_id)
    ids = [item.id for front in plan.fronts for item in front]
    if Counter(ids) != Counter(expected) or bool(plan.activity.strip()) != (ctx.deps.world_id in ids):
        fail("fronts", list(map(str, ids)), list(map(str, expected)), "每件一次，不添不漏，天下事有题才排。")
    for front in plan.fronts:
        earlier: set[UUID] = set()
        for item in front:
            if not earlier.issuperset(item.after):
                fail("after", list(map(str, item.after)), list(map(str, earlier)), "相依同线，前项排在前面。")
            earlier.add(item.id)
    return plan
