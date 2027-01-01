"""Business items due across an advance, partitioned into independent fronts in pure code."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from ming.middle.court import Court
from ming.middle.view import EntityView, without_options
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

    def public_order(self) -> dict[str, str]:
        order = {k: v for k, v in self.outline().items() if k in ("text", "verdict")}
        if self.matter and self.matter.decree_id == str(self.entity.id):
            order["ruling"] = next(iter(self.matter.answers.values()))["title"]
        return order

    def material(self) -> dict[str, Any]:
        matter = self.matter
        return {
            **self.outline(),
            **({"handler": (self.origin or self.entity).data["handler"]} if self.secret else {}),
            **({"order": self.origin.data["text"]} if self.origin else {}),
            **({"petitions": matter.answered_petitions()} if matter else {}),
            **({"verdict": without_options(self.verdict)} if self.verdict else {}),
            **({"endorsed": self.backing} if self.backing else {}),
        }


def agenda(court: Court, closing: Desk, done: set[UUID]) -> list[Task]:
    decrees = court.read.month_decrees(closing.date)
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


def _task_pairs(
    task: Task, linked: dict[UUID, tuple[str, str]], regions: list[str],
    armies: dict[str, tuple[str | None, str | None]],
) -> list[tuple[str, str]]:
    pairs = list(linked.values())
    if task.matter:
        pairs.extend((kind, key) for kind, key in task.matter.about)
    # A decree can name people without any structured geographic or military link.
    if not any(kind in ("army", "affair", "region", "territory") for kind, _ in pairs):
        text = task.entity.data.get("text", "")
        pairs.extend(("army", key) for key in armies if key in text or (key == "蓟镇兵" and "蓟镇" in text))
        pairs.extend(("region", key) for key in regions if key in text)
    if task.kind == "事务":
        pairs.append(("affair", task.entity.key))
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
    group: list[Task], pairs: list[tuple[str, str]], region_names: list[str],
    armies: dict[str, tuple[str | None, str | None]],
) -> str:
    for task in group:
        if task.kind == "事务":
            if theater := task.entity.data.get("theater"):
                return _theater_anchor(theater)
            if region := task.entity.data.get("region"):
                return f"r:{_top_region(region)}"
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
            match = next((name for name in region_names if key.startswith(name)), None)
            if match:
                return f"r:{match}"
    return "court"


def _clusters(
    group: list[Task], pairs: dict[UUID, list[tuple[str, str]]], kinds: tuple[str, ...],
    subjects: set[str] | None = None,
) -> list[list[Task]]:
    parent = {t.entity.id: t.entity.id for t in group}

    def find(node: UUID) -> UUID:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    links: dict[tuple[str, str], list[UUID]] = defaultdict(list)
    for task in group:
        for kind, key in pairs[task.entity.id]:
            if kind in kinds or (kind == "person" and subjects and key in subjects):
                links[kind, key].append(task.entity.id)

    # Preserve strong links first. A shared person cannot pull an oversized chain together.
    sizes = dict.fromkeys(parent, 1)
    for kind, key in sorted(links, key=lambda ref: ref[0] == "person"):
        roots = list(dict.fromkeys(find(item) for item in links[kind, key]))
        size = sum(sizes[root] for root in roots)
        if kind == "person" and size > MAX_FRONT:
            continue
        sizes[roots[0]] = size
        for root in roots[1:]:
            parent[root] = roots[0]
    clusters: dict[UUID, list[Task]] = defaultdict(list)
    for task in group:
        clusters[find(task.entity.id)].append(task)
    return list(clusters.values())


def _pack_fronts(clusters: list[list[Task]]) -> list[dict[UUID, Task]]:
    packed: list[dict[UUID, Task]] = []
    current: dict[UUID, Task] = {}
    for cluster in sorted(clusters, key=len, reverse=True):
        if current and len(current) + len(cluster) > MAX_FRONT:
            packed.append(current)
            current = {}
        current.update({t.entity.id: t for t in cluster})
    if current:
        packed.append(current)
    return packed


def world_front(calendar: EntityView) -> dict[UUID, Task]:
    return {calendar.id: Task(calendar.model_copy(update={"data": {"text": "推演本月皇帝未过问的天下事。"}}), "天下事")}


def partition_fronts(court: Court, tasks: list[Task]) -> tuple[list[dict[UUID, Task]], list[dict[str, Any]]]:
    """Group causally linked affairs/theaters together in pure code; run unrelated fronts in parallel."""
    if not tasks:
        return [], []
    links = court.read.links([t.entity for t in tasks])
    rows = court.read.entities("world", kind="region")
    regions = sorted({_top_region(e.key) for e in rows} - CENTRAL_REGIONS, key=len, reverse=True)
    armies = {
        e.key: (e.data.get("theater"), e.data.get("station_region"))
        for e in court.read.entities("world", kind="army")
    }
    pairs = {t.entity.id: _task_pairs(t, links[t.entity.id], regions, armies) for t in tasks}
    counts = Counter(key for refs in pairs.values() for kind, key in set(refs) if kind == "person")
    subjects = {key for key, count in counts.items() if 2 <= count <= MAX_FRONT}
    global_kinds = ("affair", "army")
    buckets: dict[str, list[Task]] = defaultdict(list)
    for group in _clusters(tasks, pairs, global_kinds):
        refs = [ref for t in group for ref in pairs[t.entity.id]]
        buckets[_task_anchor(group, refs, regions, armies)].extend(group)
    fronts = [front for bucket in buckets.values()
              for front in _pack_fronts(_clusters(bucket, pairs, (*global_kinds, "account"), subjects))]
    return fronts, court.read.provincial_fiscal(rows)
