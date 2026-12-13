"""Current-month urgent drafts and faction petitions, one product per source."""

from collections import defaultdict
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4
from collections.abc import Callable

from pydantic import Field
from pydantic_ai import Agent, PromptedOutput, RunContext
from pydantic_ai.models import Model

from ming.middle.court import Court
from ming.middle.concepts import ACTING
from ming.middle.declaration import StrictModel
from ming.middle.invoke import gather_or_raise, invoke
from ming.month_steps.materials import PETITION_OFFICES, PendingPetition, PetitionOption, SignedPetition, known, prepare
from ming.middle.records import Materials, read_records
from ming.middle.view import EntityView, Officials, character_input
from ming.middle.rules import fail
from ming.month_steps.products import record_product
from ming.month_steps.petitions import urgent_options


class UrgentPetition(SignedPetition):
    revision_of: UUID | None = Field(default=None, description="改票所指原奏疏 id")


class ImpeachmentPetition(SignedPetition):
    signer: str = Field(description="发难者的账本正名")
    target: str = Field(description="被劾人的账本正名")
    options: list[PetitionOption] = Field(
        min_length=3,
        max_length=3,
        description="依次为顺水推舟办人、压下、查实再办，三项措辞由发难者写",
    )


class Urgencies(StrictModel):
    petitions: list[UrgentPetition]


class Impeachments(StrictModel):
    petitions: list[ImpeachmentPetition]


@dataclass
class PetitionMaterials(Materials):
    people: dict[str, UUID]
    originals: set[str]


class Sources:
    urgent, impeachment = (
        Agent(
            name=kind, output_type=PromptedOutput(output),
            deps_type=PetitionMaterials, tools=[read_records], retries=1,
            instructions="你演上奏的官员。按输入 catalogue 用 read_records 按需查本人所知见闻；按输入人物立场写本月奏折。public_decrees 是本月已成明旨，verdict 为空是尚未议完，知旨不等于已经执行。皇帝已经裁定的事不再请裁；去留已定，不再问罢留，但旧案尚未裁过的请求仍可呈。正文与选项用奏报口吻，人物才具、操守以言行呈现。" + "\n" + ACTING,
        ) for kind, output in (("urgent", Urgencies), ("impeachment", Impeachments))
    )

    def __init__(self, court: Court, model: Callable[[], Model]) -> None:
        self.court, self.model = court, model

    async def run(self, calendar: EntityView, public: list[dict[str, Any]]) -> None:
        pending: dict[int, Officials] = {}
        requests: dict[int, tuple[EntityView, str, dict[str, object]]] = {}
        sources = [
            (calendar, "urgent", None),
            *((f, "impeachment", f.key) for f in self.court.read.entities("audit", kind="faction")),
        ]
        # Urgent belongs to the calendar, each impeachment to its own faction.
        produced = set(self.court.read.fact_ids("audit", ("urgent", "impeachment"), date=calendar.data))
        sources = [entry for entry in sources if entry[0].id not in produced]
        if not sources:
            return
        holders: dict[str | None, list[str]] = defaultdict(list)
        if any(kind == "impeachment" for _, kind, _ in sources):
            for person in self.court.read.office_holders():
                holders[person["faction"]].append(person["key"])
        for index, (source, kind, faction) in enumerate(sources):
            people = ([p["key"] for p in self.court.read.office_holders(PETITION_OFFICES)]
                      if kind == "urgent" else holders[faction])
            if kind == "urgent" and not people:
                record_product(self.court, source.id, kind, {"petitions": [], "date": calendar.data})
                continue
            context: dict[str, object] = {
                "returned": [f.detail for f in self.court.returned_petitions()],
                "instruction": "以在职首辅、司礼监掌印的立场择本月急务、排先后，按各人立场与利害拟旨成奏折。署名由你定，不以首辅优先。可以交空；发回原案由在职者改票并填写 revision_of，不复述原案充作新案。选项由你拟，不附发回改票按钮。",
            } if kind == "urgent" else {
                "faction": faction,
                "people": people,
                "instruction": "以本派在朝人物的身份看本月见闻和本派、对手势力，自行决定劾不劾、劾谁、如何归因，可以交空。灾难真而归因可夹私货。署名人及被劾人用账本正名。每折三项：顺水推舟办人、压下、查实再办，措辞自拟。",
            }
            pending[index] = Officials(people=people)
            requests[index] = source, kind, context
        if not pending:
            return
        await gather_or_raise(*(
            self.call(source, kind, identity, {**inputs, "context": {**character_input(context), "public_decrees": public}})
            for index, (identity, inputs) in prepare(self.court, pending, {}, date=calendar.data).items()
            for source, kind, context in [requests[index]]
        ))

    async def call(
        self,
        source: EntityView,
        kind: str,
        identity: Officials,
        inputs: dict[str, Any],
    ) -> None:
        deps = PetitionMaterials(
            self.court, identity,
            {p["key"]: UUID(p["id"]) for p in inputs["speakers"]},
            {p["id"] for p in inputs["context"].get("returned", ())},
        )
        result = await invoke(
            self.urgent if kind == "urgent" else self.impeachment,
            inputs, deps=deps, model=self.model(),
        )
        self.court.log.info("%s output: %s", kind, result.output.model_dump_json())
        date = inputs["date"]
        signers = deps.people
        if missing := {item.signer for item in result.output.petitions}.difference(signers):
            rows = self.court.read.named("audit", "person", sorted(missing))
            signers = {row["key"]: row["id"] for row in rows} | signers
        petitions = [
            PendingPetition(
                **item.model_dump(exclude={"options"}),
                options=urgent_options(item.options)
                if kind == "urgent"
                else item.options,
                id=uuid4(),
                entity_id=signers[item.signer],
                available=date,
                blocking=True,
                source=kind,
                ordinal=index,
            )
            for index, item in enumerate(result.output.petitions)
        ]
        record_product(self.court, source.id, kind, {"date": date}, petitions=petitions)


@Sources.urgent.output_validator
@Sources.impeachment.output_validator
def names(ctx: RunContext[PetitionMaterials], output: Urgencies | Impeachments):
    refs: dict[str, str] = {}
    for index, item in enumerate(output.petitions):
        refs[f"petitions[{index}].signer"] = item.signer
        if isinstance(item, ImpeachmentPetition):
            refs[f"petitions[{index}].target"] = item.target
    known(ctx.deps.court, refs, ctx.deps.people.keys(), restricted=isinstance(output, Urgencies))
    originals = ctx.deps.originals
    for index, item in enumerate(output.petitions):
        if isinstance(item, UrgentPetition) and item.revision_of is not None and str(item.revision_of) not in originals:
            fail(
                f"petitions[{index}].revision_of", str(item.revision_of), sorted(originals),
                "revision_of 改成 expected 里的原奏疏 id，或省略，重交整份。",
            )
    return output
