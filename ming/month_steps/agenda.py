"""Business items due across an advance, partitioned into independent fronts in pure code."""

from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from ming.middle.court import Court
from ming.middle.view import EntityView
from ming.month_steps.desk import Desk, Matter

CENTRAL_REGIONS = frozenset(("北直隶",))
THEATER_ROOTS = ("辽东", "京畿")
MAX_FRONT = 4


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


def _top_region(raw: Any) -> str:
    if not isinstance(raw, str):
        return str(raw)
    return raw.split(" / ", 1)[0].strip()


def _task_pairs(task: Task, linked_pairs: dict[UUID, tuple[str, str]]) -> list[tuple[str, str]]:
    pairs = list(linked_pairs.values())
    if task.matter:
        pairs.extend((kind, key) for kind, key in task.matter.about)
    return pairs


def _theater_anchor(theater: Any) -> str:
    if not isinstance(theater, str):
        return f"t:{theater}"
    root = next((name for name in THEATER_ROOTS if theater.startswith(name)), theater)
    return f"t:{root}"


def _army_anchor(pairs: list[tuple[str, str]], armies: dict[str, tuple[str | None, str | None]]) -> str | None:
    for kind, key in sorted(pairs):
        if kind == "army" and key in armies:
            theater, station = armies[key]
            if theater:
                return _theater_anchor(theater)
            if station and _top_region(station) not in CENTRAL_REGIONS:
                return f"r:{_top_region(station)}"
    return None


def _task_anchor(
    task: Task, linked_pairs: dict[UUID, tuple[str, str]], region_names: list[str],
    armies: dict[str, tuple[str | None, str | None]],
) -> str:
    data = task.entity.data
    if task.kind == "事务":
        if theater := data.get("theater"):
            return _theater_anchor(theater)
        if region := data.get("region"):
            return f"r:{_top_region(region)}"
    pairs = _task_pairs(task, linked_pairs)
    if found := _army_anchor(pairs, armies):
        return found
    specific = sorted({
        _top_region(key) for kind, key in pairs
        if kind == "region" and _top_region(key) not in CENTRAL_REGIONS
    })
    if specific:
        return f"r:{specific[0]}"
    for kind, key in pairs:
        if kind == "territory":
            match = next((name for name in region_names if key.startswith(name) and name not in CENTRAL_REGIONS), None)
            if match:
                return f"r:{match}"
    return "court"


def _pack_fronts(group: list[Task], links: dict[UUID, dict[UUID, tuple[str, str]]]) -> list[dict[UUID, Task]]:
    if len(group) <= MAX_FRONT:
        return [{t.entity.id: t for t in group}]
    # Keep tasks sharing a linked affair, account, or army together when splitting oversized buckets.
    parent = {t.entity.id: t.entity.id for t in group}

    def find(node: UUID) -> UUID:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    owners: dict[tuple[str, str], UUID] = {}
    for task in group:
        refs = {pair for pair in _task_pairs(task, links[task.entity.id]) if pair[0] in ("affair", "account", "army")}
        if task.kind == "事务":
            refs.add(("affair", task.entity.key))
        for ref in refs:
            if ref in owners:
                parent[find(task.entity.id)] = find(owners[ref])
            else:
                owners[ref] = task.entity.id
    clusters: dict[UUID, list[Task]] = defaultdict(list)
    for task in group:
        clusters[find(task.entity.id)].append(task)
    packed: list[dict[UUID, Task]] = []
    current: dict[UUID, Task] = {}
    for cluster in sorted(clusters.values(), key=len, reverse=True):
        if len(cluster) > MAX_FRONT:
            for start in range(0, len(cluster), MAX_FRONT):
                packed.append({t.entity.id: t for t in cluster[start:start + MAX_FRONT]})
            continue
        if current and len(current) + len(cluster) > MAX_FRONT:
            packed.append(current)
            current = {}
        current.update({t.entity.id: t for t in cluster})
    if current:
        packed.append(current)
    return packed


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
        armies = {
            e.key: (e.data.get("theater"), e.data.get("station_region"))
            for e in court.read.entities("world", kind="army")
        }
        affair_keys = {t.entity.key: t.entity.id for t in tasks if t.kind == "事务"}
        by_id = {t.entity.id: t for t in tasks}
        buckets: dict[str, list[Task]] = defaultdict(list)
        for task in tasks:
            if task.kind == "事务":
                key = _task_anchor(task, links[task.entity.id], regions, armies)
            else:
                direct = sorted(
                    affair_keys[name] for kind, name in _task_pairs(task, links[task.entity.id])
                    if kind == "affair" and name in affair_keys
                )
                owner = by_id[direct[0]] if direct else task
                key = _task_anchor(owner, links[owner.entity.id], regions, armies)
            buckets[key].append(task)
        for group in buckets.values():
            fronts.extend(_pack_fronts(group, links))
    if activity:
        world = Task(calendar.model_copy(update={"data": {"text": "推演本月皇帝未过问的天下事。"}}), "天下事")
        fronts.append({calendar.id: world})
    return fronts
