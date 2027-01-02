"""The outer court's verdict on one decree."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from pydantic_ai import Agent, ModelRetry, PromptedOutput, RunContext
from pydantic_ai.models import Model

from ming.middle.appointments import APPOINTMENT_ROLES
from ming.middle.court import Court
from ming.middle.concepts import ACTING, IMPERIAL_PUSH, INTERIM, VERDICT
from ming.middle.invoke import ask, gather_or_raise
from ming.middle.night import NightView
from ming.middle.records import Materials, read_records
from ming.middle.view import Officials, character_input
from ming.middle.watch import Watch
from ming.month_steps.agenda import Task
from ming.month_steps.materials import TITLES, Deliberation, linked_state, prompt


@dataclass
class Council(Materials):
    present: set[str]
    seats: dict[str, dict[str, list[str]]]
    prestige: int
    linked: dict[UUID, tuple[str, str]]
    date: dict[str, Any]
    signer: str = ""


async def take_seat(ctx: RunContext[Council], name: str) -> dict[str, Any]:
    """定下本旨由谁议处、署名，name 填 bench 所列官员的账本正名，一旨一人。返回他本人的档案、目录和本旨牵涉各方他所知的近况；此后 read_records 按他本人所知查。"""
    council = ctx.deps
    if name not in council.present:
        return {"refused": f"「{name}」查无正名或不在京在职、行动自由。请核对 bench，改由在京且未在途的自由官员议处。"}
    if council.signer not in ("", name):
        return {"refused": f"本旨议处官已定为{council.signer}，由他议处署名。"}
    council.signer, council.identity = name, Officials(people=[name])
    linked = linked_state(council.court, council.linked, council.date, council.identity)
    return prompt(council.court, council.identity, {"linked": linked}, date=council.date)


def origin_turn(night: NightView, turn: int | str | None) -> dict[str, Any]:
    try:
        index = int(turn) if turn is not None else 0
    except (TypeError, ValueError):
        return {}
    if not 1 <= index <= len(night.turns):
        return {}
    source = night.turns[index - 1]
    public_lines: list[str] = []
    whisper = False
    for line in source.scene.splitlines():
        text = line.lstrip()
        if text.startswith("【") and "】" in text:
            whisper = text.startswith("【王承恩·低语】")
        if not whisper:
            public_lines.append(line)
    return {"emperor_words": source.emperor_words, "hall": source.hall, "scene": "\n".join(public_lines)}


class Deliberations:
    agent = Agent(
        name="deliberation",
        output_type=PromptedOutput(Deliberation),
        deps_type=Council,
        tools=[take_seat, read_records],
        retries=1,
        instructions="你演外廷内阁票拟、六科封驳、部院议处。bench 按职务列出在京可到场的外廷议处官员，holders 为正任，acting 为暂署。先用 take_seat 定下由谁议处，再照他本人所知、立场与利害议处署名。origin_turn 是成旨当场，尊重在场者当日所诺，各人只据自己所知发言。旧旨官衔以 linked 所示现职为准，按需用 read_records 查档。" + "\n" + "\n".join((TITLES, ACTING, INTERIM, VERDICT, IMPERIAL_PUSH)),
    )

    def __init__(self, court: Court, model: Callable[[], Model]) -> None:
        self.court, self.model = court, model

    async def convene(self, tasks: list[Task], date: dict[str, Any], watch: Callable[[str], Watch]) -> None:
        pending = [t for t in tasks if t.entity.kind == "decree" and not t.secret and t.entity.data["night_id"]
                   and (not t.matter or t.backing)
                   and (not t.verdict or t.verdict["decision_key"] != (t.backing and t.backing["decision_key"]))]
        if not pending:
            return
        read = self.court.read
        present = set(read.capital_people())
        seats = read.outer_seats()
        bench = {role: {s["territory"] + s["office"]: names for s in seats if (names := [n for n in s[role] if n in present])}
                 for role in APPOINTMENT_ROLES}
        if not any(bench.values()):
            return
        prestige = read.entities("audit", kind="world")[0].data["imperial_prestige"]
        nights: dict[str, NightView] = {key: self.court.night(UUID(key)) for key in {t.entity.data["night_id"] for t in pending}}
        links = read.links([t.entity for t in pending])
        await gather_or_raise(*(self.review(
            t, date, watch(f"echo:{t.entity.id}"), Council(self.court, Officials(people=[]), present, bench, prestige, links[t.entity.id], date),
            origin_turn(nights[t.entity.data["night_id"]], t.entity.data.get("turn")),
        ) for t in pending))

    async def review(
        self, task: Task, date: dict[str, Any], watch: Watch, council: Council, turn: dict[str, Any],
    ) -> None:
        decree, backing = task.entity, task.backing
        decision = backing and backing["decision_key"]
        context: dict[str, Any] = {
            **({"endorsed": backing, "reconsider": task.verdict} if backing else {}),
            "decree": character_input(decree.model_dump(mode="json")), "imperial_prestige": council.prestige,
            "bench": council.seats, "origin_turn": turn,
        }
        inputs = character_input({"date": date, "era": self.court.read.era(), "context": context})
        output = await ask(self.agent, inputs, council, self.model(), watch)
        task.verdict = {**output.model_dump(), "decision_key": decision, "date": date}
        self.court.record(decree.id, [("deliberation", task.verdict),
                                      *self.court.read.in_force(decree, date, approved=output.verdict == "准")])


@Deliberations.agent.output_validator
def check_signer(ctx: RunContext[Council], output: Deliberation) -> Deliberation:
    if output.signer != ctx.deps.signer:
        raise ModelRetry(f"signer「{output.signer}」未经 take_seat 定为本旨议处官。未定的先定，已定的由他署名。")
    return output
