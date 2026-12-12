"""One durable draft; only actual choices call the final writer."""

from typing import Any
from collections.abc import Callable
from uuid import uuid4

from pydantic_ai import Agent, PromptedOutput, RunContext
from pydantic_ai.models import Model

from ming.middle.court import Court
from ming.middle.concepts import (
    ACTING, DECREE_EVENT, DISCOVERED, FORK, HANDLER, HELD, IMPERIAL_PUSH,
    INTERIM, MONTH_DRAFT, MONTH_FINAL, PEOPLE, SECRET, VERDICT,
)
from ming.middle.invoke import invoke
from ming.month_steps.materials import MonthText, PendingPetition, Simulation, known, landing_materials, prompt
from ming.middle.view import EntityView, FactView, character_input
from ming.middle.records import Materials, read_records
from ming.month_steps.products import record_product
from ming.month_steps.petitions import deliberation_options


class Simulations:
    instructions = "你推演真实世界，按输入 catalogue 用 read_records 按需查本月实况，日期由输入给定。fiscal_events 是本月到点应呈的饷率事件，写陈情与拟旨，停在本月岔路待皇帝批红，不自行准驳。拨款用途、减额、暂欠、改序与摊派仍由人物与旨意决定。本月急务按所选办理；弹劾按原奏疏的署名人、被劾人及所选处置，写清皇威、发难派系反应及被劾者去留的实际后果。查实再办要查被劾人实有行迹，写清所费工夫、所得及各方反应。arrivals 是账本记定的本月预计抵达人物、目的地与日期。写人物行程先用 read_records 查 distance 的里程与各档天数、人物的 departure_date 与 arrival_date；按引擎记定的预计到达日写，尚未启程者哪天动身由人物与戏文定。事务办完仍是日后人物行事的前情。" + "\n" + "\n".join((MONTH_DRAFT, MONTH_FINAL, FORK, IMPERIAL_PUSH, VERDICT, HELD, SECRET, HANDLER, PEOPLE, ACTING, INTERIM, DISCOVERED, DECREE_EVENT))
    draft_agent = Agent(
        name="simulation", output_type=PromptedOutput(Simulation),
        deps_type=Materials, tools=[read_records], retries=1,
        instructions=instructions,
    )
    final_agent = Agent(
        name="month_final", output_type=PromptedOutput(MonthText),
        deps_type=Materials, tools=[read_records], retries=1,
        instructions=instructions,
    )

    def __init__(self, court: Court, model: Callable[[], Model]) -> None:
        self.court, self.model = court, model

    def context(self, calendar: EntityView) -> dict[str, Any]:
        return prompt(self.court, "world", {
            "decrees": landing_materials(self.court, include_history=False, date=calendar.data),
            "arrivals": self.court.read.journeys_due(calendar.data),
            "fiscal_events": self.court.read.levies_due(calendar.data),
        }, date=calendar.data)

    async def call(self, inputs: dict[str, Any], *, final: bool = False) -> dict[str, Any]:
        result = await invoke(
            self.final_agent if final else self.draft_agent,
            inputs, deps=Materials(self.court, "world"), model=self.model(),
        )
        self.court.log.info("model output: %s", result.output.model_dump_json())
        return result.output.model_dump()

    async def draft(self, verdicts: list[tuple[EntityView, dict[str, Any]]], calendar: EntityView) -> None:
        output = await self.call(self.context(calendar))
        petitions = [
            PendingPetition(
                **item, id=uuid4(), entity_id=calendar.id, available=calendar.data,
                blocking=True, source="simulation",
            ) for item in output.pop("petitions")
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
        record_product(self.court, calendar.id, "month_draft", {"output": output, "date": calendar.data}, petitions=petitions)

    async def final(
        self, calendar: EntityView, draft: dict[str, Any], petitions: tuple[FactView, ...], choices: list[dict[str, Any]],
    ) -> dict[str, Any]:
        inputs = self.context(calendar)
        inputs["context"].update(draft=draft, choices=character_input([
            {**decision, "petition": p.detail} for p, decision in zip(petitions, choices, strict=True)
        ]))
        return await self.call(inputs, final=True)


@Simulations.draft_agent.output_validator
def signers(ctx: RunContext[Materials], output: Simulation) -> Simulation:
    known(ctx.deps.court, {f"petitions[{i}].signer": p.signer for i, p in enumerate(output.petitions)})
    return output
