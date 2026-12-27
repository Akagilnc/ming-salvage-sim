"""Business items due across an advance, partitioned into independent fronts in pure code."""

from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from ming.middle.court import Court
from ming.middle.view import EntityView
from ming.month_steps.desk import Desk, Matter

CENTRAL_REGIONS = frozenset(("北直隶",))
MAX_FRONT = 6


@dataclass
class Task:
    entity: EntityView
    kind: Literal["御批", "夜旨", "事务", "天下事"]
    matter: Matter | None = None
    verdict: dict[str, Any] | None = None
    backing: dict[str, Any] | None = None
    origin: EntityView | None = None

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
                **({"about": self.matter.about, "matter_id": self.matter.id} if self.matter else {}),
                **({"source_item": self.matter.item_id, "decree_id": self.matter.decree_id} if self.matter and self.matter.secret else {})}

    def material(self) -> dict[str, Any]:
        matter = self.matter
        return {
            **self.outline(),
            **({"handler": (self.origin or self.entity).data["handler"]} if self.secret else {}),
            **({"order": self.origin.data["text"]} if self.origin else {}),
            **({"petitions": [
                {"id": p.detail["id"], "signer": p.detail["signer"], "text": p.detail["text"],
                 "answer": {k: matter.answers[p.detail["id"]][k] for k in ("title", "note", "disposition")}}
                for p in matter.petitions
            ]} if matter else {}),
            **({"verdict": self.verdict} if self.verdict else {}),
            **({"endorsed": self.backing} if self.backing else {}),
        }


def agenda(court: Court, closing: Desk, desk: Desk) -> list[Task]:
    done = {f.entity_id for f in desk.facts["worked"]}
    decrees = [d for d in court.read.month_decrees(closing.date) if d.id not in done]
    events = court.read.decree_events([d.id for d in decrees], closing.date)
    due: list[tuple[int, Task]] = []
    for decree in decrees:
        history = events[decree.id]
        ruled, issued, verdict, backing = (history.get(kind) for kind in ("ruled", "decreed", "deliberation", "endorsed"))
        start = ruled or issued
        assert start is not None
        task = Task(decree, "御批" if ruled else "夜旨", closing.matters[ruled["detail"]["matter_id"]] if ruled else None)
        if backing:
            task.backing = backing["detail"]
            task.verdict = history["prior"]["detail"]
        if verdict:
            task.verdict = verdict["detail"]
        due.append((start["position"], task))
    affairs = court.read.active_affairs(closing.date, done)
    orders = court.read.secret_orders([a.id for a in affairs])
    return [task for _, task in sorted(due)] + [Task(a, "事务", origin=orders.get(a.id)) for a in affairs]


def _top_region(raw: str) -> str:
    return raw.split(" / ", 1)[0].strip()


def _task_anchor(task: Task, linked_pairs: dict[UUID, tuple[str, str]], region_names: list[str]) -> str:
    data = task.entity.data
    if task.kind == "事务":
        if theater := data.get("theater"):
            return f"t:{theater}"
        if region := data.get("region"):
            return f"r:{_top_region(region)}"
    pairs = list(linked_pairs.values())
    if task.matter:
        pairs.extend((kind, key) for kind, key in task.matter.about)
    specific = sorted({
        _top_region(key) for kind, key in pairs
        if kind == "region" and _top_region(key) not in CENTRAL_REGIONS
    })
    if specific:
        return f"r:{specific[0]}"
    territories = [key for kind, key in pairs if kind == "territory"]
    for territory in territories:
        match = next((name for name in region_names if territory.startswith(name) and name not in CENTRAL_REGIONS), None)
        if match:
            return f"r:{match}"
    return "court"


def partition_fronts(
    court: Court, tasks: list[Task], calendar: EntityView, activity: bool,
) -> list[dict[UUID, Task]]:
    """Group causally linked affairs/theaters together in pure code; run unrelated fronts in parallel."""
    fronts: list[dict[UUID, Task]] = []
    if tasks:
        links = court.read.links([t.entity for t in tasks])
        regions = sorted({
            _top_region(e.key) for e in court.read.entities("world", kind="region")
        }, key=len, reverse=True)
        # Keep every task sharing a direct affair ID in the same bucket; group the rest by primary theater/region.
        affair_keys = {t.entity.key: t.entity.id for t in tasks if t.kind == "事务"}
        buckets: dict[str, list[Task]] = defaultdict(list)
        for task in tasks:
            if task.kind == "事务":
                key = _task_anchor(task, links[task.entity.id], regions)
            else:
                direct = sorted(affair_keys[name] for kind, name in links[task.entity.id].values() if kind == "affair" and name in affair_keys)
                if direct:
                    owner = next(t for t in tasks if t.entity.id == direct[0])
                    key = _task_anchor(owner, links[owner.entity.id], regions)
                else:
                    key = _task_anchor(task, links[task.entity.id], regions)
            buckets[key].append(task)
        for group in buckets.values():
            if len(group) <= MAX_FRONT:
                fronts.append({t.entity.id: t for t in group})
                continue
            # Split an oversized theater bucket cleanly without breaking individual task entries.
            for start in range(0, len(group), MAX_FRONT):
                chunk = group[start:start + MAX_FRONT]
                fronts.append({t.entity.id: t for t in chunk})
    if activity:
        world = Task(calendar.model_copy(update={"data": {"text": "推演本月皇帝未过问的天下事。"}}), "天下事")
        fronts.append({calendar.id: world})
    return fronts
