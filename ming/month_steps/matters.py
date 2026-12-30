"""Fix what the emperor must rule on and who petitions about it; nobody's words are written here."""

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from pydantic import Field
from pydantic_ai import Agent, PromptedOutput, RunContext
from pydantic_ai.models import Model

from ming.middle.calendar import previous_month
from ming.middle.court import Court
from ming.middle.declaration import EntityRef, StrictModel
from ming.middle.invoke import ask
from ming.middle.petitions import new_matter, petition_detail
from ming.middle.reading import Records
from ming.middle.records import Materials, read_records
from ming.middle.rules import fail
from ming.middle.view import FactView
from ming.middle.watch import Watch
from ming.month_steps.desk import Desk
from ming.month_steps.materials import desk_day, encode_inputs, known, linked_state
from ming.month_steps.petitions import DELIBERATION_OPTIONS, deliberation_options


class NewMatter(StrictModel):
    title: str = Field(min_length=1, description="题目，二十字内：什么事等皇帝定。")
    signers: list[str] = Field(min_length=1, description="为这件事上疏的人，人物正名。")
    about: list[EntityRef] = Field(description="这件事牵涉的人、事务、军队、官缺、库、地方，账本正名，一到六个；署名的人不用写。")


class NewMatters(StrictModel):
    matters: list[NewMatter]


@dataclass
class Docket(Materials):
    levies: set[str]


class Matters:
    agent = Agent(
        name="matters", output_type=PromptedOutput(NewMatters), deps_type=Docket, tools=[read_records], retries=1,
        instructions="""你给皇帝排案头。今天是 today。各线已落账的公开请裁提案见 proposals。案头优先聚焦当前最紧迫的四至六案大事，其余常务留待有司。fiscal_events 是到期饷率，每桩必列一次，在 about 标 historical_event 和 entity 正名。
按是否同一取舍合并提案，同一署名人的同一案不得拆成两件，只有须独立裁决的不同请求才分列。title 先点明事由，二十字以内，不冠冗长官衔。同案主张一致或跨部会办的，只列主责一人具疏（代为会题），不因多人附议拆成数封雷同奏疏；仅在立场或处置路线真正分歧时，才列至多两名不同主张的署名人并呈。
拟 title 前先核对 linked.state 中的现职 appointments、在途 transit_to 与 status。官缺已授人或受任者正在赴任途中，不得再写成空缺待补。
standing 是已有初驳与发回改票，保留原件，不再另列。旨意已定的事不再问，也不列要等旨意办出结果才能定的事。
你只定题目、署名人和牵涉的人与事，各人的话由本人去写。署名的人要与这件事相干、活着、能上疏，人在外地的也可以。名字用账本正名。皇帝在等，材料够就直接交，不必先查。""",
    )

    def __init__(self, court: Court, model: Callable[[], Model]) -> None:
        self.court, self.model = court, model

    def refused(self, closing: dict[str, Any]) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        decrees = {decree.id: decree for decree in self.court.read.month_decrees(closing)}
        links: dict[UUID, dict[UUID, tuple[str, str]]] = {}
        for decree, events in self.court.read.decree_events(list(decrees), closing).items():
            verdict = events.get("deliberation")
            # A decree sent back under the emperor's own hand is refused for good.
            if verdict is None or verdict["detail"]["verdict"] == "准" or verdict["detail"]["decision_key"] is not None:
                continue
            links = links or self.court.read.links(list(decrees.values()))
            found.append({
                **new_matter(verdict["detail"]["title"], [verdict["detail"]["signer"]], "deliberation"),
                "about": [list(pair) for pair in links[decree].values()], "decree_id": str(decree),
                "petition": (decree, verdict["detail"]["text"], deliberation_options(decrees[decree], verdict["detail"]["verdict"])),
            })
        return found

    def asked(self, desk: Desk) -> list[dict[str, Any]]:
        asks = {f.entity_id: f.detail["ask"] for f in desk.facts["worked"] if f.detail["secret"] and f.detail["ask"]}
        orders = self.court.read.secret_orders(list(asks))
        links = self.court.read.links(list(orders.values()))
        return [{
            **new_matter(asks[item], [decree.data["handler"]], "secret"), "secret": True,
            "about": [list(pair) for pair in links[decree.id].values()], "decree_id": str(decree.id), "item_id": str(item),
        } for item, decree in orders.items()]

    def returned(self) -> list[dict[str, Any]]:
        """Keep an original's signers together unless one drafter must write several independent revisions."""
        matters: dict[str, dict[str, Any]] = {}
        petitions = self.court.returned_petitions()
        if not petitions:
            return []
        active = {e.key for e in self.court.read.entities(
            "audit", kind="person", key=[p.detail["signer"] for p in petitions]) if e.data.get("status") in (None, "active")}
        for petition in petitions:
            signer = petition.detail["signer"]
            if signer not in active:
                continue
            key = petition.detail["matter_id"]
            if key in matters and signer in matters[key]["revises"]:
                key = petition.detail["id"]
            if key not in matters:
                matters[key] = {**new_matter(petition.detail["title"], [], "returned"), "about": petition.detail["about"]}
            matters[key]["signers"].append(signer)
            matters[key]["revises"][signer] = petition.detail["id"]
        return list(matters.values())

    async def run(self, desk: Desk, watch: Watch) -> None:
        """Only open proposals and standing obligations go into the public deliberation."""
        standing = [*self.refused(previous_month(desk.date)), *self.returned()]
        proposals = [f for kind in ("worked", "world_activity") for f in desk.facts[kind]
                     if not f.detail["secret"] and f.detail["proposal"]]
        due = self.court.read.levies_due(desk.date)
        new_matters: Sequence[NewMatter] = ()
        if proposals or due:
            deps = Docket(self.court, "open", {e["entity"] for e in due})
            inputs: dict[str, Any] = {
                "today": desk_day(desk.date), "fiscal_events": due,
                "proposals": [{"id": str(f.entity_id), "proposal": f.detail["proposal"]} for f in proposals],
                "standing": [{k: m[k] for k in ("id", "title", "signers", "source", "about")} for m in standing],
            }
            refs = {(kind, name) for f in proposals for kind, name in f.detail.get("proposal_about", ())}
            if ids := self.court.read.named_entities(_proposal_pairs(self.court.read, refs)):
                linked = linked_state(self.court, ids, desk.date, "open")
                if linked["state"]:
                    inputs["linked"] = linked
            output = await ask(self.agent, encode_inputs(inputs), deps, self.model(), watch)
            new_matters = output.matters
        matters: list[dict[str, Any]] = [*standing, *self.asked(desk), *({
            **new_matter(m.title, m.signers, "title"), "about": [[a.entity_type, a.entity] for a in m.about],
        } for m in new_matters)]
        related: list[tuple[FactView, None]] = []
        for matter in matters:
            if opened := matter.pop("petition", None):
                entity, text, dispositions = opened
                options = [DELIBERATION_OPTIONS[key].model_dump() for key in dispositions]
                related.append((FactView(entity_id=entity, kind="petition", emperor_words="", detail=petition_detail(
                    matter, matter["signers"][0], text, options) | {"date": desk.date, "dispositions": dispositions}), None))
        self.court.record(("calendar", "world"), [
            *(("matter", {**matter, "date": desk.date}) for matter in matters), ("matters_set", {"date": desk.date}),
        ], related=related)


type Pair = tuple[str, str]


def _proposal_pairs(read: Records, refs: set[Pair]) -> set[Pair]:
    # Proposals need current holders even when the title also names an office definition.
    rows = _about_rows(read, refs, proposals=True)
    return {pair for matches in rows.values() for pair in matches}


def _about_rows(read: Records, refs: set[Pair], *, proposals: bool = False) -> dict[Pair, tuple[Pair, ...]]:
    kinds: dict[str, set[str]] = {}
    for kind, name in refs:
        if not (proposals and kind in ("office", "incumbency")):
            kinds.setdefault(kind, set()).add(name)
    rows: dict[Pair, tuple[Pair, ...]] = {
        (kind, spelling): ((kind, row["key"]),) for kind, wanted in kinds.items()
        for row in read.named("open", kind, sorted(wanted)) for spelling in row["matches"]}
    missing = refs - rows.keys()
    titles = {(kind, name) for kind, name in missing if kind in ("office", "incumbency")}
    if titles:
        offices = read.resolve_offices("open", {name for _, name in titles})
        for ref in titles:
            rows[ref] = offices.get(ref[1], ())
    for kind, alternate in (("region", "territory"), ("territory", "region")):
        wanted = {name for k, name in missing if k == kind}
        if wanted:
            for row in read.named("open", alternate, sorted(wanted)):
                for name in row["matches"]:
                    rows[kind, name] = ((alternate, row["key"]),)
    return rows


@Matters.agent.output_validator
def references(ctx: RunContext[Docket], output: NewMatters) -> NewMatters:
    read = ctx.deps.court.read
    known(ctx.deps.court, {
        f"matters[{i}].signers[{j}]": name for i, m in enumerate(output.matters) for j, name in enumerate(m.signers)})
    rows = _about_rows(read, {(a.entity_type, a.entity) for m in output.matters for a in m.about})
    missing: list[dict[str, Any]] = []
    for i, matter in enumerate(output.matters):
        resolved: dict[tuple[str, str], EntityRef] = {}
        for j, about in enumerate(matter.about):
            pairs = rows.get((about.entity_type, about.entity), ())
            if not pairs:
                missing.append({"field": f"matters[{i}].about[{j}]", "current": about.model_dump()})
            for pair in pairs:
                if pair not in resolved:
                    resolved[pair] = EntityRef(entity_type=pair[0], entity=pair[1])
        matter.about = list(resolved.values())
    if missing:
        if len(missing) == 1:
            fail(missing[0]["field"], missing[0]["current"], "账本里已有的实体", "用 read_records 查正名，或去掉这一个，重交整份。")
        fail("matters.about", missing, "账本里已有的实体", "用 read_records 查正名，或去掉查不到的条目，重交整份。")
    listed = [a.entity for m in output.matters for a in m.about
              if a.entity_type == "historical_event" and a.entity in ctx.deps.levies]
    if Counter(listed) != Counter(ctx.deps.levies):
        fail("fiscal_events", listed, sorted(ctx.deps.levies), "各到期饷率必列一次，在 about 中注明历史事件。")
    return output
