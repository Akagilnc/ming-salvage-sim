"""The outer court's verdict on one decree."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from pydantic_ai import Agent, ModelRetry, PromptedOutput, RunContext
from pydantic_ai.models import Model

from ming.middle.court import Court
from ming.middle.concepts import ACTING, IMPERIAL_PUSH, INTERIM, VERDICT
from ming.middle.invoke import ask, gather_or_raise
from ming.middle.night import NightView
from ming.middle.records import Materials, read_records
from ming.middle.view import character_input
from ming.middle.watch import Watch
from ming.month_steps.agenda import Task
from ming.month_steps.materials import TITLES, Deliberation, linked_state, prompt


@dataclass
class Council(Materials):
    present: set[str]
    seats: list[dict[str, Any]]
    prestige: int
    links: dict[UUID, dict[UUID, tuple[str, str]]]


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
        tools=[read_records],
        retries=1,
        instructions="你演外廷内阁票拟、六科封驳、部院议处。bench 列各官缺正任、暂署和不能到场者，按职掌与实况由在京可任事者署名议处。origin_turn 是成旨当场，尊重在场者当日所诺，各人只据自己所知发言。旧旨官衔以 linked 所示现职为准，按需用 read_records 查档。" + "\n" + "\n".join((TITLES, ACTING, INTERIM, VERDICT, IMPERIAL_PUSH)),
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
        members = {name for s in seats for name in s["holders"] + s["acting"]}
        if not members.intersection(present):
            return
        away = read.entities("audit", kind="person", key=sorted(members - present)) if members - present else ()
        absent = {p.key: {k: p.data.get(k) for k in ("location", "status", "transit_to")} for p in away}
        bench = [{"官职": s["office"], "正任": s["holders"], "暂署": s["acting"],
                  "不能到场": {n: absent[n] for n in s["holders"] + s["acting"] if n in absent}} for s in seats]
        prestige = read.entities("audit", kind="world")[0].data["imperial_prestige"]
        nights: dict[str, NightView] = {key: self.court.night(UUID(key)) for key in {t.entity.data["night_id"] for t in pending}}
        links = read.links([t.entity for t in pending])
        await gather_or_raise(*(self.review(
            t, date, watch(f"echo:{t.entity.id}"), Council(self.court, "open", present, bench, prestige, links),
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
        if linked := council.links.get(decree.id):
            context["linked"] = linked_state(self.court, linked, date, council.identity)
        inputs = prompt(self.court, council.identity, context, date=date)
        output = await ask(self.agent, inputs, council, self.model(), watch)
        task.verdict = {**output.model_dump(), "decision_key": decision, "date": date}
        self.court.record(decree.id, [("deliberation", task.verdict),
                                      *self.court.read.in_force(decree, date, approved=output.verdict == "准")])


@Deliberations.agent.output_validator
def check_signer(ctx: RunContext[Council], output: Deliberation) -> Deliberation:
    if output.signer not in ctx.deps.present:
        raise ModelRetry(f"signer「{output.signer}」查无正名或不在京在职、行动自由。请核对 bench 与人物档案，改由在京且未在途的自由官员署名。")
    return output
