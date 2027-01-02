"""Each petitioner writes in his own voice, from what he himself may know."""

from collections.abc import Callable
from typing import Any
from uuid import UUID

from pydantic_ai import Agent, PromptedOutput
from pydantic_ai.models import Model

from ming.middle.calendar import previous_month
from ming.middle.concepts import ACTING, FISCAL_SUBSTRATE, HANDLER, LAND_SURVEY, PUBLIC_DECREES, SECRET, public_decrees
from ming.middle.court import Court
from ming.middle.invoke import ask, gather_or_raise
from ming.middle.petitions import Petition
from ming.middle.records import Materials, read_records
from ming.middle.translate import answer_format
from ming.middle.view import Officials
from ming.middle.watch import Watch
from ming.month_steps.desk import Desk, Matter
from ming.month_steps.materials import TITLES, UNHANDLED, desk_day, errand, linked_state, prompt
from ming.month_steps.petitions import stood, written


class Voices:
    agent = Agent(
        name="petition", output_type=PromptedOutput(Petition, template=False), deps_type=Materials, tools=[read_records], retries=1,
        instructions=["""你演上奏的官员，只演输入里 speakers 这一个人。今天是输入的 today，era 是现行年号。title 是眼前等皇帝定的一件事，你为它上一疏。按输入 catalogue 用 read_records 查你本人所知的材料，一次可以点名多个，查够就写；照你本人的所知、立场和利害说话，不知道的就说不知道。context.linked 已附本案牵涉实体的当前实况与近期纪事，够用就直接起草，缺的再用 read_records 查。奏报口吻，人物才具、操守以言行呈现。
正文先说主张，再说缘由。options 是你请皇帝批的处置，都是真正可行的办法：title 一句处置，用人的写明是谁，拨银的写明哪个库、多少两；note 用一句白话说清批后谁参与、具体怎么办、付什么代价，参与者和处置须与 title 一致。同疏若列多项拨银方案，须在金额或处置办法上有实质区别，不得把同一笔银数换个说法再列一项。
仅从太仓、新饷库、内帑直接新拨现银时，cost_wan 按出银的库分填万两数，太仓用「国库」，辽饷专账用「新饷库」，内帑用「内库」，几库合拨各填各数，与题中金额相符；动用已拨事务专款或省库存留均填 {}。
军饷积欠以 context.linked 中结算后的军队 arrears（万两）为准，勿沿用月内 worked 旧数。议钱粮须顾省库存留能否支外官俸与宗禄，地方或户部可因情请留起运、调江南协济或暂缓宗禄。
context.submitted 是本案已经递上、你已读过的他疏。同案分疏从本人权责与利害出发，在时机、路径、人选、银源或权责上提出实质不同的办法。title 若称依某人疏，须核明署名及原请立场。
凡涉及现职、身份或案情，须据 context.linked 或 read_records 核实，仍在任不得称已罢，仍抵赖不得称已招，未落实的进展不得编造。已经裁定的事不再请裁，留中的日后可以再上疏。
输入有 original 的，是你奉旨改票：原案皇帝不取，按 original 中 note 所附圣意另拟办法，无附言自行改拟，不复述原案。输入有 errand 的，是你承办的密令，这一疏就是给皇帝的密报：先说办到哪一步，再说要他拿主意的事。
""" + "\n".join((TITLES, UNHANDLED, LAND_SURVEY, FISCAL_SUBSTRATE, PUBLIC_DECREES, ACTING, SECRET, HANDLER)), answer_format(Petition)],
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

        public = public_decrees(self.court.read, previous_month(desk.date), stood)

        async def one(matter: Matter, signer: str, submitted: list[dict[str, Any]]) -> dict[str, Any]:
            # Only his own errand's request may speak of a secret.
            identity = Officials(people=[signer], exclude_secrets=not matter.secret, drafting=desk.date)
            context: dict[str, Any] = {"matter_id": matter.id, "title": matter.title, "public_decrees": public}
            if submitted:
                context["submitted"] = [{k: p[k] for k in ("signer", "text", "options")} for p in submitted]
            if original := returned.get(matter.revises.get(signer)):
                context["original"] = [{k: original[k] for k in ("signer", "text", "options", "note")}]
            if matter.secret:
                assert matter.decree_id is not None
                context["errand"] = errand(self.court, decrees[matter.decree_id], identity, desk.date, UUID(matter.item_id or matter.decree_id))
            detail = await self.write(matter, identity, context, watch(f"petition:{matter.id}:{signer}"))
            self.court.record(ids[signer], [("petition", detail)])
            written()
            return detail

        async def in_turn(matter: Matter) -> None:
            submitted = [p.detail for p in matter.petitions]
            for signer in matter.missing:
                submitted.append(await one(matter, signer, submitted))

        await gather_or_raise(*(in_turn(matter) for matter in desk.matters.values()))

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
