"""One durable month draft, one final timeline, and single-fork candidates."""

import asyncio
from typing import Any, NamedTuple
from collections.abc import Callable
from uuid import UUID, uuid4

from pydantic_ai import Agent, PromptedOutput, RunContext
from pydantic_ai.models import Model

from ming.middle.court import Court
from ming.middle.concepts import (
    ACTING, DECREE_EVENT, DISCOVERED, FORK, HANDLER, HELD, IMPERIAL_PUSH,
    INTERIM, MONTH_DRAFT, MONTH_FINAL, PEOPLE, PREVIEW, SECRET, VERDICT,
)
from ming.middle.invoke import invoke
from ming.month_steps.materials import MonthText, PendingPetition, Simulation, known, as_petition, landing_materials, month_petitions, prior_choices, prompt
from ming.middle.view import EntityView, character_input
from ming.middle.records import Materials, read_records
from ming.month_steps.products import record_product
from ming.month_steps.petitions import deliberation_options


class Draft(NamedTuple):
    inputs: dict[str, Any]
    product: dict[str, Any]
    petitions: tuple[PendingPetition, ...]


class Simulations:
    instructions = "你推演真实世界，按输入 catalogue 用 read_records 按需查本月实况，日期由输入给定。fiscal_events 是本月到点应呈的饷率事件，写陈情与拟旨，停在本月岔路待皇帝批红，不自行准驳。拨款用途、减额、暂欠、改序与摊派仍由人物与旨意决定。上月急务按所选办理；弹劾按原奏疏的署名人、被劾人及所选处置，写清皇威、发难派系反应及被劾者去留的实际后果。查实再办要查被劾人实有行迹，写清所费工夫、所得及各方反应。arrivals 是账本记定的本月预计抵达人物、目的地与日期。写人物行程先用 read_records 查 distance 的里程与各档天数、人物的 departure_date 与 arrival_date；按引擎记定的预计到达日写，尚未启程者哪天动身由人物与戏文定。事务办完仍是日后人物行事的前情。" + "\n" + "\n".join((MONTH_DRAFT, MONTH_FINAL, FORK, IMPERIAL_PUSH, VERDICT, HELD, SECRET, HANDLER, PEOPLE, ACTING, INTERIM, DISCOVERED, DECREE_EVENT))
    draft_agent = Agent(
        name="simulation", output_type=PromptedOutput(Simulation),
        deps_type=Materials, tools=[read_records], retries=1,
        instructions=instructions,
    )
    final_agent = Agent(
        name="month_final", output_type=PromptedOutput(MonthText),
        deps_type=Materials, tools=[read_records], retries=1,
        instructions=instructions + "\n" + PREVIEW,
    )

    def __init__(self, court: Court, model: Callable[[], Model]) -> None:
        self.court, self.model = court, model
        self.tasks: dict[tuple[UUID, int], asyncio.Task[dict[str, Any]]] = {}

    def context(self, calendar: EntityView, *, final: bool = False) -> dict[str, Any]:
        context = {
            "decrees": landing_materials(self.court, self.court.read.landing_sources(calendar.data, include_history=False)),
            "arrivals": self.court.read.journeys_due(calendar.data),
            "fiscal_events": self.court.read.levies_due(calendar.data),
            "prior_choices": prior_choices(self.court, calendar.data),
        }
        if final:
            context["draft"] = self.court.read.facts("audit", entity_id=calendar.id, kind="month_draft", date=calendar.data)[0].detail["output"]
        return prompt(self.court, "world", context, date=calendar.data)

    async def call(self, inputs: dict[str, Any], *, final: bool = False) -> dict[str, Any]:
        result = await invoke(
            self.final_agent if final else self.draft_agent,
            inputs, deps=Materials(self.court, "world"), model=self.model(),
        )
        self.court.log.info("model output: %s", result.output.model_dump_json())
        return {"output": result.output.model_dump()}

    async def draft(self, verdicts: list[tuple[EntityView, dict[str, Any]]], calendar: EntityView) -> Draft:
        inputs = self.context(calendar)
        product = await self.call(inputs)
        petitions = [
            PendingPetition(
                **item, id=uuid4(), entity_id=calendar.id, available=calendar.data,
                blocking=True, source="simulation",
            ) for item in product["output"]["petitions"]
        ]
        for decree, verdict in verdicts:
            if verdict["verdict"] == "准":
                continue
            petitions.append(PendingPetition(
                text=verdict["text"], signer=verdict["signer"],
                options=deliberation_options(decree, verdict),
                id=uuid4(), entity_id=decree.id, available=calendar.data,
                blocking=True, source="deliberation",
            ))
        record_product(self.court, calendar.id, "month_draft", {**product, "date": calendar.data}, petitions=petitions)
        return Draft(inputs, product, tuple(petitions))

    async def forecast(
        self, petition: PendingPetition, option: int, calendar: EntityView,
        prepared: tuple[dict[str, Any], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        if prepared is None:
            existing = next((f.detail for f in self.court.read.facts(
                "audit", kind="forecast", date=calendar.data, detail={"petition_id": str(petition.id)},
            ) if f.detail["option"] == option), None)
            if existing is not None:
                return existing
            prepared = self.context(calendar, final=True), character_input(petition.model_dump(mode="json"))
        # One candidate batch shares the inputs and the petition material; each call adds its own option.
        inputs, material = prepared
        result = await self.call({
            **inputs, "context": {
                **inputs["context"],
                "choices": [{"petition": material, "option": option, **material["options"][option]}],
            },
        }, final=True)
        result.update(petition_id=str(petition.id), option=option)
        self.court.record(calendar.id, [("forecast", {**result, "date": petition.available})])
        return result

    def log_failure(self, task: asyncio.Task[Any]) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            self.court.log.error("month candidate failed", exc_info=error)

    def speculate(
        self, calendar: EntityView, pending: tuple[PendingPetition, ...],
        produced: Draft | None,
    ) -> None:
        petitions = tuple(map(as_petition, month_petitions(self.court, calendar.data))) if produced is None else produced.petitions
        if len(petitions) != 1 or petitions[0].id not in {p.id for p in pending}:
            return
        petition = petitions[0]
        options = [option for option in range(len(petition.options)) if (petition.id, option) not in self.tasks]
        if not options:
            return
        try:
            existing = {f.detail["option"] for f in self.court.read.facts("audit", kind="forecast", date=calendar.data, detail={"petition_id": str(petition.id)})}
            options = [option for option in options if option not in existing]
            if not options:
                return
            if produced is None:
                inputs = self.context(calendar, final=True)
            else:
                inputs = prompt(self.court, "world", {"draft": produced.product["output"]}, date=calendar.data)
                inputs["context"] = {**produced.inputs["context"], **inputs["context"]}
            prepared = inputs, character_input(petition.model_dump(mode="json"))
        except Exception:
            # Preparing optional candidates has the same failure contract as running them.
            self.court.log.exception("month candidate preparation failed")
            return
        for option in options:
            task = self.tasks[petition.id, option] = asyncio.create_task(self.forecast(petition, option, calendar, prepared))
            task.add_done_callback(self.log_failure)

    async def final(self, calendar: EntityView, produced: Draft | None) -> dict[str, Any]:
        # A newly drafted month reaches final only when it has no petitions.
        petitions = {} if produced is not None else {str(p.detail["id"]): p for p in month_petitions(self.court, calendar.data)}
        choices: list[dict[str, Any]] = [{**f.detail, "petition": petitions[f.detail["petition_id"]].detail}
                   for f in self.court.read.facts("audit", kind="choice", detail={"petition_id": list(petitions)})]
        result: dict[str, Any]
        if len(petitions) == 1:
            petition = as_petition(next(iter(petitions.values())))
            choice = choices[0]
            task = self.tasks.get((petition.id, choice["option"]))
            if task is not None:
                try:
                    result = await asyncio.shield(task)
                except Exception:
                    # Speculation is optional; selected work is a formal call with normal recovery.
                    result = await self.forecast(petition, choice["option"], calendar)
            else:
                result = await self.forecast(petition, choice["option"], calendar)
        elif petitions:
            inputs = self.context(calendar, final=True)
            result = await self.call({**inputs, "context": {**inputs["context"], "choices": character_input(choices)}}, final=True)
        else:
            draft = produced.product if produced is not None else self.court.read.facts("audit", entity_id=calendar.id, kind="month_draft", date=calendar.data)[0].detail
            result = {**draft, "output": {"text": draft["output"]["text"]}}
        record_product(self.court, calendar.id, "month_final", {**result, "date": calendar.data})
        return result["output"]

    async def drain(self) -> None:
        while tasks := [task for task in self.tasks.values() if not task.done()]:
            # Candidate failures are logged, not promoted to failed emperor actions.
            await asyncio.gather(*tasks, return_exceptions=True)


@Simulations.draft_agent.output_validator
def signers(ctx: RunContext[Materials], output: Simulation) -> Simulation:
    known(ctx.deps.court, {f"petitions[{i}].signer": p.signer for i, p in enumerate(output.petitions)})
    return output
