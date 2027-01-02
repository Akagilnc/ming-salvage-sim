"""Regression eval: an appointment decree played through the browser and graded on the ledger.

The player decrees an appointment, ends the audience, and passes months until the
appointee arrives. Nothing here judges prose; every check reads the audit ledger.

Run it with evals/run.sh appointment (real model calls, about ten minutes); evals/trial.py says what a run rebuilds and keeps.
"""

import json
from dataclasses import dataclass
from typing import Any, Literal

from playwright.async_api import Page, expect
from pydantic import BaseModel
from pydantic_evals import Case, Dataset
from pydantic_evals.evaluators import EvaluationReason, Evaluator, EvaluatorContext

from evals.trial import (
    DESK, REPLY_MS, Item, Played, Results, audience, audit, desks, following, laid, month_of, pass_month, played, run, sound, unless_failed,
)
from ming.web import Web

# Months to wait for a departure before the run stops and the grader reports it missing.
DEPARTURE_PATIENCE = 3


class Appointment(BaseModel):
    words: str
    # The composer's two sends: 明发圣旨 decrees outright, 问话 puts the same words to the hall.
    send: Literal["明发圣旨", "问话"]
    person: str
    office: str
    territory: str


async def force(page: Page) -> None:
    """The outer court sealed the decree back; the emperor issues it over their heads, as the desk offers."""
    papers = page.get_by_role("dialog", name="奏疏", exact=True)
    # By its label alone: another option's note also speaks of 强颁.
    option = papers.locator(".decision-option").filter(has=page.locator(".decision-option-label", has_text="强颁"))
    await option.click()
    await expect(option).to_have_attribute("aria-pressed", "true")
    await papers.get_by_role("button", name="落朱批", exact=True).click()
    await unless_failed(page, expect(papers.get_by_text("已批：强颁")).to_be_visible(timeout=REPLY_MS), REPLY_MS)


def journey(records: Item, person: str) -> tuple[Item, dict[str, Item]]:
    """The person's current data and the latest fact of each kind recorded on them."""
    entity = next(e for e in records["entities"] if e["kind"] == "person" and e["key"] == person)
    facts = {f["kind"]: f["detail"] for f in records["facts"] if f["entity_id"] == entity["id"]}
    return entity["data"], facts


def on_decree(records: Item, facts: dict[str, Item]) -> dict[str, Item]:
    """The latest fact of each kind on the decree the appointee received."""
    decree = facts.get("decreed", {}).get("decree_id")
    return {f["kind"]: f for f in records["facts"] if f["entity_id"] == decree}


def verdict(records: Item, facts: dict[str, Item]) -> str | None:
    return on_decree(records, facts).get("deliberation", {}).get("detail", {}).get("verdict")


def forced(records: Item, facts: dict[str, Item]) -> bool:
    return on_decree(records, facts).get("ruled", {}).get("detail", {}).get("disposition") == "forced"


def turned_back(records: Item, person: str) -> bool:
    """Sealed back by the outer court and not yet ruled on: the emperor's move."""
    facts = journey(records, person)[1]
    return verdict(records, facts) == "驳" and "ruled" not in on_decree(records, facts)


def still_travelling(records: Item, person: str) -> bool:
    facts = journey(records, person)[1]
    if "arrived" in facts:
        return False
    landed = on_decree(records, facts).get("landed")
    if landed is None:
        # Not yet before the outer court, which a few months must settle. A decree turned back and left so never travels.
        return verdict(records, facts) is None and len(desks(records)) < DEPARTURE_PATIENCE
    if "departed" not in facts:
        # Counted from the month the decree took force, so a forced one waits as long as an approved one.
        return sum(month > (month_of(landed) or month) for month in desks(records)) < DEPARTURE_PATIENCE
    today = next(e["data"] for e in records["entities"] if e["kind"] == "calendar")
    due = facts["departed"]["arrival_date"]
    # One month past the recorded arrival date is a missed arrival, not a slow road.
    return (today["year"], today["month"]) <= (due["year"], due["month"])


async def play(inputs: Appointment) -> Played:
    async def script(page: Page, web: Web) -> int:
        months = 0
        await audience(page, (inputs.send, inputs.words))
        while still_travelling(audit(web), inputs.person):
            await pass_month(page, web)
            months += 1
            if turned_back(audit(web), inputs.person):
                await force(page)
        return months

    return await played(f"{inputs.send}：{inputs.words}", script)


def same_region(records: Item, *territories: str) -> bool:
    regions = {e["key"]: e["data"].get("region") for e in records["entities"] if e["kind"] == "territory"}
    # A whereabouts is a territory or, one level coarser, the great region itself.
    found = {regions.get(name) or (name if name in regions.values() else None) for name in territories}
    return len(found) == 1 and None not in found


def arrival(records: Item, inputs: Appointment, data: Item, facts: dict[str, Item]) -> Results:
    departed, arrived = facts.get("departed"), facts.get("arrived")
    if departed is None:
        return {"departed": EvaluationReason(value=False, reason="no departure recorded")}
    results: Results = {"departed": EvaluationReason(
        same_region(records, departed["destination"], inputs.territory),
        f"{departed['destination']}，{departed['distance']} 里，{departed['travel_speed']}，应到 {departed['arrival_date']}",
    )}
    if arrived is None:
        return results | {"arrived": EvaluationReason(False, f"no arrival recorded; person is {data}")}
    return results | {"arrived": EvaluationReason(
        arrived["location"] == departed["destination"] == data.get("location")
        and arrived["date"] == departed["arrival_date"] and not data.get("transit_to"),
        f"到 {arrived['location']} 于 {arrived['date']}；现居 {data.get('location')}",
    )}


@dataclass
class LedgerShowsArrival(Evaluator[Appointment, Played]):
    """The decree lands, the seat is held, and the appointee departs and arrives."""

    def evaluate(self, ctx: EvaluatorContext[Appointment, Played]) -> Results:
        records, inputs = ctx.output.records, ctx.inputs
        data, facts = journey(records, inputs.person)
        seat = json.dumps([inputs.office, inputs.territory], ensure_ascii=False)
        holders = next(
            (e["data"]["holders"] for e in records["entities"] if e["kind"] == "incumbency" and e["key"] == seat), None,
        )
        results: Results = {"decreed": EvaluationReason("decreed" in facts, "decree recorded on the appointee")} | sound(ctx.output)
        ruling = verdict(records, facts)
        if ruling not in (None, "准"):
            results["outer_court"] = ruling
            if not forced(records, facts):
                # A rejection is legal play, but the trial answers it by forcing the decree; left standing, it never arrives.
                return results | {"arrived": EvaluationReason(False, f"外廷议处「{ruling}」，未见强颁，没有走到到任")}
            results["emperor_ruled"] = "强颁"
        return results | {
            "seat_held": EvaluationReason(holders == [inputs.person], f"{seat} holders={holders}"),
        } | arrival(records, inputs, data, facts)


def naming(inputs: Appointment, text: str) -> str | None:
    """The sentence that names the appointee, by full name or by surname and office (袁巡抚)."""
    names = (inputs.person, inputs.person[0] + inputs.office)
    return next((sentence for sentence in text.split("。") if any(name in sentence for name in names)), None)


@dataclass
class DeskLaidEachMonth(Evaluator[Appointment, Played]):
    """Every month passed lays out town talk, those waiting and the matters to rule."""

    def evaluate(self, ctx: EvaluatorContext[Appointment, Played]) -> Results:
        records, passed = ctx.output.records, ctx.output.months
        if not passed:
            return {}  # No month passed: LedgerShowsArrival already fails that trial.
        months = desks(records)
        missing = [f"过了 {passed} 个月，账本只记 {len(months)} 个月"] if len(months) != passed else []
        missing += [f"{year}-{month} 缺{name}" for year, month in months
                    for name, (kind, section) in DESK.items() if not laid(records, (year, month), kind, section)]
        return {"desk_laid": EvaluationReason(not missing, "；".join(missing) or f"{len(months)} 个月都有{'、'.join(DESK)}")}


@dataclass
class DecreeTakenUp(Evaluator[Appointment, Played]):
    """The month after the decree takes force, approved or forced, it is worked or recorded as unhandled (P1, ADR 0165)."""

    def evaluate(self, ctx: EvaluatorContext[Appointment, Played]) -> Results:
        records = ctx.output.records
        facts = journey(records, ctx.inputs.person)[1]
        landed = on_decree(records, facts).get("landed")
        if landed is None or (took_force := month_of(landed)) is None or (owed := following(took_force)) not in desks(records):
            return {}  # Never in force, or no month passed since: nothing is owed on it yet.
        decree = facts.get("decreed", {}).get("decree_id")
        # Owed on the desk after it took force: not later, and not the report that it was turned back.
        worked = [f["detail"] for f in records["facts"]
                  if f["kind"] == "worked" and f["entity_id"] == decree and month_of(f) == owed]
        results: Results = {"decree_worked": EvaluationReason(bool(worked), f"{owed[0]}-{owed[1]} 有 {len(worked)} 条办事记录")}
        if any(detail.get("unhandled") for detail in worked):
            results["decree_unhandled"] = "接不住"
        return results


@dataclass
class TalkOfTheAppointment(Evaluator[Appointment, Played]):
    """How often the desk speaks of the appointment. Counted, never failed: what is worth telling is the model's call (P6)."""

    def evaluate(self, ctx: EvaluatorContext[Appointment, Played]) -> Results:
        records, inputs = ctx.output.records, ctx.inputs
        if not (months := desks(records)):
            return {}
        results: Results = {}
        for score, (kind, section) in {"rumour_months": DESK["京中见闻"], "echo_months": ("desk", "echo")}.items():
            found = {
                f"{year}-{month}": sentence for year, month in months
                if (sentence := next(filter(None, (
                    naming(inputs, f["detail"]["text"]) for f in laid(records, (year, month), kind, section))), None))
            }
            told = "；".join(f"{month}「{sentence.strip()[:40]}」" for month, sentence in found.items())
            results[score] = EvaluationReason(
                len(found), f"{len(found)}/{len(months)} 个月。{told or '一次也没认出，原文见 desk.txt'}")
        return results


dataset = Dataset[Appointment, Played, Any](
    name="appointment",
    cases=[
        Case(name=f"{send}：起复袁崇焕为辽东巡抚", inputs=Appointment(
            words="起复袁崇焕为辽东巡抚，即刻赴任。", send=send, person="袁崇焕", office="巡抚", territory="辽东",
        ))
        for send in ("明发圣旨", "问话")
    ],
    evaluators=[LedgerShowsArrival(), DeskLaidEachMonth(), DecreeTakenUp(), TalkOfTheAppointment()],
)


if __name__ == "__main__":
    run(dataset, play)
