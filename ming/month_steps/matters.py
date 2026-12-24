"""Fix what the emperor must rule on and who petitions about it; nobody's words are written here."""

from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

from pydantic import Field
from pydantic_ai import Agent, PromptedOutput, RunContext
from pydantic_ai.models import Model

from ming.middle.court import Court
from ming.middle.declaration import EntityRef, StrictModel
from ming.middle.invoke import invoke
from ming.middle.records import Materials, read_records
from ming.middle.rules import fail
from ming.middle.view import FactView
from ming.middle.watch import Watch
from ming.month_steps.agenda import History
from ming.month_steps.desk import Desk
from ming.month_steps.materials import PETITION_OFFICES, desk_day, known, linked_state
from ming.month_steps.petitions import deliberation_options


class NewMatter(StrictModel):
    title: str = Field(min_length=1, description="题目，二十字内：什么事等皇帝定。")
    signers: list[str] = Field(min_length=1, max_length=3, description="为这件事上疏的人，人物正名，一到三人。")
    about: list[EntityRef] = Field(description="这件事牵涉的人、事务、军队、官缺、库、地方，账本正名，一到六个；署名的人不用写。")


class NewMatters(StrictModel):
    matters: list[NewMatter]


class Matters:
    agent = Agent(
        name="matters", output_type=PromptedOutput(NewMatters), deps_type=Materials, tools=[read_records], retries=1,
        instructions="""你给皇帝排案头。今天是输入的 today；told 是这一个月里各道旨意、御批办成了什么，都已经入账。你定下等他拿主意的事，连 on_desk 里已有的合计六到十件，最急的在前，都从这个月的事里长出来；fiscal_events 是本月到点应呈的饷率，每桩必列一件。
一件事只列一件；几个人为同一件事上疏的，合在一件里。已有的不再列。旨意已定的事不再问，也不列要等旨意办出结果才能定的事。
你只定题目、署名人和牵涉的人与事，各人的话由本人去写。署名的人要与这件事相干、活着、能上疏，人在外地的也可以。名字用账本正名。皇帝在等，材料够就直接交，不必先查。""",
    )

    def __init__(self, court: Court, model: Callable[[], Model]) -> None:
        self.court, self.model = court, model

    def standing(self, closing: dict[str, Any]) -> list[dict[str, Any]]:
        """Matters the ledger itself raises: refused decrees, secret requests, returned petitions."""
        return [*self.refused(closing), *self.asked(), *self.returned()]

    def refused(self, closing: dict[str, Any]) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        rows = {row["id"]: row for row in self.court.read.month_decrees(closing)}
        decrees = {e.id: e for e in self.court.read.entities("audit", ids=list(rows))}
        links: dict[UUID, dict[UUID, tuple[str, str]]] = {}
        for decree, events in self.court.read.decree_events(list(rows), ("deliberation",)).items():
            verdict = History(events).latest("deliberation", closing)
            # A decree sent back under the emperor's own hand is refused for good.
            if verdict is None or verdict["detail"]["verdict"] == "准" or verdict["detail"]["decision_key"] is not None:
                continue
            links = links or self.court.read.links(list(decrees.values()))
            found.append({
                **blank("外廷封驳：" + decrees[decree].data["text"][:16], [verdict["detail"]["signer"]], "deliberation"),
                "about": [list(pair) for pair in links[decree].values()], "decree_id": str(decree),
                "petition": (decree, verdict["detail"]["text"], [
                    o.model_dump() for o in deliberation_options(decrees[decree], verdict["detail"]["verdict"])]),
            })
        return found

    def asked(self) -> list[dict[str, Any]]:
        errands = [f for f in Desk.current(self.court).facts["worked"] if f.detail["ask"]]
        decrees = {e.id: e for e in self.court.read.entities("audit", ids=[f.entity_id for f in errands])}
        links = self.court.read.links(list(decrees.values()))
        return [{
            **blank(f.detail["ask"], [decrees[f.entity_id].data["handler"]], "secret"), "secret": True,
            "about": [list(pair) for pair in links[f.entity_id].values()], "decree_id": str(f.entity_id),
        } for f in errands]

    def returned(self) -> list[dict[str, Any]]:
        """One matter per original, redrafted by its signer or by whoever holds the drafting offices."""
        matters: dict[str, dict[str, Any]] = {}
        petitions = self.court.returned_petitions()
        if not petitions:
            return []
        holders = [row["key"] for row in self.court.read.office_holders(PETITION_OFFICES)]
        active = {e.key for e in self.court.read.entities(
            "audit", kind="person", key=[p.detail["signer"] for p in petitions]) if e.data.get("status") in (None, "active")}
        for petition in petitions:
            signer = petition.detail["signer"] if petition.detail["signer"] in active else next(iter(holders), None)
            if signer is None:
                continue  # Nobody can redraft it yet; it stays returned.
            matter = matters.setdefault(petition.detail["matter_id"], {
                **blank(petition.detail["title"], [], "returned"), "about": petition.detail["about"]})
            if signer not in matter["signers"]:
                matter["signers"].append(signer)
                matter["revises"][signer] = petition.detail["id"]
        return list(matters.values())

    async def run(self, closing: dict[str, Any], inputs: dict[str, Any], linked: list[UUID], watch: Watch) -> None:
        """Titles land together, so a reopened month never fixes them twice."""
        calendar = self.court.read.calendar()
        standing = self.standing(closing)
        result = await watch.run(lambda: invoke(self.agent, {
            "today": desk_day(calendar.data), **inputs, "on_desk": [m["title"] for m in standing if not m["secret"]],
            "fiscal_events": self.court.read.levies_due(calendar.data),
            "linked": linked_state(self.court, linked, calendar.data),
            "catalogue": self.court.read.query("world"), "affairs": self.court.read.query("world", "affair"),
        }, deps=Materials(self.court, "world"), model=self.model()))
        self.court.log.info("model output: %s", result.output.model_dump_json())
        matters: list[dict[str, Any]] = [*standing, *({
            **blank(m.title, m.signers, "title"), "about": [[a.entity_type, a.entity] for a in m.about],
        } for m in result.output.matters)]
        related: list[tuple[FactView, None]] = []
        for matter in matters:
            if opened := matter.pop("petition", None):
                entity, text, options = opened
                related.append((FactView(entity_id=entity, kind="petition", emperor_words="", detail=petition_detail(
                    matter, matter["signers"][0], text, options) | {"date": calendar.data}), None))
        self.court.record(calendar.id, [
            *(("matter", {**matter, "date": calendar.data}) for matter in matters), ("matters_set", {"date": calendar.data}),
        ], related=related)


def blank(title: str, signers: list[str], source: str) -> dict[str, Any]:
    return {"id": str(uuid4()), "title": title, "signers": list(dict.fromkeys(signers)), "about": [], "source": source,
            "secret": False, "decree_id": None, "revises": {}}


def petition_detail(matter: dict[str, Any], signer: str, text: str, options: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": str(uuid4()), "matter_id": matter["id"], "title": matter["title"], "about": matter["about"],
        "secret": matter["secret"], "signer": signer, "text": text, "options": options,
        "revision_of": matter["revises"].get(signer),
    }


@Matters.agent.output_validator
def references(ctx: RunContext[Materials], output: NewMatters) -> NewMatters:
    read = ctx.deps.court.read
    known(ctx.deps.court, {
        f"matters[{i}].signers[{j}]": name for i, m in enumerate(output.matters) for j, name in enumerate(m.signers)})
    kinds: dict[str, set[str]] = {}
    for matter in output.matters:
        for about in matter.about:
            kinds.setdefault(about.entity_type, set()).add(about.entity)
    rows = {(kind, spelling): row["key"] for kind, wanted in kinds.items()
            for row in read.named("audit", kind, sorted(wanted)) for spelling in row["matches"]}
    for i, matter in enumerate(output.matters):
        for j, about in enumerate(matter.about):
            key = rows.get((about.entity_type, about.entity))
            if key is None:
                fail(f"matters[{i}].about[{j}]", about.model_dump(), "账本里已有的实体",
                     "用 read_records 查正名，或去掉这一个，重交整份。")
            about.entity = key
    return output
