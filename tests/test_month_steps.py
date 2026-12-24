"""Medium: month forks and durable recovery through HTTP actions and CLI reads."""

import json
from pathlib import Path
from shutil import copyfile
from uuid import UUID, uuid4

import pytest
from pydantic_ai.messages import ModelMessagesTypeAdapter, ModelResponse, ToolCallPart, ToolReturnPart
from pydantic_ai.models.test import TestModel
from starlette.testclient import TestClient

from ming.middle.fields import FIELDS_BY_KIND
from ming.middle.view import Officials
from ming.month_steps.petitions import DELIBERATION_OPTIONS
from ming.web import create_app
from tests.test_court import reopening, replaying, retried
from tests.test_month import GUOKU_ORDER
from tests.test_secrets import _declaration_prompt
from tests.recorded import RECORDED, RECORDED_REPLIES

FUNDED_AFFAIRS = (
    ("陕西专款", "国库", "funded_affair"), ("军饷", "国库", "funded_army"),
    ("官俸_base", "国库", "funded_salary"), ("官俸_base", "内库", "funded_private_salary"),
)


@pytest.mark.parametrize("valid_revision", [True, False])
def test_returned_urgent_waits_through_vacancy(
    game_db: Path, steps, monkeypatch, valid_revision: bool, audit
) -> None:
    revision = (RECORDED / "sources_revision.txt").read_text()
    other_save = game_db.with_name("other.sqlite")
    copyfile(game_db, other_save)
    received = []
    steps["month_final"] = replaying([RECORDED_REPLIES["month_final"]], received)
    steps["urgent"] = replaying([(RECORDED / "sources_urgent.txt").read_text()])
    drafting = []
    with reopening(game_db.parent) as reopen:
        client = reopen()
        client.post("/actions", json={"action": "load", "save": game_db.name})
        if valid_revision:
            # Fix only randomness; both recorded petitions use the real constructor.
            monkeypatch.setattr("ming.month_steps.sources.uuid4", iter([
                UUID(json.loads(revision)["petitions"][0]["revision_of"]), uuid4(),
            ]).__next__)
        client.post("/actions", json={"action": "month"})
        monkeypatch.undo()
        petitions = client.get("/state").json()["game"]["petitions"]
        original = petitions[0]
        revised = {"action": "choose", "petition": petitions[1]["id"], "option": len(petitions[1]["options"]) - 1}
        client.post("/actions", json=revised).raise_for_status()
        client.post("/actions", json={**revised, "option": 0}).raise_for_status()
        client = reopen()
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        assert not received and client.get("/state").json()["game"]["petitions"] == [original]
        client.post("/actions", json={
            "action": "choose", "petition": original["id"], "option": len(original["options"]) - 1,
        }).raise_for_status()
        client.portal.call(client.app.state.web.game.drain)
        assert [(row["petition"]["id"], row["awaiting_drafter"]) for row in
                client.get("/state").json()["game"]["returned_petitions"]] == [(original["id"], False)]
        choices = {f["detail"]["petition_id"]: f["detail"] for f in audit(game_db)["facts"] if f["kind"] == "choice"}
        assert {key: choice["disposition"] for key, choice in choices.items()} == {
            original["id"]: "returned", petitions[1]["id"]: None,
        }
        assert {c["petition_id"]: c["option"] for c in json.loads(received[0].parts[0].content)["context"]["choices"]} == {
            original["id"]: len(original["options"]) - 1, petitions[1]["id"]: 0,
        }
        # The signer reads in his own history the title the emperor chose, with its date only.
        signer = petitions[1]["signer"]
        own = client.portal.call(
            client.app.state.web.game.court.read.read_records, Officials(people=[signer]), "person", [signer],
        )
        assert [f["detail"] for f in own["facts"] if f["kind"] == "choice"] == [
            {"text": petitions[1]["options"][0]["title"], "date": choices[petitions[1]["id"]]["date"]}
        ]
        for phase, month in (("vacancy", 12), ("appointment", 12)):
            case = json.loads((RECORDED / f"sources_{phase}.json").read_text())
            steps["scene"] = replaying(ModelMessagesTypeAdapter.validate_python(case["scene_responses"]))
            steps["NightDeclaration"] = replaying([case["declaration"]])
            if phase == "appointment":
                # The accepted immediate appointment takes effect during the night.
                steps["urgent"] = replaying([revision] * 2, drafting)
            client.post("/actions", json={"action": "open"})
            for words in case["words"]:
                client.post("/actions", json={"action": "say", "words": words})
            client.post("/actions", json={"action": "dismiss"})
            client.post("/actions", json={"action": "month"})
            state = client.get("/state").json()["game"]
            if phase == "appointment" and not valid_revision:
                assert state["failure"] is not None
                assert state["failure"]["payload"]["type"] == "OutputRetriesExceeded"
                assert state["date"]["month"] == 12
                assert state["petitions"] == []
                assert [p["petition"]["id"] for p in state["returned_petitions"]] == [
                    original["id"]
                ]
                assert [
                    (content["field"], content["expected"])
                    for content in retried(drafting)
                ] == [("petitions[0].revision_of", [original["id"]])]
            else:
                assert state["failure"] is None
                assert state["date"]["month"] == month
                if phase == "vacancy":
                    assert state["petitions"] == []
                    assert [
                        (p["petition"]["id"], p["awaiting_drafter"])
                        for p in state["returned_petitions"]
                    ] == [(original["id"], True)]
                else:
                    assert [
                        (p["signer"], p["revision_of"])
                        for p in state["petitions"]
                        if p["revision_of"]
                    ] == [("曹化淳", original["id"])]
                    assert state["returned_petitions"] == []
            assert len(received) == 1
            client = reopen()
            client.post("/actions", json={"action": "load", "save": game_db.name})
            assert client.get("/state").json()["game"] == state
        material = json.loads(drafting[0].parts[0].content)
        assert [p["key"] for p in material["speakers"]] == ["曹化淳"]
        assert [p["id"] for p in material["context"]["returned"]] == [original["id"]]
        drafting.clear()
        steps["urgent"] = replaying([
            ModelResponse(parts=[ToolCallPart("read_records", {"kind": "office", "key": "司礼监掌印太监"})]),
            (RECORDED / "sources_urgent.txt").read_text(),
        ], drafting)
        with TestClient(create_app(game_db.parent)) as other:
            other.post("/actions", json={"action": "load", "save": other_save.name}).raise_for_status()
            other.post("/actions", json={"action": "month"}).raise_for_status()
            other_state = other.get("/state").json()["game"]
            assert (other_state["failure"], other_state["date"]["month"]) == (None, 10)
            assert {p["signer"] for p in other_state["petitions"]} == {"黄立极", "王体乾"}
            assert [p.model_response_object()["appointments"][0]["holders"]
                    for m in drafting for p in m.parts if isinstance(p, ToolReturnPart)] == [["王体乾"]]
            assert client.get("/state").json()["game"] == state


@pytest.mark.parametrize("steps", ["approved"], indirect=True)
@pytest.mark.parametrize("option,final_failure,game_db", [
    (0, False, "rejected_month"), (1, False, "rejected_month"),
    (2, False, "rejected_month"), (0, True, "rejected_night"),
], indirect=["game_db"])
def test_rejected_decree_is_forced_withdrawn_or_held(game_db, steps, audit, option, final_failure):
    if final_failure:
        received = []
        steps["month_final"] = replaying([RuntimeError("final unavailable"), RECORDED_REPLIES["month_final"]], received)
        steps["gazette"] = replaying([RuntimeError("gazette unavailable"), *[RECORDED_REPLIES["gazette"]] * 2])
    with reopening(game_db.parent) as reopen:
        client = reopen()
        client.post("/actions", json={"action": "load", "save": game_db.name})
        if final_failure:
            before = audit(game_db)
            assert client.get("/state").json()["game"]["petitions"] == []
            assert not [f for f in before["facts"] if f["kind"] in {"month_draft", "month_final", "simulation"}]
            client.post("/actions", json={"action": "month"}).raise_for_status()
            client.portal.call(client.app.state.web.game.drain)
            assert not received
        state = client.get("/state").json()["game"]
        assert state["failure"] is None
        assert state["date"]["month"] == 10
        assert len(state["petitions"]) == 1
        petition = state["petitions"][0]
        assert petition["options"] == [DELIBERATION_OPTIONS[key].model_dump() for key in ("forced", "withdrawn", "held", "endorsed")]
        ledger = audit(game_db)
        assert not [f for f in ledger["facts"] if f["kind"] in {"forecast", "endorsed", "month_final"}]
        client.post("/actions", json={"action": "choose", "petition": petition["id"], "option": option}).raise_for_status()
        client.portal.call(client.app.state.web.game.drain)
        if final_failure:
            assert client.get("/state").json()["game"]["failure"]["payload"]["type"] == "RuntimeError"
            for final_exists in (False, True):
                assert bool([f for f in audit(game_db)["facts"] if f["kind"] == "month_final"]) == final_exists
                client = reopen()
                client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
                client.post("/actions", json={"action": "retry"}).raise_for_status()
                client.portal.call(client.app.state.web.game.drain)
                assert len(received) == 2
            selected = petition["options"][option]
            choices = [[(c["option"], c["title"], c["note"]) for c in json.loads(m.parts[0].content)["context"]["choices"]]
                       for m in received]
            assert choices == [[(option, selected["title"], selected["note"])]] * 2
        state = client.get("/state").json()["game"]
        assert (state["date"]["month"], state["failure"], state["petitions"]) == (11, None, [])
        assert client.post("/actions", json={"action": "choose", "petition": petition["id"], "option": option}).status_code == 400
        ledger = audit(game_db)
        decree = next(e for e in ledger["entities"] if e["kind"] == "decree")
        assert [(f["detail"]["disposition"], {key: f["detail"][key] for key in ("title", "note")})
                for f in ledger["facts"] if f["kind"] == "choice"] == [
            (("forced", "withdrawn", "held")[option], petition["options"][option])
        ]
        assert len([f for f in ledger["facts"] if f["kind"] == "declaration"]) == 1
        assert len([f for f in ledger["facts"] if f["kind"] == "landed" and f["entity_id"] == decree["id"]]) == int(option == 0)
        assert len([f for f in ledger["facts"] if f["kind"] == "interim"]) == int(option == 0)
        client.post("/actions", json={"action": "month"}).raise_for_status()
        assert client.get("/state").json()["game"]["date"]["month"] == 12
        assert len([f for f in audit(game_db)["facts"] if f["kind"] == "deliberation"]) == 1


@pytest.mark.parametrize("steps", ["approved"], indirect=True)
@pytest.mark.parametrize("game_db", ["endorsed_month"], indirect=True)
@pytest.mark.parametrize("case", ["approved", "rejected", "retry", "reopen"])
def test_imperial_backing_reconsiders_the_original_decree(game_db, steps, audit, clock, case):
    received = []
    steps["deliberation"] = replaying(
        ([TimeoutError()] if case in {"retry", "reopen"} else [])
        + [(RECORDED / "deliberation_rejected.txt").read_text() if case == "rejected" else RECORDED_REPLIES["deliberation"]], received,
    )
    with reopening(game_db.parent) as reopen:
        client = reopen()
        client.post("/actions", json={"action": "load", "save": game_db.name})
        ledger = audit(game_db)
        petition = {"id": next(f["detail"]["decision_key"]["petition_id"] for f in ledger["facts"] if f["kind"] == "endorsed")}
        decree = next(e for e in ledger["entities"] if e["kind"] == "decree")
        assert len([f for f in ledger["facts"] if f["kind"] == "deliberation"]) == 1
        assert len([f for f in ledger["facts"] if f["kind"] == "endorsed"]) == 1
        assert [f["detail"]["disposition"] for f in ledger["facts"] if f["kind"] == "choice"] == ["endorsed"]
        assert decree["data"]["endorsements"] == [{
            "endorser": "御笔", "form": "御笔手敕",
            "decision_key": {"petition_id": petition["id"], "option": 3},
        }]
        assert not [f for f in ledger["facts"] if f["kind"] == "landed" and f["entity_id"] == decree["id"]]
        assert (client.get("/state").json()["game"]["date"]["month"], received) == (11, [])
        client = reopen()
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        client.post("/actions", json={"action": "month"}).raise_for_status()
        if case in {"retry", "reopen"}:
            stopped = client.get("/state").json()["game"]
            assert stopped["date"]["month"] == 11
            assert stopped["failure"]["payload"]["type"] == "TimeoutError"
            assert len([f for f in audit(game_db)["facts"] if f["kind"] == "month_draft"]) == 1
            if case == "reopen":
                client = reopen()
                client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
            client.post("/actions", json={"action": "retry"}).raise_for_status()
        client.portal.call(client.app.state.web.game.drain)
        state = client.get("/state").json()["game"]
        assert (state["date"]["month"], state["failure"], state["petitions"]) == (12, None, [])
        ledger = audit(game_db)
        verdicts = [f["detail"] for f in ledger["facts"] if f["kind"] == "deliberation"]
        reconsideration = json.loads(received[-1].parts[0].content)
        assert [p["key"] for p in reconsideration["speakers"]] == ["黄立极"]
        assert {v["signer"] for v in verdicts} == {decree["data"]["deliberator"]} == {"黄立极"}
        assert [(v["date"]["month"], v["decision_key"]) for v in verdicts] == [
            (10, None), (11, {"petition_id": petition["id"], "option": 3}),
        ]
        assert len([f for f in ledger["facts"] if f["kind"] == "petition"]) == 1
        assert len([f for f in ledger["facts"] if f["kind"] == "landed" and f["entity_id"] == decree["id"]]) == int(case != "rejected")
        assert len([f for f in ledger["facts"] if f["kind"] == "endorsed"]) == 1
        assert reconsideration["context"]["decree"]["data"]["endorsements"] == decree["data"]["endorsements"]
        client = reopen()
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        client.post("/actions", json={"action": "month"}).raise_for_status()
        assert len([f for f in audit(game_db)["facts"] if f["kind"] == "deliberation"]) == 2


@pytest.mark.parametrize("game_db", ["interim_backed_night"], indirect=True)
# A world fork may share the month with a rejected decree. Only the fork still declares its own signer.
@pytest.mark.parametrize("case", ["approved", "withdrawn", "held", "vital", "unknown"])
def test_interim_costs_follow_promulgation_not_backing(game_db, steps, audit, case):
    rejected = case != "approved"
    steps["NightDeclaration"] = replaying(json.loads((RECORDED / "night_interim.json").read_text())["replies"])
    text = (RECORDED / "deliberation_vital.txt").read_text() if case == "vital" else (
        (RECORDED / "deliberation_rejected.txt").read_text() if rejected else RECORDED_REPLIES["deliberation"])
    received = []
    steps["deliberation"] = replaying([text], received)
    draft = (RECORDED / "month_petition.txt").read_text() if case in {"held", "unknown"} else RECORDED_REPLIES["simulation"]
    if case == "unknown":
        fork = json.loads(draft)
        draft = json.dumps({**fork, "petitions": [{**p, "signer": "查无此人"} for p in fork["petitions"]]}, ensure_ascii=False)
    steps["simulation"] = replaying([draft] * (2 if case == "unknown" else 1), received)
    steps["Declaration"] = replaying(json.loads((RECORDED / f"month_interim_{'rejected' if rejected else 'approved'}.json").read_text())["replies"])
    with TestClient(create_app(game_db.parent)) as client:
        client.post("/actions", json={"action": "load", "save": game_db.name})
        client.post("/actions", json={"action": "dismiss"}).raise_for_status()
        client.portal.call(client.app.state.web.game.drain)
        assert client.get("/state").json()["game"]["petitions"] == []
        client.post("/actions", json={"action": "month"}).raise_for_status()
        feedback = [(content["field"], content["current"], content["expected"]) for content in retried(received)]
        if case == "unknown":
            state = client.get("/state").json()["game"]
            assert (state["failure"]["payload"]["type"], state["date"]["month"], state["petitions"]) == (
                "OutputRetriesExceeded", 10, [])
            assert feedback == [("petitions[0].signer", "查无此人", {"catalogue": "person"})]
            return
        assert feedback == []
        petitions = client.get("/state").json()["game"]["petitions"]
        assert sorted((p["source"], p["signer"]) for p in petitions) == sorted(
            [("deliberation", "黄立极")] * rejected + [("simulation", "黄立极")] * (case == "held"))
        for petition in petitions:
            if petition["source"] == "simulation":
                client.post("/actions", json={"action": "choose", "petition": petition["id"], "option": 0}).raise_for_status()
                continue
            assert len(petition["options"]) == (2 if case == "vital" else 3)
            client.post("/actions", json={"action": "choose", "petition": petition["id"], "option": 0 if case == "vital" else 2 if case == "held" else 1}).raise_for_status()
        client.portal.call(client.app.state.web.game.drain)
        state = client.get("/state").json()["game"]
        assert (state["date"]["month"], state["failure"], state["petitions"]) == (11, None, [])
        ledger = audit(game_db)
        decree = next(e for e in ledger["entities"] if e["kind"] == "decree")
        assert len([f for f in ledger["facts"] if f["kind"] == "interim" and f["entity_id"] == decree["id"]]) == 1
        assert len([f for f in ledger["facts"] if f["kind"] == "landed" and f["entity_id"] == decree["id"]]) == int(not rejected)
        assert len([f for f in ledger["facts"] if f["kind"] == "attempted" and f["entity_id"] == decree["id"]]) == int(rejected)
        assert {p["signer"] for p in petitions} <= {e["key"] for e in ledger["entities"] if e["kind"] == "person"}
        assert sorted((f["detail"]["petition_id"], f["detail"]["disposition"]) for f in ledger["facts"] if f["kind"] == "choice") == sorted(
            (p["id"], None if p["source"] == "simulation" else "held" if case == "held" else "withdrawn") for p in petitions
        )
        effects = [f for f in ledger["facts"] if f["kind"] == "changed" and f["detail"].get("origin_ref") == decree["id"]]
        assert len([f for f in effects if "imperial_prestige" in f["detail"]["actual"]]) == int(not rejected)
        assert any("satisfaction" in f["detail"]["actual"] for f in effects)
        assert len({f["entity_id"] for f in effects if "satisfaction" in f["detail"]["actual"]}) == len([f for f in effects if "satisfaction" in f["detail"]["actual"]])
        if rejected:
            assert not [f for f in effects if "taels" in f["detail"]["actual"]]
        steps["Declaration"] = replaying([RECORDED_REPLIES["Declaration"]])
        client.post("/actions", json={"action": "month"}).raise_for_status()
        assert len([f for f in audit(game_db)["facts"] if f["kind"] == "interim"]) == 1


@pytest.mark.usefixtures("clock")
@pytest.mark.parametrize("game_db", ["two_nights"], indirect=True)
@pytest.mark.parametrize("interrupt", [False, True])
def test_two_nights_feed_world_and_arrivals_wait_for_audience(tmp_path, game_db, steps, audit, interrupt):
    received = []
    steps["simulation"] = replaying([RECORDED_REPLIES["simulation"]] * 2, received)
    declarations = []
    steps["Declaration"] = replaying([(RECORDED / "month_journey_dates.json").read_text(), (RECORDED / "month_decree_money.txt").read_text()], declarations)
    with reopening(tmp_path) as reopen:
        client = reopen()
        save = client.post("/actions", json={"action": "load", "save": game_db.name}).json()["save"]
        ledger = audit(tmp_path / save)
        assert not [f for f in ledger["facts"] if f["kind"] in {"simulation", "month_draft", "month_final"}]
        assert len({e["id"] for e in ledger["entities"] if e["kind"] == "night"}) == 2
        observed = []
        steps["gazette"] = replaying(lambda _: observed.append(audit(tmp_path / save)) or (TimeoutError() if interrupt and len(observed) == 1 else RECORDED_REPLIES["gazette"]))
        for month in (11, 12):
            client.post("/actions", json={"action": "month"})
            if interrupt and month == 11:
                stopped = client.get("/state").json()["game"]
                assert stopped["failure"] is not None and stopped["date"]["month"] == 10
                client = reopen()
                client.post("/actions", json={"action": "load", "save": save})
                client.post("/actions", json={"action": "retry"})
            state = client.get("/state").json()["game"]
            assert (state["date"]["month"], state["failure"]) == (month, None)
            assert json.loads(received[-1].parts[0].content)["context"]["arrivals"] == (
                [] if month == 11 else [{"person": "徐光启", "destination": "京师",
                                         "date": {"year": 1627, "month": 11, "day": 16}}]
            )
            ledger = audit(tmp_path / save)
            decrees = {e["id"] for e in ledger["entities"] if e["kind"] == "decree"}
            assert {d["decree"]["id"] for d in json.loads(received[-1].parts[0].content)["context"]["decrees"]} == (decrees if month == 11 else set())
            assert {d["decree"]["id"] for d in _declaration_prompt(declarations[-1:])["decrees"]} == decrees
            assert len([f for f in ledger["facts"] if f["kind"] == "landed" and f["entity_id"] in decrees]) == len(decrees)
            if month == 12:
                sources = _declaration_prompt(declarations[-1:])["decrees"]
                assert all(set(d["decree"]) == {"id", "kind", "key", "data"} and d["decree"]["data"] == {"secret": False} and d["mode"] is None for d in sources)
                assert not [f for f in ledger["facts"] if f["kind"] == "unhandled"]
                movement = [f for f in ledger["facts"] if f["kind"] == "received" or (f["kind"] == "changed" and "taels" in f["detail"]["actual"])]
                assert [(f["kind"], f["detail"]["actual"]) for f in movement] == [("changed", {"taels": -300000}), ("received", 300000)]
                assert {f["detail"]["origin_ref"] for f in movement} == {sources[0]["decree"]["id"]}
                assert len([f for f in ledger["facts"] if f["kind"] == "deliberation"]) == len(decrees)
            movement = [f for f in ledger["facts"] if f["kind"] == "arrived"]
            assert movement and all(f in observed[-1]["facts"] for f in movement)
            assert len(movement) == (2 if month == 12 else 1)
            if interrupt:
                assert all(f in observed[0]["facts"] for f in movement if f["detail"]["date"]["month"] == 10)
            for person in [
                e
                for e in ledger["entities"]
                if e["kind"] == "person" and e["key"] in {"毕自严", "徐光启"}
            ]:
                assert person["data"]["arrival_date"] == (
                    {"year": 1627, "month": 11, "day": 16} if person["key"] == "徐光启" and month == 11
                    else None
                )
                if person["data"]["arrival_date"] is None:
                    assert person["data"]["departure_date"] is None
                    assert person["data"]["travel_speed"] is None
                assert person["data"]["location"] == (
                    "松江府上海县" if person["key"] == "徐光启" and month == 11 else "京师"
                )
                assert person["data"]["waiting_audience"] == (person["key"] == "毕自严" or month == 12)
                assert person["key"] not in state["night"]["hall"]
            client = reopen()
            client.post("/actions", json={"action": "load", "save": save})
            assert audit(tmp_path / save) == ledger
        prior = [e for e in ledger["entities"] if e["kind"] == "night"]
        received = []
        continuations = {}
        steps["scene"] = replaying(
            [ModelResponse(parts=[ToolCallPart("read_records", {"kind": "night", "key": e["key"]}, tool_call_id=e["id"]) for e in prior]),
             *ModelMessagesTypeAdapter.validate_json((RECORDED / "travel_admission.json").read_bytes())], received, continuations=continuations,
        )
        client.post("/actions", json={"action": "open"})
        client.post("/actions", json={"action": "say", "words": "宣毕自严、徐光启入殿。"})
        assert json.loads(received[0].parts[1].content)["gazette"] == [f for f in ledger["facts"] if f["kind"] == "gazette"][-1]["detail"]["text"]
        results = {p.tool_call_id: p.model_response_object() for m in received for p in m.parts if isinstance(p, ToolReturnPart) and p.tool_name == "read_records"}
        for night in prior:
            turns = [turn for call_id, result in results.items() if continuations.get(call_id, call_id) == night["id"]
                     for turn in result.get("turns", [])]
            assert results[night["id"]]["entities"][0]["data"]["date"] == {"year": 1627, "month": 10}
            assert {t["id"] for t in turns} == {f["detail"]["id"] for f in ledger["facts"] if f["entity_id"] == night["id"] and f["kind"] == "turn"}
            assert all("hall" in t for t in turns)
        assert {"毕自严", "徐光启"} <= set(client.get("/state").json()["game"]["night"]["hall"])
        assert not any(e["data"]["waiting_audience"] for e in audit(tmp_path / save)["entities"] if e["kind"] == "person" and e["key"] in {"毕自严", "徐光启"})


@pytest.mark.parametrize("game_db", ["funded_affair"], indirect=True)
def test_affair_status_decides_what_the_emperor_reads(game_db, steps, audit):
    """ADR 0154, 0159 2026-12-09: the model records 往事; the emperor reads the other affairs by name and status, in birth order."""
    def affair(name, create=False, status=None):
        changes = [] if status is None else [{"field": "status", "value": status}]
        return {"entity_type": "affair", "entity": name, "create": create, "changes": changes, "text": name}

    def shown(client):
        return [(e["key"], e["data"]) for e in client.get("/records").json()["entities"] if e["kind"] == "affair"]

    months = [[affair("辽东募兵", create=True), affair("陕西专款", status="往事")], [affair("陕西专款", status="在办")]]
    views = []
    with TestClient(create_app(game_db.parent)) as client:
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        views.append(shown(client))
        for facts in months:
            steps["Declaration"] = replaying([json.dumps({"facts": facts}, ensure_ascii=False)])
            client.post("/actions", json={"action": "month"}).raise_for_status()
            client.portal.call(client.app.state.web.game.drain)
            assert client.get("/state").json()["game"]["failure"] is None
            views.append(shown(client))
    assert views == [
        [("陕西专款", {})],
        [("辽东募兵", {})],
        [("陕西专款", {"status": "在办"}), ("辽东募兵", {})],
    ]
    # The month face reads the opening snapshot: the same affairs the desk showed before the month.
    assert [[(e["key"], e["data"]) for e in f["detail"]["entities"] if e["kind"] == "affair"]
            for f in audit(game_db)["facts"] if f["kind"] == "month_open"][-2:] == views[:2]


@pytest.mark.parametrize("game_db", ["payment_night"], indirect=True)
def test_remitted_pay_reduces_army_arrears_only_as_distributed(game_db, steps):
    army = "关宁军 / 宁锦防线"
    first = {"entity_type": "affair", "entity": "关宁五十万两补饷解运"}
    treasury = {"entity_type": "account", "entity": "国库", "create": False, "text": "起解"}
    shipment = [
        {**first, "create": True, "changes": [], "text": "起解在途"},
        {**treasury, "changes": [{"field": "taels", "value": -500000, "counterpart": first, "purpose": "专项"}]},
    ]
    payment = {"field": "taels", "value": -200000, "purpose": "补欠",
               "counterpart": {"entity_type": "army", "entity": army}}
    distribution = {**first, "create": False, "text": "实散", "changes": [payment]}
    second = {"entity_type": "affair", "entity": "续解关宁三十万两"}
    follow_up = [
        {**second, "create": True, "changes": [], "text": "另案起解"},
        {**treasury, "changes": [{"field": "taels", "value": -300000, "counterpart": second, "purpose": "专项"}]},
        {**distribution, "changes": [{**payment, "value": -400000}]},
        {**distribution, **second, "affair": first["entity"], "changes": [{**payment, "value": -300000}]},
    ]
    with reopening(game_db.parent) as reopen:
        client = reopen()
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        for facts, debt in [(shipment, 60), ([distribution], 40), (follow_up, 0)]:
            steps["Declaration"] = replaying([json.dumps({"facts": facts})])
            client.post("/actions", json={"action": "month"}).raise_for_status()
            assert client.get("/state").json()["game"]["failure"] is None
            client = reopen()
            client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
            read = client.app.state.web.game.court.read
            assert read.entities("audit", kind="army", key=army)[0].data["arrears"] == debt
        ledger = read.read_records("audit", key=["国库", first["entity"], second["entity"], army])
        entities = {e["id"]: e["key"] for e in ledger["entities"]}
        assert sorted((entities[f["entity_id"]], f["detail"]["actual"]["taels"]) for f in ledger["facts"]
                      if f["kind"] == "changed" and "taels" in f["detail"]["actual"]) == sorted([
            ("国库", -500000), (first["entity"], -200000), ("国库", -300000),
            (first["entity"], -300000), (second["entity"], -100000),
        ])
        receipts = [f["detail"] for f in ledger["facts"] if f["kind"] == "received" and entities[f["entity_id"]] == army]
        assert all(entities[d["affair_id"]] == d["source"] for d in receipts)
        assert [(d["source"], d["nominal"], d["actual"], d["limit_reason"]) for d in receipts] == [
            (first["entity"], 200000, 200000, None), (first["entity"], 400000, 300000, "balance"),
            (second["entity"], 300000, 100000, "obligation"),
        ]


def assert_commissioner(ledgers):
    """Only the commissioner's seat ever changes hands: neighbours and each commissioner's own post stay."""
    posts = [("督师", "蓟辽"), ("兵部尚书", ""), ("南京兵部尚书", ""), ("经略", "蓟辽"), ("总督", "蓟辽")]
    seats = [{(e["data"]["office"], e["data"]["territory"]): e["data"]["holders"]
              for e in ledger["entities"] if e["kind"] == "incumbency"} for ledger in ledgers]
    assert [[month.get(post) for post in posts] for month in seats] == [
        [commissioner, ["孙承宗"], ["王在晋"], ["王之臣"], ["阎鸣泰"]] for commissioner in (None, ["孙承宗"], ["王在晋"], [])
    ]


def assert_relief(ledgers):
    """An affair pays people and places in full up to its own balance; armies and fiscal items keep the purpose caps."""
    ledger = ledgers[-1]
    names = {e["id"]: e["key"] for e in ledger["entities"]}
    relief, supply, garrison = "陕西赈务", "关宁补饷", "关宁军 / 宁锦防线"
    receipts = [(names[f["entity_id"]], f["detail"]) for f in ledger["facts"] if f["kind"] == "received"]
    assert sorted((d["source"], name, d["purpose"] or "", d["nominal"], d["actual"], d["limit_reason"] or "") for name, d in receipts) == sorted([
        ("内库", relief, "专项", 300000, 300000, ""),
        (relief, "陕西延安府", "", 90000, 90000, ""), (relief, "陕西", "", 60000, 60000, ""),
        (relief, "陕西·流民", "", 50000, 50000, ""), (relief, "陕西庆阳府", "", 150000, 100000, "balance"),
        ("国库", supply, "", 800000, 800000, ""), ("国库", supply, "", 2000000, 2000000, ""),
        (supply, "蓟镇兵", "犒赏", 20000, 20000, ""), (supply, "工程_base", "专项", 30000, 30000, ""),
        (supply, garrison, "补欠", 700000, 600000, "obligation"), (supply, garrison, "补欠", 1000, 0, "obligation"),
        (supply, "工程_base", "补欠", 1000, 0, "obligation"),
        (supply, garrison, "当月饷", 900000, 144000, "obligation"), (supply, "工程_base", "当月饷", 900000, 50000, "obligation"),
    ])
    assert all(names[d["affair_id"]] == d["source"] for _, d in receipts if d["source"] in {relief, supply})
    assert sorted((names[f["entity_id"]], f["detail"]["actual"]["taels"]) for f in ledger["facts"]
                  if f["kind"] == "changed" and "taels" in f["detail"]["actual"] and names[f["entity_id"]] in {"国库", "内库"}) == [
        ("内库", -300000), ("国库", -2000000), ("国库", -800000)]


def assert_whereabouts(ledgers):
    """A person may be in a prefecture or county; mileage stays between great regions and only 京师 awaits audience."""
    people = [{e["key"]: e["data"] for e in ledger["entities"] if e["kind"] == "person"} for ledger in ledgers]
    assert [(month["杨嗣昌"]["location"], month["杨嗣昌"]["waiting_audience"]) for month in people] == [
        ("蓟州遵化县", False), ("京师", True), ("京师", False)]
    names = {e["id"]: e["key"] for e in ledgers[-1]["entities"]}
    assert sorted((names[f["entity_id"]], f["detail"]["destination"], f["detail"]["distance"], tuple(f["detail"]["arrival_date"].values()))
                  for f in ledgers[-1]["facts"] if f["kind"] == "departed") == sorted([
        ("袁崇焕", "辽东宁远", 7435, (1627, 12, 29)), ("杨嗣昌", "蓟州遵化县", 0, (1627, 10, 20)),
        ("来宗道", "蓟州遵化县", 0, (1627, 10, 20)), ("张瑞图", "朝鲜", 3500, (1627, 12, 19)),
        ("王之臣", "京师", 930, (1627, 12, 5)), ("杨嗣昌", "京师", 0, (1627, 11, 3)), ("王绍徽", "北直隶", 0, (1627, 11, 3)),
        ("来宗道", "陕西西安府", 2650, (1628, 2, 4)), ("施凤来", "陕西西安府", 2650, (1628, 2, 4)),
    ])
    assert [e["data"]["territory"] for e in ledgers[0]["entities"]
            if e["kind"] == "incumbency" and e["data"]["holders"] == ["郭允厚"] and e["data"]["office"] == "巡抚"] == ["北直隶"]


def summon(client, steps, people):
    """Call everyone to the hall, each with the whereabouts that keep them out, or None when in the capital."""
    admitted = [name for name, away in people.items() if away is None]
    received = []
    steps["scene"] = replaying([
        ModelResponse(parts=[ToolCallPart("set_hall", {"add": names, "remove": []}, tool_call_id=call)])
        for call, names in (("all", list(people)), ("present", admitted))
    ] + ["done"], received)
    for action in ({"action": "open"}, {"action": "say", "words": "宣诸臣入殿。"}):
        client.post("/actions", json=action).raise_for_status()
    results = {p.tool_call_id: p.model_response_object() for m in received for p in m.parts if isinstance(p, ToolReturnPart)}
    assert {f["name"]: f["location"] for f in results["all"]["failures"]} == {name: away for name, away in people.items() if away}
    assert results["present"]["ok"] is True
    assert set(admitted) <= set(client.get("/state").json()["game"]["night"]["hall"])
    steps["NightDeclaration"] = replaying([(RECORDED / "night_empty.txt").read_text()])
    client.post("/actions", json={"action": "dismiss"}).raise_for_status()
    client.portal.call(client.app.state.web.game.drain)


MONTH_LANDINGS = {
    "whereabouts": (assert_whereabouts, [
        ("facts[0].changes[0].value", {"territory": {"临安府宁远州": ["宁远州", "宁远", "云南临安府宁远州"], "辽东宁远": ["宁远"]}}),
        ("facts[0].changes[0].value", {"territory": ["京师", "北直隶"]}),
        ("facts[0].changes[0].value", {"status": "not_found", "tool": "read_records"}),
    ]),
    "relief": (assert_relief, [
        ("facts[2].changes[0].counterpart.entity", {"status": "not_found", "tool": "read_records"}),
        ("facts[1].changes[0].counterpart", {"entity_type": [kind for kind in FIELDS_BY_KIND if kind != "affair"], "entity": "收方正名"}),
        ("facts[0].changes[0].purpose", ["补欠", "当月饷", "犒赏", "专项"]),
        ("facts[0].changes[0].purpose", ["补欠", "当月饷", "犒赏", "专项"]),
    ]),
    "commissioner": (assert_commissioner, [
        ("facts[0].entity", {"status": "office_not_found", "territories": [], "pairs": []}),
        ("facts[0].entity", {"status": "territory_required", "territories": [], "pairs": []}),
    ]),
}


@pytest.mark.parametrize("game_db", ["opening_db"], indirect=True)
@pytest.mark.parametrize("case", MONTH_LANDINGS)
def test_corrected_month_declarations_land(game_db, steps, audit, case):
    """#2102: each month hands in one refused declaration, reads why, and lands the corrected one."""
    check, refusals = MONTH_LANDINGS[case]
    feedback, ledgers = [], []
    with TestClient(create_app(game_db.parent)) as client:
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        for month in json.loads((RECORDED / "month_landings.json").read_text())[case]:
            received = []
            steps["Declaration"] = replaying([json.dumps({"facts": month[key]}) for key in ("refused", "landed") if key in month], received)
            client.post("/actions", json={"action": "month"}).raise_for_status()
            assert client.get("/state").json()["game"]["failure"] is None
            feedback.extend(retried(received))
            ledgers.append(audit(game_db))
            if "summon" in month:
                summon(client, steps, month["summon"])
    assert [(f["field"], f["expected"]) for f in feedback] == refusals
    assert all("current" in f and f["action"] for f in feedback)
    assert not [f for f in ledgers[-1]["facts"] if f["kind"] == "unhandled"]
    check(ledgers)


@pytest.mark.parametrize("case,game_db", [
    pytest.param((case, *FUNDED_AFFAIRS[0][:2]), FUNDED_AFFAIRS[0][2] if case in {"regular", "reduce", "stop", "reorder"} else "opening_db", id=case)
    for case in ("regular", "until", "factor", "defer", "reduce", "stop", "reorder", "shortage", "resume", "invalid_account")
] + [pytest.param(("reorder", *source[:2]), source[2], id=f"reorder-{source[0]}-{source[1]}") for source in FUNDED_AFFAIRS[1:]]
  + [pytest.param(("switch", *FUNDED_AFFAIRS[2][:2]), FUNDED_AFFAIRS[2][2], id="switch-官俸_base")], indirect=["game_db"])
def test_month_pays_affair_from_declaration_month(game_db, steps, audit, clock, case):
    case, name, account = case
    # The until case names the treasury by its opening alias; it lands on the ledger key.
    funding = {"amount": 500000, "account": "太仓" if case == "until" else account, **({"until": {"year": 1627, "month": 11}} if case == "until" else {})}
    shared = case in {"regular", "reduce", "stop", "reorder", "switch"}
    declaration = {"facts": [] if shared else [{"entity_type": "affair", "entity": name, "create": True, "changes": [{"field": "monthly_funding", "value": funding}], "text": "每月拨五十万两"}]}
    if case in {"factor", "defer"}:
        declaration["facts"][0]["changes"].append({"field": "payment_policy", "value": {case: 0.5, "until": {"year": 1627, "month": 11}}})
    if case == "shortage":
        declaration["facts"].append({"entity_type": "account", "entity": "国库", "create": False, "changes": [{"field": "taels", "value": -3100000, "counterpart": {"entity_type": "account", "entity": "内库"}}], "text": "移库"})
        funding["amount"] = 100000000
        declaration["facts"].append({"entity_type": "account", "entity": "国库", "create": False,
            "changes": [{"field": "payment_order", "value": [*reversed(GUOKU_ORDER), {"entity_type": "affair", "entity": name}]}], "text": "改序"})
    received = []
    steps["Declaration"] = replaying(
        [json.dumps({"facts": [{"entity_type": "affair", "entity": "陕西专款", "create": True, "changes": [{"field": "monthly_funding", "value": {**funding, "account": "太仓假名"}}], "text": "专款"}]}, ensure_ascii=False), json.dumps(declaration, ensure_ascii=False)]
        if case == "invalid_account" else lambda _: json.dumps(declaration, ensure_ascii=False), received,
    )
    if case == "resume":
        steps["gazette"] = replaying([TimeoutError(), RECORDED_REPLIES["gazette"]])
    with reopening(game_db.parent) as reopen:
        client = reopen()
        client.post("/actions", json={"action": "load", "save": game_db.name})
        for index in range(1 if case == "invalid_account" else 2 if name != "陕西专款" else 3):
            # Session nodes run the first month from the opening through HTTP;
            # every branch asserts that same immutable result.
            if index != 0 or not shared:
                client.post("/actions", json={"action": "month"})
                client.portal.call(client.app.state.web.game.drain)
            if case == "resume" and index == 0:
                state = client.get("/state").json()["game"]
                assert state["failure"] is not None and state["date"]["month"] == 10
                client = reopen()
                client.post("/actions", json={"action": "load", "save": game_db.name})
                client.post("/actions", json={"action": "retry"})
                steps["gazette"] = TestModel(call_tools=[], custom_output_text=RECORDED_REPLIES["gazette"])
            assert client.get("/state").json()["game"]["failure"] is None
            ledger = audit(game_db)
            rows = {(e["kind"], e["key"]): e["data"] for e in ledger["entities"]}
            assert {f["entity_id"] for f in ledger["facts"] if f["kind"] == "monthly_payment"} >= {
                e["id"] for e in ledger["entities"] if e["kind"] == "fiscal" and e["data"].get("direction") == "expense"
            }
            payments = [f["detail"] for f in ledger["facts"] if f["kind"] == "monthly_payment" and f["detail"]["recipient"] == name and f["entity_id"] == next(e["id"] for e in ledger["entities"] if e["kind"] == "affair")]
            expected = {"factor": [25, 25, 50], "defer": [25, 25, 50], "until": [50, 50, 0], "stop": [50, 0, 0], "reduce": [50, 20, 20]}.get(case, [50, 50, 50])
            assert len(payments) == index + 1
            if case == "shortage":
                assert payments[-1]["paid"] < payments[-1]["due"]
                assert rows[("account", "国库")]["taels"] == 0
                assert all(f["detail"]["unpaid"] == 0 for f in ledger["facts"] if f["kind"] == "monthly_payment" and f["detail"]["account"] == "国库" and f["detail"]["recipient"] != name)
            else:
                assert [p["paid"] for p in payments] == expected[:index + 1]
                assert rows[("affair", name)]["arrears"] == (25 * min(index + 1, 2) if case == "defer" else 0)
                # Only the two prior 25万 payments are available, not arrears or this month's settlement.
                assert [(f["detail"]["actual"], rows["army", "关宁军 / 宁锦防线"]["arrears"])
                        for f in ledger["facts"] if f["kind"] == "received"] == ([(500000, 10)] if case == "defer" and index == 2 else [])
                if index == 0 and account == "国库":
                    assert rows[("account", "国库")]["taels"] == pytest.approx(11690269.2869425 if case in {"factor", "defer"} else 11440269.2869425)
            assert rows[("affair", name)]["month_paid"]["amount"] == payments[-1]["paid"]
            assert rows[("affair", name)]["arrears"] == pytest.approx(sum(p["unpaid"] for p in payments))
            if case == "invalid_account" and index == 0:
                assert [content["field"] for content in retried(received)] == ["facts[0].changes[0].value.account"]
            recipient = {"entity_type": "affair", "entity": name}
            original = list(reversed(GUOKU_ORDER)) if case == "shortage" else GUOKU_ORDER if account == "国库" else ["内廷俸_base", "妃嫔_base", "宫廷_base"]
            assert rows[("account", account)]["payment_order"] == ([recipient, *original] if case == "reorder" and index else [*original, recipient])
            assert account != "内库" or rows[("account", "国库")]["payment_order"] == GUOKU_ORDER
            declaration = {"facts": [{
                **recipient, "create": False, "text": "专款给散", "changes": [{
                    "field": "taels", "value": -600000, "purpose": "补欠",
                    "counterpart": {"entity_type": "army", "entity": "关宁军 / 宁锦防线"},
                }],
            }] if index == 1 and case == "defer" else []}
            if index == 0 and case in {"stop", "reduce", "switch"}:
                account = "内库" if case == "switch" else account
                declaration["facts"].append({
                    "entity_type": "affair", "entity": name, "create": False,
                    "changes": [{"field": "monthly_funding", "value": {**funding, "account": account, "amount": 0 if case == "stop" else 200000 if case == "reduce" else funding["amount"]}}],
                    "text": "改拨",
                })
            if index == 0 and case == "reorder":
                declaration["facts"].append({
                    "entity_type": "account", "entity": account, "create": False,
                    "changes": [{"field": "payment_order", "value": [recipient, *original]}],
                    "text": "改序",
                })
            steps["Declaration"] = replaying([json.dumps(declaration, ensure_ascii=False)])
