"""Fixed petition options and their recorded dispositions belong to Month."""

from typing import Any
from uuid import UUID

from ming.middle.court import Court
from ming.middle.view import EntityView
from ming.month_steps.materials import PetitionOption, pending_petitions


DELIBERATION_OPTIONS = {
    "forced": PetitionOption(title="强颁", note="不顾外廷封驳，以中旨强行颁出；颁出即付皇威，相关派系、阶级各有反应。"),
    "withdrawn": PetitionOption(title="收回", note="收回此道旨意，不颁不议；收回本身不另付代价。"),
    "held": PetitionOption(title="留中", note="压下不颁，也不发回；此事就此答过，不自动再议，大臣日后可自行再上疏。"),
    "endorsed": PetitionOption(title="御笔强推", note="皇帝亲署御笔手敕担名，本月不颁；下月外廷复议，准则下月办理，驳则抗旨不颁，不再呈请。"),
}
URGENT_OPTIONS = {"returned": PetitionOption(title="发回改票", note="发回原案，由在职者改票；改好的奏疏下月再呈。")}


def deliberation_options(decree: EntityView, verdict: dict[str, Any]) -> list[PetitionOption]:
    dispositions = (["forced"] if verdict["verdict"] == "驳" else []) + ["withdrawn", "held"]
    if verdict["verdict"] == "驳" and not decree.data.get("endorsements"):
        dispositions.append("endorsed")
    return [DELIBERATION_OPTIONS[disposition] for disposition in dispositions]


def urgent_options(proposed: list[PetitionOption]) -> list[PetitionOption]:
    return [*proposed, *URGENT_OPTIONS.values()]


class Inbox:
    def __init__(self, court: Court) -> None:
        self.court = court

    def choose(self, payload: dict[str, Any], *, accept: bool = False) -> None:
        petition_id, option, date = payload["petition"], payload["option"], payload["date"]
        petition = next(iter(pending_petitions(self.court, petition_id)), None)
        petition = petition.model_dump(mode="json") if petition else None
        if petition is None or not 0 <= option < len(petition["options"]):
            raise ValueError("not a petition option")
        if accept:
            return
        entity_id = UUID(petition["entity_id"])
        decision = {"petition_id": petition["id"], "option": option}
        chosen = petition["options"][option]
        disposition = None
        if petition["source"] == "urgent":
            offset: int = option - (len(petition["options"]) - len(URGENT_OPTIONS))
            if offset >= 0:
                disposition = list(URGENT_OPTIONS)[offset]
        elif petition["source"] == "deliberation":
            disposition = next((key for key, fixed in DELIBERATION_OPTIONS.items() if fixed.title == chosen["title"]), None)
        events = [("choice", {**decision, **chosen, "date": date, "disposition": disposition})]
        changes = None
        if disposition == "endorsed":
            endorsement = {"endorser": "御笔", "form": "御笔手敕", "decision_key": decision}
            events.append(("endorsed", {**endorsement, "date": date}))
            changes = {"endorsements": [*self.court.read.entities("audit", ids=[entity_id])[0].data.get("endorsements", []), endorsement]}
        self.court.record(entity_id, events, changes)
