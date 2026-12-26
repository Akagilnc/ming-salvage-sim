"""Fixed petition options and what the emperor's answer records (ADR 0167: an answer is a decree)."""

from typing import Any
from uuid import UUID

from ming.middle.court import Court, Entity
from ming.middle.petitions import RETURNED, PetitionOption
from ming.middle.view import EntityView, FactView
from ming.month_steps.agenda import History
from ming.month_steps.desk import Matter


DELIBERATION_OPTIONS = {
    "forced": PetitionOption(title="强颁", note="不顾外廷封驳，以中旨强行颁出；颁出即付皇威，相关派系、阶级各有反应。"),
    "withdrawn": PetitionOption(title="收回", note="收回此道旨意，不颁不议；收回本身不另付代价。"),
    "held": PetitionOption(title="留中", note="压下不颁，也不发回；此事就此答过，不自动再议，大臣日后可自行再上疏。"),
    "endorsed": PetitionOption(title="御笔强推", note="皇帝亲署御笔手敕担名，发外廷复议，下月见分晓：准则办理，驳则抗旨不颁，不再呈请。"),
}


def deliberation_options(decree: EntityView, verdict: str) -> list[PetitionOption]:
    dispositions = (["forced"] if verdict == "驳" else []) + ["withdrawn", "held"]
    if verdict == "驳" and not decree.data.get("endorsements"):
        dispositions.append("endorsed")
    return [DELIBERATION_OPTIONS[disposition] for disposition in dispositions]


def stood(decree: EntityView, history: History, date: dict[str, Any]) -> dict[str, Any]:
    """An open decree as that month left it: what the outer court said of it, and how the emperor disposed of one it had turned back.
    How a petition was answered is in the decree's own text."""
    issued, verdict, ruled = (history.latest(kind, date) for kind in ("decreed", "deliberation", "ruled"))
    found: dict[str, Any] = {"text": decree.data["text"]}
    if decree.data["deliberator"] and (issued or verdict):
        found["verdict"] = verdict["detail"]["verdict"] if verdict else ""
    if ruled and not issued:
        found["ruling"] = DELIBERATION_OPTIONS[ruled["detail"]["disposition"]].model_dump()
    return found


def disposition(matter: Matter, option: dict[str, Any]) -> str | None:
    if matter.source != "deliberation":
        return "returned" if option["title"] == RETURNED.title else None
    return next(key for key, fixed in DELIBERATION_OPTIONS.items() if fixed.title == option["title"])


def answer(court: Court, matter: Matter, petition: FactView, option: int) -> None:
    """Record one answer; the matter's last one also issues its decree, in the same commit."""
    date = petition.detail["date"]
    chosen = petition.detail["options"][option]
    decided = disposition(matter, chosen)
    choice = {
        "petition_id": petition.detail["id"], "matter_id": matter.id, "option": option, **chosen,
        "disposition": decided, "secret": matter.secret, "date": date,
    }
    related = [(FactView(entity_id=petition.entity_id, kind="choice", emperor_words="", detail=choice), None)]
    if [p.detail["id"] for p in matter.open] != [petition.detail["id"]] or matter.missing:
        court.record(petition.entity_id, [], related=related)
        return
    ruled = {"matter_id": matter.id, "title": matter.title, "disposition": decided, "secret": matter.secret, "date": date}
    if matter.decree_id is not None:
        changes = None
        events = [("ruled", ruled)]
        if decided == "endorsed":
            backing = {"endorser": "御笔", "form": "御笔手敕", "decision_key": {k: choice[k] for k in ("petition_id", "option")}}
            events.append(("endorsed", {**backing, "date": date}))
            changes = {"endorsements": [backing]}
        court.record(UUID(matter.decree_id), events, changes, related=related)
        return
    answers = {**matter.answers, choice["petition_id"]: choice}
    signers = list(dict.fromkeys(p.detail["signer"] for p in matter.petitions))
    data: dict[str, Any] = {
        "text": f"御批《{matter.title}》：" + "；".join(
            f"{p.detail['signer']}疏，{answers[p.detail['id']]['title']}" for p in matter.petitions),
        "origin": "emperor", "secret": False, "handler": None, "deliberator": None, "turn": None,
        "people": signers, "endorsements": [], "interim": False, "night_id": None,
    }
    decree = Entity("decree", "", "", data)
    for signatory in {p.entity_id: None for p in matter.petitions}:
        related.append((FactView(entity_id=signatory, kind="decreed", emperor_words="",
                                 detail={"decree_id": str(decree.id), "date": date}), None))
    court.record(decree, [("decreed", {**data, "date": date}), ("landed", {"date": date}), ("ruled", ruled)], related=related)
