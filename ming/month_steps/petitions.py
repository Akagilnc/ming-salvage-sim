"""Fixed petition options and what the emperor's answer records (ADR 0167: an answer is a decree)."""

from functools import partial
from typing import Any
from uuid import UUID

from ming.middle.court import Court, Entity
from ming.middle import opening
from ming.middle.petitions import Petition, PetitionOption, petition_detail
from ming.middle.view import EntityView, FactView
from ming.month_steps.desk import Matter


RETURNED = PetitionOption(title="发回改票", note="发回原案，由在职者改票；改好的奏疏下月再呈。")
HELD = PetitionOption(title="留中", note="压下不颁，也不发回；此事就此答过，不自动再议，大臣日后可自行再上疏。")
DELIBERATION_OPTIONS = {
    "forced": PetitionOption(title="强颁", note="不顾外廷封驳，以中旨强行颁出；颁出即付皇威，朝野各派与士民各有反应。"),
    "withdrawn": PetitionOption(title="收回", note="收回此道旨意，不颁不议；收回本身不另付代价。"),
    "held": HELD,
    "endorsed": PetitionOption(title="御笔强推", note="皇帝亲署御笔手敕担名，发外廷复议，下月见分晓：准则办理，驳则抗旨不颁，不再呈请。"),
}


def written(matter: dict[str, Any], signer: str, petition: Petition) -> dict[str, Any]:
    """Append the fixed choices in display order, keeping each disposition with its option."""
    fixed = {} if matter["secret"] else {"returned": RETURNED}
    fixed["held"] = HELD
    options = [o.model_dump() for o in (*petition.options, *fixed.values())]
    return petition_detail(matter, signer, petition.text, options) | {
        "dispositions": [None] * len(petition.options) + list(fixed),
    }


build_opening = partial(opening.build_opening, written)


def deliberation_options(decree: EntityView, verdict: str) -> list[str]:
    dispositions = (["forced"] if verdict == "驳" else []) + ["withdrawn", "held"]
    if verdict == "驳" and not decree.data.get("endorsements"):
        dispositions.append("endorsed")
    return dispositions


def stood(decree: EntityView, history: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """An open decree as that month left it: what the outer court said of it, and how the emperor disposed of one it had turned back.
    How a petition was answered is in the decree's own text."""
    issued, verdict, ruled = (history.get(kind) for kind in ("decreed", "deliberation", "ruled"))
    found: dict[str, Any] = {"text": decree.data["text"]}
    if decree.data["deliberator"] and (issued or verdict):
        found["verdict"] = verdict["detail"]["verdict"] if verdict else ""
    if ruled:
        found["title"] = ruled["detail"]["title"]
    if ruled and not issued:
        found["ruling"] = DELIBERATION_OPTIONS[ruled["detail"]["disposition"]].model_dump()
    return found


def answer(court: Court, matter: Matter, petition: FactView, option: int) -> None:
    """Record one answer and, on the last answer, the matter's ruling in the same commit."""
    date = petition.detail["date"]
    chosen = petition.detail["options"][option]
    decided = petition.detail["dispositions"][option]
    choice = {
        "petition_id": petition.detail["id"], "matter_id": matter.id, "option": option, **chosen,
        "disposition": decided, "secret": matter.secret, "date": date,
    }
    related = [(FactView(entity_id=petition.entity_id, kind="choice", emperor_words="", detail=choice), None)]
    if [p.detail["id"] for p in matter.open] != [petition.detail["id"]] or matter.missing:
        court.record(petition.entity_id, [], related=related)
        return
    ruled = {"matter_id": matter.id, "title": matter.title, "disposition": decided, "secret": matter.secret, "date": date}
    if matter.source == "deliberation":
        assert matter.decree_id is not None
        events = [("ruled", ruled)]
        if decided == "forced":
            decree = court.read.entities("audit", ids=[petition.entity_id])[0]
            events.extend(court.read.in_force(decree, date, approved=False, forced=True))
        elif decided == "endorsed":
            backing = {"endorser": "御笔", "form": "御笔手敕", "decision_key": {k: choice[k] for k in ("petition_id", "option")}}
            events.append(("endorsed", {**backing, "date": date}))
        court.record(UUID(matter.decree_id), events, related=related)
        return
    answers = {**matter.answers, choice["petition_id"]: choice}
    signers = list(dict.fromkeys(p.detail["signer"] for p in matter.petitions))
    data: dict[str, Any] = {
        "text": f"御批《{matter.title}》：" + "；".join(
            f"{p.detail['signer']}疏，{answers[p.detail['id']]['title']}" for p in matter.petitions),
        "origin": "emperor", "secret": matter.secret, "handler": signers[0] if matter.secret else None, "deliberator": None, "turn": None,
        "people": [] if matter.secret else signers, "endorsements": [], "interim": False, "night_id": None,
    }
    decree = Entity("decree", "", "", data)
    if matter.secret:
        ruled.update(origin_ref=matter.decree_id, source_item=matter.item_id)
    if all(a["disposition"] == "held" for a in answers.values()):
        court.record(decree, [("ruled", ruled)], related=related)
        return
    if not matter.secret:
        for signatory in dict.fromkeys(p.entity_id for p in matter.petitions):
            related.append((FactView(entity_id=signatory, kind="decreed", emperor_words="",
                                     detail={"decree_id": str(decree.id), "date": date}), None))
    court.record(decree, [("decreed", {**data, "date": date}), ("landed", {"date": date}), ("ruled", ruled)], related=related)
