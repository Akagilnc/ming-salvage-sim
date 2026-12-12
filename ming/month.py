"""Month user: fill the first missing durable product on one monthly timeline."""

import asyncio
from collections.abc import Callable
from typing import Any
from uuid import UUID

from pydantic_ai.models import Model

from ming.middle.court import Court
from ming.middle.invoke import TextUpdate, gather_or_raise
from ming.middle.view import EntityView, FactView
from ming.month_steps.deliberation import Deliberations
from ming.month_steps.simulation import Simulations
from ming.month_steps.petitions import choice
from ming.month_steps.landing import Landing
from ming.month_steps.gazette import Gazette
from ming.month_steps.sources import Sources
from ming.month_steps.secrets import Secrets
from ming.month_steps.products import record_product
from ming.month_steps.materials import PETITION_OFFICES, month_petitions, next_month, pending_pushes


class Month:
    def __init__(
        self, court: Court,
        on_delta: Callable[[TextUpdate], None] | None = None,
    ) -> None:
        self.court = court
        self.model: Model
        model = lambda: self.model
        self.deliberations = Deliberations(court, model)
        self.simulations = Simulations(court, model)
        self.writing: asyncio.Task[dict[str, Any]] | None = None
        self.options: dict[str, int] = {}
        self.landing = Landing(court, model)
        self.gazette = Gazette(court, model, on_delta)
        self.sources = Sources(court, model)
        self.secrets = Secrets(court, model)
        self.lock = asyncio.Lock()

    def opened(self, calendar: EntityView) -> bool:
        return self.court.read.has_facts(calendar.id, "month_open", date=calendar.data)

    def open(self, calendar: EntityView) -> None:
        snapshot = self.court.read.opening_snapshot()
        if snapshot is not None:
            record_product(self.court, calendar.id, "month_open", {
                "date": calendar.data,
                "entities": [e.model_dump(mode="json") for e in snapshot],
            })

    def pending(self, calendar: EntityView, choices: set[str]) -> list[dict[str, Any]]:
        pending = [f.detail for f in month_petitions(self.court, calendar.data) if f.detail["id"] not in choices]
        return [{k: v for k, v in p.items() if k != "date"} for p in sorted(pending, key=lambda p: p["ordinal"])]

    def validate(self, payload: dict[str, Any], calendar: EntityView) -> None:
        petitions = self.court.read.facts("audit", kind="petition", date=calendar.data, detail={"id": payload["petition"]})
        if not petitions or not 0 <= payload["option"] < len(petitions[0].detail["options"]):
            raise ValueError("not a petition option")
        # The writer can have returned before its awaiting caller gets CPU to commit.
        if (self.writing is not None and self.writing.done() and not self.writing.cancelling()
                or self.court.read.has_facts(calendar.id, "month_final", date=calendar.data)):
            raise ValueError("month already written")

    def revise(self, payload: dict[str, Any]) -> None:
        if self.writing is not None and not self.writing.cancelling() and self.options[payload["petition"]] != payload["option"]:
            self.writing.cancel()

    def presentation(self, calendar: EntityView, choices: set[str]) -> dict[str, Any]:
        """The month's share of the screen; Game owns the action state around it."""
        returned = self.court.returned_petitions(visible_on=calendar.data)
        awaiting_drafter = bool(returned) and not self.court.read.office_holders(PETITION_OFFICES)
        previous = {"year": calendar.data["year"] - (calendar.data["month"] == 1),
                    "month": (calendar.data["month"] - 2) % 12 + 1}
        return {
            "unhandled_monthly": [{"entity_id": str(entity_id)} for entity_id in self.court.read.fact_ids(
                "audit", "unhandled", date=previous, has="monthly",
            )],
            "petitions": self.pending(calendar, choices),
            "returned_petitions": [{"petition": f.detail, "awaiting_drafter": awaiting_drafter} for f in returned],
        }

    async def draft(self, calendar: EntityView, *, speculative: bool) -> None:
        if speculative and self.opened(calendar):
            return
        public = self.court.read.public_decrees(calendar.data)
        decrees = [(d, None) for d in public] + list(pending_pushes(self.court, calendar.data))
        known = {f.entity_id: f.detail for f in self.court.read.facts(
            "audit", entity_id=[d.id for d, _ in decrees], kind="deliberation", date=calendar.data,
        )}

        async def timeline() -> None:
            # Only deliberation waits for a night batch already in flight.
            waiting = self.lock.locked()
            async with self.lock:
                if waiting:
                    known.update({f.entity_id: f.detail for f in self.court.read.facts(
                        "audit", entity_id=[d.id for d, _ in decrees if d.id not in known], kind="deliberation", date=calendar.data,
                    )})
                verdicts = await self.deliberations.run(decrees, calendar.data, known)
            if not speculative and not self.court.read.has_facts(calendar.id, "month_draft", date=calendar.data):
                await self.simulations.draft(list(zip(public, verdicts[:len(public)], strict=True)), calendar)

        if speculative:
            await timeline()
            return
        await gather_or_raise(timeline(), self.sources.run(calendar, [
            {"id": str(d.id), "text": d.data["text"], "verdict": known.get(d.id, {}).get("verdict")} for d in public
        ]))

    async def finalize(self, calendar: EntityView, draft: dict[str, Any], petitions: tuple[FactView, ...]) -> dict[str, Any]:
        date = calendar.data
        output = draft
        related: list[tuple[FactView, dict[str, Any] | None]] = []
        while petitions:
            items = self.court.interactions(date)
            self.options = {i["payload"]["petition"]: i["payload"]["option"] for i in items.values() if i["action"] == "choose"}
            choices = [choice(p.detail, self.options[p.detail["id"]]) for p in petitions]
            task = self.writing = asyncio.create_task(self.simulations.final(calendar, draft, petitions, choices))
            try:
                output = await task
            except asyncio.CancelledError:
                parent = asyncio.current_task()
                if parent is None or parent.cancelling() or not task.cancelling():
                    raise
                continue
            finally:
                self.writing = None
            if task.cancelling():
                continue
            for petition, decision in zip(petitions, choices, strict=True):
                related.append((FactView(entity_id=petition.entity_id, kind="choice", emperor_words="", detail=decision), None))
                if decision["disposition"] == "endorsed":
                    key = {k: decision[k] for k in ("petition_id", "option")}
                    backing = {"endorser": "御笔", "form": "御笔手敕", "decision_key": key}
                    related.append((FactView(entity_id=petition.entity_id, kind="endorsed", emperor_words="",
                                             detail={**backing, "date": date}), {"endorsements": [backing]}))
            break
        self.court.record(calendar.id, [("month_final", {"output": output, "date": date})], related=related)
        return output

    async def advance(self, calendar: EntityView) -> None:
        self.open(calendar)
        date = calendar.data
        final = None
        if not self.court.read.has_facts(calendar.id, "month_final", date=date):
            published = month_petitions(self.court, date)
            if not published:
                await self.draft(calendar, speculative=False)
                products = self.court.read.facts("audit", kind=("urgent", "impeachment", "month_draft"), date=date)
                # Partial products are private. Publication itself is one ledger commit.
                petitions = [(FactView(entity_id=UUID(p["entity_id"]), kind="petition", emperor_words="",
                                       detail={**p, "date": date}), None) for f in products for p in f.detail["petitions"]]
                if petitions:
                    self.court.record(calendar.id, [], related=petitions)
                    return
                draft = next(f.detail["output"] for f in products if f.kind == "month_draft")
            else:
                draft = self.court.read.facts("audit", entity_id=calendar.id, kind="month_draft", date=date)[0].detail["output"]
            final = await self.finalize(calendar, draft, published)
        await self.landing.run(calendar, final)
        self.court.settle_accounts(calendar)
        self.court.settle_journeys(date)
        await gather_or_raise(
            self.gazette.run(calendar),
            self.secrets.report(self.court.read.without_events("decree", {"secret": True}, "completed", date), date),
        )
        self.court.record(calendar.id, [("advanced", {"date": date})], next_month(date))
