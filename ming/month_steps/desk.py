"""What one month has put on the emperor's desk, read from the ledger alone."""

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Self
from uuid import UUID

from ming.middle.calendar import previous_month
from ming.middle.reading import Records
from ming.middle.view import FactView


KINDS = ("desk", "matter", "matters_set", "petition", "choice", "worked", "secret_report", "reported", "world_activity")


@dataclass
class Matter:
    """One thing to rule on, with everyone who petitions about it."""
    id: str
    title: str
    signers: list[str]
    about: list[list[str]]
    source: str
    secret: bool
    decree_id: str | None = None
    item_id: str | None = None
    # Signer to the returned petition he redrafts.
    revises: dict[str, str] = field(default_factory=dict[str, str])
    petitions: list[FactView] = field(default_factory=list[FactView])
    answers: dict[str, dict[str, Any]] = field(default_factory=dict[str, dict[str, Any]])

    @property
    def missing(self) -> list[str]:
        written = {p.detail["signer"] for p in self.petitions}
        return [name for name in self.signers if name not in written]

    @property
    def open(self) -> list[FactView]:
        return [p for p in self.petitions if p.detail["id"] not in self.answers]

    @property
    def ruled(self) -> bool:
        return not self.missing and not self.open

    def answered_petitions(self) -> list[dict[str, Any]]:
        """Each with its answer. What a redraft must say is for its signer alone, who writes the one new plan."""
        return [
            {"id": p.detail["id"], "signer": p.detail["signer"], "text": p.detail["text"],
             "answer": {k: answer[k] for k in ("title", "note", "disposition") if (k, answer["disposition"]) != ("note", "returned")}}
            for p in self.petitions for answer in (self.answers[p.detail["id"]],)
        ]

    def presentation(self) -> dict[str, Any]:
        order = {name: index for index, name in enumerate(self.signers)}
        return {
            "id": self.id, "title": self.title, "signers": self.signers, "secret": self.secret, "ruled": self.ruled,
            "petitions": [
                {**petition_view(p), "choice": self.answers.get(p.detail["id"], {}).get("option")}
                for p in sorted(self.petitions, key=lambda p: order[p.detail["signer"]])
            ],
        }


def petition_view(petition: FactView) -> dict[str, Any]:
    return {k: v for k, v in petition.detail.items() if k != "date"}


class Desk:
    def __init__(self, read: Records, date: dict[str, Any]) -> None:
        self.date = date
        self.facts: dict[str, list[FactView]] = defaultdict(list)
        for row in read.month_facts(date, KINDS):
            self.facts[row.kind].append(row)
        self.matters: dict[str, Matter] = {}
        for fact in self.facts["matter"]:
            detail = {k: v for k, v in fact.detail.items() if k != "date"}
            self.matters[detail["id"]] = Matter(**detail)
        for petition in self.facts["petition"]:
            self.matters[petition.detail["matter_id"]].petitions.append(petition)
        for choice in self.facts["choice"]:
            self.matters[choice.detail["matter_id"]].answers[choice.detail["petition_id"]] = choice.detail
        # Only a month opened by a press has a desk to fill; the opening month comes with its own.
        self.opened = read.has_facts(None, "advanced", date=previous_month(date))

    @classmethod
    def current(cls, read: Records) -> Self:
        return cls(read, read.calendar().data)

    @classmethod
    def retain_opening(cls, read: Records) -> bool:
        desk = cls.current(read)
        return desk.opened and not desk.filled

    def section(self, name: str) -> list[FactView]:
        return [f for f in self.facts["desk"] if f.detail["section"] == name]

    @property
    def rumour(self) -> FactView | None:
        return next((f for f in self.facts["reported"] if f.detail.get("section") == "rumour"), None)

    @property
    def unreported(self) -> list[UUID]:
        """Secret errands worked this month whose handler has not answered and has nothing to ask."""
        reported = {UUID(f.detail["item_id"]) for f in self.facts["secret_report"]}
        return [f.entity_id for f in self.facts["worked"]
                if f.detail["secret"] and not f.detail["ask"] and f.entity_id not in reported]

    @property
    def unanswered(self) -> set[UUID]:
        covered = {item for f in self.section("echo") for item in (f.entity_id, *map(UUID, f.detail["folded"]))}
        return {f.entity_id for f in self.facts["worked"] if not f.detail["secret"]} - covered

    @property
    def filled(self) -> bool:
        return not self.opened or bool(
            self.rumour and self.section("waiting") and self.facts["matters_set"] and not self.unreported and not self.unanswered
            and not any(m.missing for m in self.matters.values())
        )

    @property
    def ruled(self) -> bool:
        return all(m.ruled for m in self.matters.values())

    @property
    def closed(self) -> bool:
        return self.filled and self.ruled

    @property
    def pending(self) -> list[FactView]:
        return [p for m in self.matters.values() for p in m.open]

    def find(self, petition_id: str) -> tuple[Matter, FactView] | None:
        return next(((m, p) for m in self.matters.values() for p in m.petitions if p.detail["id"] == petition_id), None)
