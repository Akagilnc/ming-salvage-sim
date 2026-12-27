"""Each unfinished secret errand's own report."""

from collections.abc import Callable
from typing import Any
from uuid import UUID

from pydantic_ai import Agent
from pydantic_ai.models import Model

from ming.middle.court import Court
from ming.middle.concepts import HANDLER, PEOPLE, SECRET
from ming.middle.invoke import ask, gather_or_raise
from ming.middle.records import Materials, read_records
from ming.middle.view import EntityView, Officials, character_input
from ming.middle.watch import Watch
from ming.month_steps.desk import Desk
from ming.month_steps.materials import came_of, prompt


UNHANDLED = "材料里有 unhandled 的，这次经办未成，照实报没有办成。"


def errand(court: Court, decree: EntityView, identity: Officials, date: dict[str, Any], item: UUID) -> dict[str, Any]:
    """The order, what this month's work on it did, and what its handler knows came of it."""
    return {
        "decree": character_input(decree.model_dump(mode="json")),
        "item_id": str(item),
        "facts": [f.model_dump(mode="json", exclude={"emperor_words"}) for f in came_of(court, identity, [item], date)],
        "products": [f.model_dump(mode="json", exclude={"emperor_words"}) for f in court.read.facts(
            "audit", entity_id=decree.id, kind=("completed", "handled"), date=date, detail={"item_id": str(item)})],
        **({"unhandled": True} if court.read.has_facts(item, "unhandled", date=date) else {}),
    }


class Secrets:
    agent = Agent(
        name="secret_report",
        output_type=str,
        deps_type=Materials,
        tools=[read_records],
        instructions="按本月实况与风声，用本旨承办人复命的口吻给皇帝写这一道密令的密报，只报事，不请旨。按 catalogue 用 read_records 查本人所知材料，按本人的立场与利害复命；查得什么、听得什么、尚有何难处，由承办人据其所知复命。人物的打算与文字由你发挥。" + "\n" + "\n".join((UNHANDLED, SECRET, HANDLER, PEOPLE)),
    )

    def __init__(self, court: Court, model: Callable[[], Model]) -> None:
        self.court, self.model = court, model

    async def run(self, desk: Desk, written: Callable[[], None], watch: Callable[[str], Watch]) -> None:
        await gather_or_raise(*(
            self.report(item, decree, desk.date, written, watch(f"reports:{item}"))
            for item, decree in self.court.read.secret_orders(desk.unreported).items()
        ))

    async def report(
        self, item: UUID, decree: EntityView, date: dict[str, Any], written: Callable[[], None], watch: Watch,
    ) -> None:
        identity = Officials(people=[decree.data["handler"]])
        inputs = prompt(self.court, identity, errand(self.court, decree, identity, date, item), date=date)
        text = await ask(self.agent, inputs, Materials(self.court, identity), self.model(), watch)
        self.court.record(decree.id, [("secret_report", {"text": text, "date": date, "item_id": str(item)})])
        written()
