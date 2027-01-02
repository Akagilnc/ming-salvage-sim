"""Medium: batched declared journeys through HTTP and read_records."""

import json

import pytest
from starlette.testclient import TestClient

from ming.web import create_app
from tests.desk_models import submit, worlds
from tests.recorded import RECORDED
from tests.test_court import fact
from tests.test_desk import player
from tests.test_political_events import court, press


@pytest.mark.parametrize("case", ["journeys", "restart", "retry", "missing_day", "invalid_speed", "missing_distance"])
def test_declared_journey_dates_and_month_end_arrival(game_db, steps, audit, case):
    # All seven travellers start in the capital; dates are independent worked examples.
    cases = [
        ("黄立极", "山东", 20, 20, "常速", (1627, 11, 10)),
        ("张瑞图", "山东", 10, 10, "常速", (1627, 10, 30)),
        ("施凤来", "山东", 11, 11, "常速", (1627, 11, 1)),
        ("王绍徽", "山东", 0, 1, "押运", (1627, 10, 21)),
        ("郭允厚", "山东", 31, 30, "常速", (1627, 11, 20)),
        ("李国普", "山东", 5, 5, "加急", (1627, 10, 16)),
        ("杨嗣昌", "广东", 5, 5, "常速", (1628, 3, 30)),
    ]
    reply = {"facts": [{"entity_type": "person", "entity": name, "create": False,
        "changes": [{"field": "location", "value": destination},
                    {"field": "departure_day", "value": day},
                    {"field": "travel_speed", "value": pace}], "text": ""}
        for name, destination, day, _, pace, _ in cases]}
    retry = None
    if case == "missing_day":
        # Isolate the missing day first. The recorded retry also has obsolete numeric speeds.
        retry = (RECORDED / "month_travel.txt").read_text()
        reply["facts"] = reply["facts"][:1]
        del reply["facts"][0]["changes"][1]
    elif case == "invalid_speed":
        reply["facts"] = reply["facts"][:1]
        reply["facts"][0]["changes"][2]["value"] = 2
    elif case == "missing_distance":
        reply["facts"] = reply["facts"][:1]
        reply["facts"][0]["changes"][0]["value"] = "新地区"
        reply["facts"].append({"entity_type": "region", "entity": "新地区", "create": True, "changes": [], "text": ""})
    if case == "restart":
        reply["facts"][0]["changes"][1]["value"] = 1
        reply["facts"][1:1] = [
            {"entity_type": "person", "entity": "黄立极", "create": False, "text": "",
             "changes": [{"field": "status", "value": "inactive"}]},
            {"entity_type": "person", "entity": "黄立极", "create": False, "text": "",
             "changes": [{"field": "status", "value": "active"}, {"field": "location", "value": "山东"},
                         {"field": "departure_day", "value": 20}]},
        ]
    first = json.dumps(reply)
    replies = [first, retry or first]
    if case == "retry":
        invalid = json.loads(replies[0])
        invalid["facts"].extend([
            {"entity_type": "person", "entity": "黄立极", "create": False, "text": "",
             "changes": [{"field": "status", "value": "inactive"}]},
            {"entity_type": "person", "entity": "黄立极", "create": False, "text": "",
             "changes": [{"field": "status", "value": "active"}, {"field": "location", "value": "山东"}]},
        ])
        replies[0] = json.dumps(invalid)
    with TestClient(create_app(game_db.parent)) as client:
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        feedback = submit(client, *replies)
        assert client.get("/state").json()["game"]["failure"] is None
        ledger = audit(game_db)
        if case not in {"journeys", "restart", "retry"}:
            expected = {
                "missing_day": "facts[0].departure_day",
                "invalid_speed": "facts[0].changes[2].value", "missing_distance": "facts[0].location",
            }[case]
            assert feedback[0]["field"] == expected
            assert not [f for f in ledger["facts"] if f["kind"] in {"departed", "arrived"}]
            unhandled = [f for f in ledger["facts"] if f["kind"] == "unhandled"]
            assert len(unhandled) == 1
            failure = next(f for f in ledger["facts"] if f["kind"] == "refused")["detail"]["result"]["failure_point"]
            assert json.loads(failure)["field"] == ("facts[0].changes[1].value" if case == "missing_day" else expected)
            return
        assert not [f for f in ledger["facts"] if f["kind"] == "unhandled"]
        assert len([f for f in ledger["facts"] if f["kind"] == "departed"]) == (8 if case == "restart" else 7)
        assert [content["field"] for content in feedback] == (
            ["facts[8].departure_day"] if case == "retry" else []
        )
        data = {e["key"]: e["data"] for e in ledger["entities"] if e["kind"] == "person"}
        for name, destination, _, day, pace, expected in cases:
            assert data[name]["departure_date"] == {"year": 1627, "month": 10, "day": day}
            assert data[name]["arrival_date"] == dict(zip(("year", "month", "day"), expected))
            assert data[name]["travel_speed"] == pace
            assert data[name]["transit_to"] == destination
        read = client.app.state.web.game.court.read
        returned = client.portal.call(read.read_records, "world", "distance", "北直隶 / 京师")
        assert returned["entities"][0]["data"]["山东"] == {
            "distance": 900, "days": {"常速": 20, "加急": pytest.approx(10.5882352941), "押运": 20},
            "delivery_days": 3, "deadline_days": 20,
        }
        assert returned["entities"][0]["data"]["北直隶 / 京师"]["distance"] == 0
        # A second location declaration while travelling cannot change this journey.
        assert not submit(client, {"facts": [{
            "entity_type": "person", "entity": "杨嗣昌", "create": False,
            "changes": [{"field": "location", "value": "山东"}], "text": ""}]})
        news = worlds()
        steps["world"] = news.model()
        client.post("/actions", json={"action": "month"}).raise_for_status()
        assert client.get("/state").json()["game"]["failure"] is None
        ledger = audit(game_db)
        # Whoever is due by the day the emperor sits down again is there and reported to the desk brief.
        assert sorted(
            (a["person"], a["destination"], (a["date"]["year"], a["date"]["month"], a["date"]["day"]))
            for a in news.inputs[0]["arrivals"]
        ) == sorted((name, dest, expected) for name, dest, _, _, _, expected in cases if expected[0] == 1627)
        result = {e["key"]: e["data"] for e in ledger["entities"] if e["kind"] == "person"}
        for name, destination, _, _, _, expected in cases:
            if expected[0] == 1627:
                assert result[name]["location"] == destination
                assert result[name]["transit_to"] == ""
                assert result[name]["departure_date"] is None
                assert result[name]["arrival_date"] is None
                assert result[name]["travel_speed"] is None
            else:
                assert result[name] == data[name]
        assert sorted(tuple(f["detail"]["date"].values()) for f in ledger["facts"] if f["kind"] == "arrived") == sorted(
            expected for *_, expected in cases if expected[0] == 1627)


def test_arrived_official_with_empty_transit_to_is_in_capital(game_db, steps):
    with TestClient(create_app(game_db.parent)) as client:
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        assert not submit(client, {"facts": [fact("person", "黄立极", location="山东", departure_day=1)]})
        court = client.app.state.web.game.court
        court.settle_journeys({"id": "world", "year": 1627, "month": 12, "day": 1})
        assert not submit(client, {"facts": [fact("person", "黄立极", location="京师", departure_day=1)]})
        court.settle_journeys({"id": "world", "year": 1628, "month": 2, "day": 1})
        assert "黄立极" in court.read.capital_people()


def test_an_escort_arrives_as_he_was_and_a_recall_brings_back(player, court):
    abroad = {"transit_to": "河南", "departure_date": {"year": 1627, "month": 10, "day": 1}, "arrival_date": {"year": 1628, "month": 6, "day": 1}}
    # How each stands, what the declaration says of him besides the road, and how he arrives.
    people = {"在押": ({"status": "下狱"}, {}, "下狱"), "伏法": ({"status": "伏诛"}, {}, "伏诛"),
              "就逮": ({"status": "active"}, {"status": "下狱"}, "下狱"), "途中就逮": ({"status": "active", **abroad}, {"status": "下狱"}, "下狱"),
              "居家": ({"status": "offstage"}, {}, "active"), "罢官": ({"status": "dismissed"}, {}, "active")}
    for name, (standing, _, _) in people.items():
        court.record(("person", name), [("created", {})], {"name": name, "power_id": "大明", "location": "山东", **standing})
    press(player, *(fact("person", name, location="京师", departure_day=1, **said) for name, (_, said, _) in people.items()))
    press(player)
    arrived = {p.key: (p.data["location"], p.data["status"]) for p in court.read.entities("audit", kind="person", key=list(people))}
    assert arrived == {name: ("京师", after) for name, (_, _, after) in people.items()}
    assert people.keys() & set(court.read.waiting_audience()) == {"居家", "罢官"}
