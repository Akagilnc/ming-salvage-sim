"""The outer court's verdict on one decree."""

from collections.abc import Callable
from typing import Any

from pydantic_ai import Agent, PromptedOutput
from pydantic_ai.models import Model

from ming.middle.court import Court
from ming.middle.concepts import ACTING, IMPERIAL_PUSH, INTERIM, VERDICT
from ming.middle.invoke import ask
from ming.month_steps.materials import TITLES, Deliberation, linked_state, prompt
from ming.middle.records import Materials, read_records
from ming.middle.view import Officials, character_input
from ming.month_steps.agenda import Task
from ming.middle.watch import Watch


class Deliberations:
    agent = Agent(
        name="deliberation",
        output_type=PromptedOutput(Deliberation),
        deps_type=Materials,
        tools=[read_records],
        retries=1,
        instructions="你演外廷内阁票拟、六科封驳、部院议处。交议处原文和判词。你是本旨 deliberator 指定的议处官员，按本人所知、立场与利害议处定稿圣旨，判词及呈疏由你署名。按输入 catalogue 用 read_records 按需查本身份材料。context.linked 已附本旨牵涉实体的当前实况与近期纪事，够用就直接议处，缺的再用 read_records 查。context.decree.text 为成旨时旧文，可能含过期官衔；涉事人现职一律以 context.linked 中的 appointments 为准（[] 表示当前无实职），不得沿用旧旨过期称谓。合规常务准行，越制或触及派系利害须严审。议裁支须辨节省浮费与断人常供。强征江南省库存留协济，牵动士绅利害，强提火耗归公，触及外官生计，均须严审。判「驳」须指明何处受害，皇帝仍可强颁。遇复议或前旨已改写补全，不得以同一字面技术由头连环封驳拖延；无实质硬伤即准行，真撞命门则一次说清底线。皇威高触发面收窄但有谏言寒蝉、无人担名的反噬，皇威低触发面变宽；命门不因皇威高而豁免。背书人只是担名，不是办事人；会签、当面站台的分量据人物与局势判断。御笔手敕的分量仍由外廷判词决定。撤旨照常议处，收权罢差是正当治术。" + "\n" + "\n".join((TITLES, ACTING, INTERIM, VERDICT, IMPERIAL_PUSH)),
    )

    def __init__(self, court: Court, model: Callable[[], Model]) -> None:
        self.court, self.model = court, model

    async def review(
        self, task: Task, date: dict[str, Any], watch: Watch, *, prestige: int | None = None,
    ) -> None:
        """The verdict belongs to the month the decree was issued in, whenever it comes back."""
        decree, backing = task.entity, task.backing
        decision = backing and backing["decision_key"]
        if not decree.data.get("deliberator") or task.secret or (task.matter and not backing):
            return
        if task.verdict and task.verdict["decision_key"] == decision:
            return
        identity = Officials(people=[decree.data["deliberator"]])
        if prestige is None:
            prestige = self.court.read.entities("audit", kind="world")[0].data["imperial_prestige"]
        context: dict[str, Any] = {
            **({"endorsed": backing, "reconsider": task.verdict} if backing else {}),
            "decree": character_input(decree.model_dump(mode="json")), "imperial_prestige": prestige,
        }
        links = self.court.read.links([decree])
        if linked := links.get(decree.id):
            context["linked"] = linked_state(self.court, linked, date, identity)
        inputs = prompt(self.court, identity, context, date=date)
        output = await ask(self.agent, inputs, Materials(self.court, identity), self.model(), watch)
        task.verdict = {**output.model_dump(), "signer": decree.data["deliberator"], "decision_key": decision, "date": date}
        self.court.record(decree.id, [("deliberation", task.verdict),
                                      *self.court.read.in_force(decree, date, approved=output.verdict == "准")])
