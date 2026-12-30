"""Each petitioner writes in his own voice, from what he himself may know."""

from collections.abc import Callable
from typing import Any
from uuid import UUID

from pydantic_ai import Agent, PromptedOutput
from pydantic_ai.models import Model

from ming.middle.calendar import previous_month
from ming.middle.concepts import ACTING, HANDLER, SECRET
from ming.middle.court import Court
from ming.middle.invoke import ask, gather_or_raise
from ming.middle.petitions import Petition
from ming.middle.records import Materials, read_records
from ming.middle.view import Officials
from ming.middle.watch import Watch
from ming.month_steps.desk import Desk, Matter
from ming.month_steps.materials import TITLES, UNHANDLED, desk_day, errand, linked_state, prompt
from ming.month_steps.petitions import stood, written


class Voices:
    agent = Agent(
        name="petition", output_type=PromptedOutput(Petition), deps_type=Materials, tools=[read_records], retries=1,
        instructions="""你演上奏的官员，只演输入里 speakers 这一个人。今天是输入的 today。title 是眼前等皇帝定的一件事，你为它上一疏。按输入 catalogue 用 read_records 查你本人所知的材料，一次可以点名多个，查够就写；照你本人的所知、立场和利害说话，不知道的就说不知道。context.linked 已附本案牵涉实体的当前实况与近期纪事，够用就直接起草，缺的再用 read_records 查。奏报口吻，人物才具、操守以言行呈现。
正文二百字内，先说主张，再说缘由。options 是你请皇帝批的处置，一到三个，都是真正可行的办法：title 一句处置，用人的写明是谁，拨银的写明哪个库、多少两；note 用一句白话说清批后谁参与、具体怎么办、付什么代价，参与者和处置须与 title 一致。同疏若列多项拨银方案，须在金额或处置办法上有实质区别，不得把同一笔银数换个说法再列一项。
凡直接拨付现银，cost_wan 按出银的库分填万两数，太仓用「国库」，内帑用「内库」，两库合拨各填各数，与题中金额相符；其余填 {}。
户部、地方官议清丈，按本省 registered_land（在册）、hidden_land（尚隐），单位万亩，奏明册数与估数。以试丈几万亩、升科仅增银数百至数千两，对照全省数百万亩隐田，说明何以须通省清丈或令田主自报方能广税源。
public_decrees 是上月皇帝新下的全部明旨与御批，和他上月裁定的封驳件：verdict 是外廷议处的结果，「准」是颁行，空的是尚未议完；ruling 是外廷封驳之后皇帝对这道旨的处置；两样都没有的是御批，不经议处。verdict 为「驳」或「中旨亦不可颁」时，除非 ruling.title 明示「强颁」，一律按未颁处理。颁行也不等于执行。凡涉及现职、身份或案情，须据 context.linked 或 read_records 核实，仍在任不得称已罢，仍抵赖不得称已招，未落实的进展不得编造。已经裁定的事不再请裁，留中的日后可以再上疏。
输入有 original 的，是你奉旨改票：原案皇帝不取，另拟办法，不复述原案。输入有 errand 的，是你承办的密令，这一疏就是给皇帝的密报：先说办到哪一步，再说要他拿主意的事。
""" + "\n".join((TITLES, UNHANDLED, ACTING, SECRET, HANDLER)),
    )

    def __init__(self, court: Court, model: Callable[[], Model]) -> None:
        self.court, self.model = court, model

    async def run(self, desk: Desk, written: Callable[[], None], watch: Callable[[str], Watch]) -> None:
        missing = [(matter, signer) for matter in desk.matters.values() for signer in matter.missing]
        if not missing:
            return
        people = self.court.read.named_entities(("person", signer) for _, signer in missing)
        ids = {name: person for person, (_, name) in people.items()}
        returned = {f.detail["id"]: f.detail for f in self.court.returned_petitions()} if any(m.revises for m, _ in missing) else {}
        secret = [UUID(m.decree_id) for m, _ in missing if m.secret and m.decree_id]
        decrees = {str(e.id): e for e in self.court.read.entities("audit", ids=secret)} if secret else {}

        public = self.public_decrees(previous_month(desk.date))

        async def one(matter: Matter, signer: str) -> None:
            # Only his own errand's request may speak of a secret.
            identity = Officials(people=[signer], exclude_secrets=not matter.secret, drafting=desk.date)
            context: dict[str, Any] = {"matter_id": matter.id, "title": matter.title, "public_decrees": public}
            if original := returned.get(matter.revises.get(signer)):
                context["original"] = [{k: original[k] for k in ("signer", "text", "options")}]
            if matter.secret:
                assert matter.decree_id is not None
                context["errand"] = errand(self.court, decrees[matter.decree_id], identity, desk.date, UUID(matter.item_id or matter.decree_id))
            detail = await self.write(matter, identity, context, watch(f"petition:{matter.id}:{signer}"))
            self.court.record(ids[signer], [("petition", detail)])
            written()

        await gather_or_raise(*(one(matter, signer) for matter, signer in missing))

    def public_decrees(self, closing: dict[str, Any]) -> list[dict[str, Any]]:
        """Every open decree issued or ruled on in the month and how it stands, whoever was in the hall (ADR 0163)."""
        decrees = [decree for decree in self.court.read.month_decrees(closing) if not decree.data["secret"]]
        events = self.court.read.decree_events([decree.id for decree in decrees], closing)
        return [{"id": str(decree.id), **stood(decree, events[decree.id])} for decree in decrees]

    async def write(
        self, matter: Matter, identity: Officials, context: dict[str, Any], watch: Watch,
    ) -> dict[str, Any]:
        date = identity.drafting
        assert date is not None
        about_ids = self.court.read.named_entities((kind, key) for kind, key in matter.about)
        if about_ids:
            context["linked"] = linked_state(self.court, about_ids, date, identity)
        inputs = {**prompt(self.court, identity, context, date=date), "today": desk_day(date)}
        petition = await ask(self.agent, inputs, Materials(self.court, identity), self.model(), watch)
        return {**written(
            {"id": matter.id, "title": matter.title, "about": matter.about, "secret": matter.secret, "revises": matter.revises},
            identity.people[0], petition,
        ), "date": date}
