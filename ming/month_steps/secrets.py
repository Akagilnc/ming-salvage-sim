"""Each unfinished secret errand's own report."""

from collections.abc import Callable
from typing import Any
from uuid import UUID

from pydantic_ai import Agent
from pydantic_ai.models import Model

from ming.middle.court import Court
from ming.middle.concepts import HANDLER, PEOPLE, SECRET
from ming.middle.invoke import gather_or_raise, invoke
from ming.middle.records import Materials, read_records
from ming.middle.view import EntityView, Officials, character_input
from ming.middle.watch import Watch
from ming.month_steps.materials import prompt


def errand(court: Court, decree: UUID, identity: Officials) -> dict[str, Any]:
    """The order, what this month's work on it did, and what its handler knows came of it."""
    date = court.read.calendar().data
    return {
        "decree": character_input(court.read.entities("audit", ids=[decree])[0].model_dump(mode="json")),
        "facts": [f.model_dump(mode="json", exclude={"emperor_words"}) for f in court.read.facts(
            identity, kind=("changed", "received", "reported"), date=date, detail={"origin_ref": str(decree)})],
        "products": [f.model_dump(mode="json", exclude={"emperor_words"}) for f in court.read.facts(
            "audit", entity_id=decree, kind=("completed", "handled"), date=date)],
    }


class Secrets:
    agent = Agent(
        name="secret_report",
        output_type=str,
        deps_type=Materials,
        tools=[read_records],
        instructions="按本月实况与风声，用本旨承办人复命的口吻给皇帝写这一道密令的密报，只报事，不请旨。按 catalogue 用 read_records 查本人所知材料，按本人的立场与利害复命；查得什么、听得什么、尚有何难处，由承办人据其所知复命。人物的打算与文字由你发挥。" + "\n" + "\n".join((SECRET, HANDLER, PEOPLE)),
    )

    def __init__(self, court: Court, model: Callable[[], Model]) -> None:
        self.court, self.model = court, model

    async def run(self, ids: list[UUID], written: Callable[[], None], watch: Callable[[str], Watch]) -> None:
        decrees = self.court.read.entities("audit", ids=ids) if ids else ()
        await gather_or_raise(*(self.report(decree, written, watch("reports")) for decree in decrees))

    async def report(self, decree: EntityView, written: Callable[[], None], watch: Watch) -> None:
        identity = Officials(people=[decree.data["handler"]])
        date = self.court.read.calendar().data
        inputs = prompt(self.court, identity, errand(self.court, decree.id, identity), date=date)
        result = await watch.run(lambda: invoke(
            self.agent, inputs, deps=Materials(self.court, identity), model=self.model(),
        ))
        self.court.log.info("model output: %s", result.output)
        self.court.record(decree.id, [("secret_report", {"text": result.output, "date": date})])
        written()
