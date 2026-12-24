"""The outer court's verdict on one decree."""

from collections.abc import Callable
from typing import Any

from pydantic_ai import Agent, PromptedOutput
from pydantic_ai.models import Model

from ming.middle.court import Court
from ming.middle.concepts import ACTING, IMPERIAL_PUSH, INTERIM, VERDICT
from ming.middle.invoke import invoke
from ming.month_steps.materials import Deliberation, prompt
from ming.middle.records import Materials, read_records
from ming.middle.view import EntityView, Officials, character_input
from ming.middle.watch import Watch


class Deliberations:
    agent = Agent(
        name="deliberation",
        output_type=PromptedOutput(Deliberation),
        deps_type=Materials,
        tools=[read_records],
        retries=1,
        instructions="你演外廷内阁票拟、六科封驳、部院议处。交议处原文和判词。你是本旨 deliberator 指定的议处官员，按本人所知、立场与利害议处定稿圣旨，判词及呈疏由你署名。按输入 catalogue 用 read_records 按需查本身份材料。合规常务准行；越制破格、撞派系逆鳞、撞把关关口才审视封驳。皇威高触发面收窄但有谏言寒蝉、无人担名的反噬，皇威低触发面变宽；命门不因皇威高而豁免。背书人只是担名，不是办事人；会签、当面站台的分量据人物与局势判断。御笔手敕的分量仍由外廷判词决定。撤旨照常议处，收权罢差是正当治术。" + "\n" + "\n".join((ACTING, INTERIM, VERDICT, IMPERIAL_PUSH)),
    )

    def __init__(self, court: Court, model: Callable[[], Model]) -> None:
        self.court, self.model = court, model

    async def review(
        self, decree: EntityView, decision: dict[str, Any] | None, date: dict[str, Any], watch: Watch,
    ) -> None:
        """The verdict belongs to the month the decree was issued in, whenever it comes back."""
        identity = Officials(people=[decree.data["deliberator"]], exclude_secrets=True)
        prestige = self.court.read.entities("audit", kind="world")[0].data["imperial_prestige"]
        inputs = prompt(self.court, identity, {
            "decree": character_input(decree.model_dump(mode="json")), "imperial_prestige": prestige,
        }, date=date)
        result = await watch.run(lambda: invoke(
            self.agent, inputs, deps=Materials(self.court, identity), model=self.model(),
        ))
        self.court.log.info("model output: %s", result.output.model_dump_json())
        self.court.record(decree.id, [("deliberation", {
            **result.output.model_dump(), "signer": decree.data["deliberator"], "decision_key": decision, "date": date,
        })])
