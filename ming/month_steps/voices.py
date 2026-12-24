"""Each petitioner writes in his own voice, from what he himself may know."""

from collections.abc import Callable
from typing import Any
from uuid import UUID

from pydantic_ai import Agent, PromptedOutput
from pydantic_ai.models import Model

from ming.middle.concepts import ACTING, HANDLER, SECRET
from ming.middle.court import Court
from ming.middle.invoke import gather_or_raise, invoke
from ming.middle.records import Materials, read_records
from ming.middle.view import Officials
from ming.middle.watch import Watch
from ming.month_steps.desk import Desk, Matter
from ming.month_steps.materials import Petition, desk_day, prompt
from ming.month_steps.matters import petition_detail
from ming.month_steps.petitions import DELIBERATION_OPTIONS, RETURNED
from ming.month_steps.secrets import errand


class Voices:
    agent = Agent(
        name="petition", output_type=PromptedOutput(Petition), deps_type=Materials, tools=[read_records], retries=1,
        instructions="""你演上奏的官员，只演输入里 speakers 这一个人。今天是输入的 today。title 是眼前等皇帝定的一件事，你为它上一疏。按输入 catalogue 用 read_records 查你本人所知的材料，一次可以点名多个，查够就写；照你本人的所知、立场和利害说话，不知道的就说不知道。奏报口吻，人物才具、操守以言行呈现。
正文二百字内，先说主张，再说缘由。options 是你请皇帝批的处置，一到三个，都是真正可行的办法：title 一句处置，用人的写明是谁，拨银的写明哪个库、多少两；note 一行，批了会怎么办、付什么代价。
输入有 original 的，是你奉旨改票：原案皇帝不取，另拟办法，不复述原案。输入有 errand 的，是你承办的密令，这一疏就是给皇帝的密报：先说办到哪一步，再说要他拿主意的事。
""" + "\n".join((ACTING, SECRET, HANDLER)),
    )

    def __init__(self, court: Court, model: Callable[[], Model]) -> None:
        self.court, self.model = court, model

    async def run(self, desk: Desk, written: Callable[[], None], watch: Callable[[str], Watch]) -> None:
        missing = [(matter, signer) for matter in desk.matters.values() for signer in matter.missing]
        if missing:
            people = self.court.read.named_entities(("person", signer) for _, signer in missing)
            ids = {name: person for person, (_, name) in people.items()}
            await gather_or_raise(*(
                self.write(matter, signer, ids[signer], written, watch(f"petition:{matter.id}:{signer}"))
                for matter, signer in missing
            ))

    async def write(
        self, matter: Matter, signer: str, person: UUID, written: Callable[[], None], watch: Watch,
    ) -> None:
        # Only his own errand's request may speak of a secret.
        identity = Officials(people=[signer], exclude_secrets=not matter.secret)
        calendar = self.court.read.calendar()
        inputs = {**prompt(self.court, identity, self.context(matter, signer, identity), date=calendar.data),
                  "today": desk_day(calendar.data)}
        result = await watch.run(lambda: invoke(
            self.agent, inputs, deps=Materials(self.court, identity), model=self.model(),
        ))
        self.court.log.info("model output: %s", result.output.model_dump_json())
        shelved = DELIBERATION_OPTIONS["held"] if matter.secret else RETURNED
        detail = petition_detail(
            {"id": matter.id, "title": matter.title, "about": matter.about, "secret": matter.secret, "revises": matter.revises},
            signer, result.output.text, [o.model_dump() for o in (*result.output.options, shelved)],
        )
        self.court.record(person, [("petition", {**detail, "date": calendar.data})])
        written()

    def context(self, matter: Matter, signer: str, identity: Officials) -> dict[str, Any]:
        context: dict[str, Any] = {"title": matter.title}
        if original := matter.revises.get(signer):
            context["original"] = [
                {k: f.detail[k] for k in ("signer", "text", "options")} for f in self.court.returned_petitions()
                if f.detail["id"] == original
            ]
        if matter.secret:
            assert matter.decree_id is not None
            context["errand"] = errand(self.court, UUID(matter.decree_id), identity)
        return context
