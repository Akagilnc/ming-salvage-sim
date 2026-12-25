"""What the emperor has not touched, reported by whoever is in charge, then who asks to be received."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any

from pydantic import Field
from pydantic_ai import Agent, RunContext
from pydantic_ai.models import Model

from ming.middle.court import Court
from ming.middle.declaration import Declaration
from ming.middle.invoke import invoke
from ming.middle.records import read_records
from ming.middle.watch import Watch
from ming.month_steps.bench import DECLARING, Bench, Notes, declare, tell
from ming.month_steps.desk import Desk
from ming.month_steps.materials import desk_day


@dataclass(kw_only=True)
class WorldBench(Bench):
    announce: Callable[[], None]
    # The call itself, over as soon as its last word is in.
    writing: asyncio.Timeout


async def waiting(
    ctx: RunContext[WorldBench],
    line: Annotated[str, Field(description="今夜谁求见、为什么，每人一句；没有人求见就写无人求见。")],
) -> dict[str, Any]:
    """候见：整个月的最后一件，交了就写完了。"""
    court = ctx.deps.court
    calendar = court.read.calendar()
    if Desk(court, calendar.data).section("waiting"):
        return {"refused": "候见已经交过了。"}
    court.record(calendar.id, [("desk", {
        "section": "waiting", "line": line, "detail": "", "text": line, "date": calendar.data,
    })])
    ctx.deps.announce()
    if not ctx.deps.proposed:
        ctx.deps.writing.reschedule(0)
    return {"recorded": True}


class World:
    agent = Agent(
        name="world", deps_type=WorldBench, output_type=str, retries=1,
        tools=[read_records, declare, tell, waiting],
        instructions="""你推演真实世界，办皇帝没有碰的事。今天是输入的 today，皇帝坐到案头；输入 told 是这一个月里各道旨意、御批办成了什么，都已经入账，你接着它们往下走，不改它们，也不重报。on_desk 是正等皇帝拿主意的事，你不替他定。
天下五到八处，从输入 since 到 today 各有什么动静，由该管的人报上来。这个月牵动过的人和事已经附在 linked，不必再查；别处要用的事务、军队、地方、势力，用 read_records 查一轮，一次点齐。各处的声明用 declare 在一轮里一起交，每处一个编号；下一轮照回报用 tell 一起交话，只写 line，写明由谁报来。声明被拒，照原因改交一次；再被拒，就照没有办成写。already 里的几处已经呈上，不再写。
最后用 waiting 交今夜的候见：谁求见、为什么，每人一句，只从此刻人在京师、行动自由的人里出；没有人求见也交。交了候见就停笔，只回一个「完」字，不作总结。皇帝在等，第一轮就动手。
"""+ DECLARING,
    )

    def __init__(self, court: Court, model: Callable[[], Model]) -> None:
        self.court, self.model = court, model

    async def run(self, inputs: dict[str, Any], announce: Callable[[], None], watch: Watch) -> None:
        await watch.run(lambda: self.write(inputs, announce))

    async def write(self, inputs: dict[str, Any], announce: Callable[[], None]) -> None:
        """An inattentive call is asked once more for what it left out."""
        for _ in range(2):
            desk = Desk.current(self.court)
            if desk.section("waiting"):
                return
            await self.call(desk, inputs, announce)
        if not Desk.current(self.court).section("waiting"):
            raise RuntimeError("模型没有交候见")

    async def call(self, desk: Desk, inputs: dict[str, Any], announce: Callable[[], None]) -> None:
        """Nobody waits for the model to say it is done: the call ends with whoever asks to be received."""
        writing = asyncio.timeout(None)
        try:
            async with writing:
                result = await invoke(
                    self.agent, {
                        "today": desk_day(desk.date), **inputs,
                        "on_desk": [m.title for m in desk.matters.values() if not m.secret],
                        "already": [f.detail["line"] for f in desk.section("world")],
                        "arrivals": self.court.read.journeys_due(desk.date),
                        "catalogue": self.court.read.query("world"), "affairs": self.court.read.query("world", "affair"),
                    },
                    deps=WorldBench(
                        self.court, "world", (), lambda item, words, declaration, _: notes(words, declaration),
                        lambda item, entry: announce(), announce=announce, writing=writing,
                    ), model=self.model(),
                )
        except TimeoutError:
            if not writing.expired():
                raise
        else:
            self.court.log.info("model output: %s", result.output)


def notes(words: dict[str, Any], declaration: Declaration) -> Notes | str:
    """A line hangs on the first thing it changed, or on the calendar when it changed none."""
    if "ask" in words or not words["line"]:
        return "天下事用 tell 交一句话。"
    first = next(((f.entity_type, f.entity) for f in declaration.facts), ("calendar", "world"))
    return [(first, "desk", {"section": "world", **words, "text": words["line"] + words["detail"]})]
