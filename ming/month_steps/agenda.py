"""What still has to be worked for a month: always a decree, always derived from the ledger."""

from collections.abc import Collection
from dataclasses import dataclass
from itertools import takewhile
from math import inf
from typing import Any, Literal
from uuid import UUID

from ming.middle.calendar import next_month, previous_month
from ming.middle.court import Court
from ming.middle.reading import in_month
from ming.middle.view import EntityView
from ming.month_steps.desk import Desk, Matter


EVENTS = ("decreed", "deliberation", "ruled", "endorsed", "worked", "handled", "unhandled")


type Kind = Literal["ruling", "night", "old"]


@dataclass
class Task:
    decree: EntityView
    kind: Kind
    # The ledger event that made it due; tasks are worked in this order.
    position: int
    # Whatever happens to it, the emperor is told.
    owed: bool
    matter: Matter | None
    verdict: dict[str, Any] | None
    recent: list[str]
    # Last month came and went without anyone taking it up.
    unhandled: bool = False

    @property
    def secret(self) -> bool:
        return self.decree.data["secret"]

    @property
    def refused(self) -> bool:
        """The court turned it back, so it is not in force."""
        return self.verdict is not None and self.verdict["verdict"] != "准"


@dataclass
class Agenda:
    closing: dict[str, Any]
    # All it was drawn up from: the month's decrees and every older one still open.
    decrees: list[EntityView]
    tasks: list[Task]
    # Decrees the outer court has still to review, with the autograph that sends one back.
    unreviewed: list[tuple[EntityView, dict[str, Any] | None]]
    # Where the first ruling the court is still reviewing stands; nothing due after it, nor an old decree touching it, goes ahead of it.
    held: float = inf

    def ready(self, passed: Collection[UUID]) -> list[Task]:
        """The next call: one ruling or night decree with the old ones that follow it, or the old ones due before any."""
        due = sorted((t for t in self.tasks if t.position < self.held and t.decree.id not in passed),
                     key=lambda t: (t.position, t.kind == "old"))
        return due[:1] + list(takewhile(lambda t: t.kind == "old", due[1:]))

    def worked(self, passed: Collection[UUID]) -> bool:
        """Every ruling and every old decree has been worked; the nights may still go on."""
        return self.held == inf and all(t.decree.id in passed for t in self.tasks if t.kind != "night")


class History:
    """One decree's own events, latest of each kind."""

    def __init__(self, events: list[dict[str, Any]]) -> None:
        self.events = events

    def latest(self, kind: str, date: dict[str, Any]) -> dict[str, Any] | None:
        return next((e for e in reversed(self.events) if e["kind"] == kind and in_month(e["detail"], date)), None)

    def kind(self, date: dict[str, Any]) -> Kind:
        """Ruled on the desk that month, issued at night in it, or older than either."""
        return "ruling" if self.latest("ruled", date) else "night" if self.latest("decreed", date) else "old"


def agenda(court: Court, desk: Desk) -> Agenda:
    """Rulings and night decrees of the desk's month, and every older decree still open."""
    decrees = court.read.month_decrees(desk.date)
    result = Agenda(desk.date, decrees, [], [])
    events = court.read.decree_events([d.id for d in decrees], EVENTS)
    old: list[tuple[EntityView, History]] = []
    for decree in decrees:
        history = History(events[decree.id])
        if history.latest("worked", next_month(desk.date)):
            continue
        kind, ruled = history.kind(desk.date), history.latest("ruled", desk.date)
        verdict, backing = (history.latest(kind, desk.date) for kind in ("deliberation", "endorsed"))
        if kind == "old":
            old.append((decree, history))
            continue
        decision = backing["detail"]["decision_key"] if backing else None
        reviewed = verdict is not None and verdict["detail"]["decision_key"] == decision
        needs_review = decision is not None if ruled else bool(decree.data.get("deliberator"))
        if needs_review and not reviewed:
            result.unreviewed.append((decree, {
                "endorsed": backing["detail"],
                "reconsider": next(e["detail"] for e in history.events if e["kind"] == "deliberation"),
            } if backing else None))
            if ruled:
                result.held = min(result.held, ruled["position"])
            continue
        start = ruled or (verdict if needs_review else history.latest("decreed", desk.date))
        assert start is not None
        result.tasks.append(Task(
            decree, kind, start["position"], True,
            desk.matters[ruled["detail"]["matter_id"]] if ruled else None,
            verdict["detail"] if verdict and needs_review else None, [],
        ))
    result.tasks.extend(old_tasks(court, desk, old, {
        event["detail"]["matter_id"]: event["position"]
        for rows in events.values() for event in rows if event["kind"] == "ruled" and in_month(event["detail"], desk.date)
    }))
    return result


def old_tasks(
    court: Court, desk: Desk, old: list[tuple[EntityView, History]], ruled: dict[str, int],
) -> list[Task]:
    """An old decree touching a matter on the desk waits for it, and follows it."""
    if not old:
        return []
    start = court.read.position(kind=("petition", "desk"), date=desk.date)
    links = court.read.links([decree for decree, _ in old]) if desk.matters else {}
    about = {m.id: {(kind, key) for kind, key in m.about} for m in desk.matters.values()}
    months = (previous_month(desk.date), desk.date)
    tasks: list[Task] = []
    for decree, history in old:
        linked = set(links.get(decree.id, {}).values())
        related = [m for m in desk.matters.values() if m.decree_id == str(decree.id) or about[m.id] & linked]
        if any(m.id not in ruled for m in related):
            continue
        unhandled = history.latest("unhandled", desk.date) is not None
        tasks.append(Task(
            decree, "old", max([start, *(ruled[m.id] for m in related)]), decree.data["secret"] or unhandled, None, None,
            [e["detail"]["text"] for e in history.events
             if e["kind"] == "handled" and any(in_month(e["detail"], month) for month in months)], unhandled,
        ))
    return tasks
