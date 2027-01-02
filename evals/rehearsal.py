"""Both evals played through the real page with scripted models: a check on the evals themselves, free and offline.

The scripts answer with what a real run declared: the loan, the levy stopped, a decree sealed back by the outer court and
forced, the office granted. So this proves that the page scripts still find and press what a player would (audience,
petitions, 强颁, 过月), that the saves and rounds are kept, and that the graders read what such a game leaves in the ledger.
It shows nothing of the models: not whether they would do any of this, nor how long they take. Scripted models write no
calls file, so FiscalInputs, which judges what models are told, sits out.

Run it with evals/run.sh rehearsal (under a minute); like a run, it rebuilds the frontend and the opening template.
"""

import json
from typing import Any

from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_evals import Dataset

from evals import appointment, fiscal
from evals.trial import run
from tests.conftest import recorded_steps
from tests.desk_models import ToolScript, decree
from tests.recorded import RECORDED
from tests.test_court import replaying

MINISTER = "郭允厚"
APPOINTMENT = appointment.dataset.cases[0].inputs
LOAN = {"entity_type": "account", "entity": "内库", "create": False, "text": "借银交讫，太仓收足。", "changes": [
    {"field": "taels", "value": -1_000_000, "purpose": "借支", "counterpart": {"entity_type": "account", "entity": "国库"}}]}
EXEMPTION = {"entity_type": "region", "entity": fiscal.PROVINCE, "create": False, "text": "户部停计陕西辽饷。", "changes": [
    {"field": fiscal.LEVIES[fiscal.LEVY], "value": 0}]}
OFFICE = {"entity_type": "incumbency", "entity": APPOINTMENT.territory + APPOINTMENT.office, "create": False, "text": "任命已生效。",
          "changes": [{"field": "holders", "value": [APPOINTMENT.person]}]}
JOURNEY = {"entity_type": "person", "entity": APPOINTMENT.person, "create": False, "text": "奉旨启程赴任。", "changes": [
    {"field": "location", "value": APPOINTMENT.territory}, {"field": "departure_day", "value": 1}]}


# What each item's words ask for, once it is in force: a levy on the night it is decreed, the rest on the emperor's ruling.
ASKED = {("御批", fiscal.LOAN): [LOAN], ("夜旨", "停征"): [EXEMPTION], ("御批", APPOINTMENT.person): [OFFICE, JOURNEY]}


def work(given: dict[str, Any]) -> list[Any]:
    def facts(item: dict[str, Any]) -> list[Any]:
        words = json.dumps(item, ensure_ascii=False)
        return [fact for (kind, word), asked in ASKED.items() if kind == item["kind"] and word in words for fact in asked]
    return [[("declare", {"items": [{"id": item["id"], "declaration": {"facts": facts(item)}} for item in given["items"]]})]]


def scene(messages: list[ModelMessage]) -> str | ModelResponse:
    """Summon the minister when told to, and with him there look up the treasuries."""
    last = messages[-1].parts
    if any(part.part_kind == "user-prompt" and "宣户部尚书" in str(part.content) for part in last):
        return ModelResponse(parts=[ToolCallPart("set_hall", {"add": [MINISTER], "remove": []})])
    if any(part.part_kind == "tool-return" and part.tool_name == "set_hall" for part in last):
        return ModelResponse(parts=[ToolCallPart("read_records", {"kind": "account", "key": [*fiscal.BOOKS]})])
    return "【王承恩】奴婢遵旨。"


def declared(messages: list[ModelMessage]) -> str:
    night = str(messages[-1])
    decrees = [decree("陕西一省辽饷停征，别省照旧。", [MINISTER], turn=len(fiscal.LINES))] if "停征" in night else [
        decree(APPOINTMENT.words, [APPOINTMENT.person])] if APPOINTMENT.person in night else []
    return json.dumps({"decrees": decrees}, ensure_ascii=False)


def outer_court(messages: list[ModelMessage]) -> str:
    """Seals the appointment back, so that the player forces it, and passes the rest."""
    refusal = json.loads((RECORDED / "deliberation_rejected.txt").read_text())
    return json.dumps(refusal | {"verdict": "驳" if APPOINTMENT.person in str(messages) else "准"}, ensure_ascii=False)


if __name__ == "__main__":
    with recorded_steps() as steps:
        steps["scene"], steps["NightDeclaration"], steps["deliberation"] = map(replaying, (scene, declared, outer_court))
        steps["work"] = ToolScript(work).model()
        run(Dataset(name="fiscal", cases=fiscal.dataset.cases, evaluators=[
            e for e in fiscal.dataset.evaluators if not isinstance(e, fiscal.FiscalInputs)]), fiscal.play)
        run(appointment.dataset, appointment.play)
