"""Medium: HTTP/CLI entry acceptance with per-step recorded model overrides."""

import asyncio
import json
import sqlite3
from collections import defaultdict
from contextlib import asynccontextmanager, closing
from functools import partial
from pathlib import Path

import pytest
from pydantic_ai.exceptions import ModelHTTPError, UnexpectedModelBehavior
from pydantic_ai.messages import (
    ModelResponse,
    ToolCallPart,
)
from pydantic_ai.models.test import TestModel
from pydantic_ai.models.wrapper import WrapperModel
from httpx import ASGITransport, AsyncClient
from starlette.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

from ming.middle.court import Court
from ming.middle.invoke import Configuration
from ming.web import create_app
from tests.desk_models import choose_all, matter, matters, works
from tests.recorded import INVALID_RECORDING, RECORDED, RECORDED_REPLIES
from tests.test_court import configured_directory, fact, reopening, replaying
from tests.test_desk import Player


def state_updates(events: asyncio.Queue) -> list[dict]:
    """Consume the current batch; never wait for the writer."""
    states = []
    while not events.empty():
        frame = events.get_nowait()
        if frame["event"] == "state":
            states.append(frame["data"])
    return states


def test_menu_creates_distinct_games_and_opens_only_existing_saves(
    tmp_path: Path, steps,
) -> None:
    app = create_app(tmp_path)
    events = asyncio.Queue()
    app.state.web.listeners.add(events)
    with TestClient(app) as client:
        menu = client.get("/state").json()
        assert (menu["saves"], menu["save"], menu["game"]) == ([], None, None)
        assert menu["missing_settings"] == ["model"]
        for action in ("new", "continue", "load"):
            assert client.post("/actions", json={"action": action}).status_code == 409
        assert client.get("/state").json()["saves"] == []
        client.post("/actions", json={"action": "settings", "settings": {"model": "recorded"}}).raise_for_status()
        assert state_updates(events)[0]["missing_settings"] == []
        assert client.post("/actions", json={"action": "continue"}).status_code == 404
        assert (
            client.post(
                "/actions", json={"action": "load", "save": "missing.sqlite"}
            ).status_code
            == 404
        )
        assert state_updates(events) == []
        first = client.post("/actions", json={"action": "new"}).json()["save"]
        assert [state["save"] for state in state_updates(events)] == [first]
        treasury = client.get("/state").json()["game"]["treasury"]
        assert set(treasury) == {"国库", "内库"}
        assert all(type(amount) in (int, float) for amount in treasury.values())
        choose_all(client)
        client.portal.call(client.app.state.web.game.drain)
        state_updates(events)
        client.post("/actions", json={"action": "open"}).raise_for_status()
        assert [state["game"]["face"] for state in state_updates(events)] == ["audience"]
        client.post("/actions", json={"action": "open"}).raise_for_status()
        assert state_updates(events) == []
        before = client.get("/records").json()
        night = client.get("/state").json()["game"]["night"]
        for _ in range(2):
            client.post("/actions", json={"action": "menu"}).raise_for_status()
            menu = client.get("/state").json()
            assert (menu["save"], menu["game"]) == (None, None)
            assert [(state["save"], state["game"]) for state in state_updates(events)] == (
                [(None, None)] if _ == 0 else []
            )
        client.post("/actions", json={"action": "load", "save": first}).raise_for_status()
        assert [(state["save"], state["game"]["night"]["id"]) for state in state_updates(events)] == [(first, night["id"])]
        assert client.get("/state").json()["game"]["night"] == night
        assert client.get("/records").json() == before
        second = client.post("/actions", json={"action": "new"}).json()["save"]
        assert [state["save"] for state in state_updates(events)] == [second]
        assert first != second
        stamps = {p: p.stat().st_mtime_ns for p in tmp_path.glob("*.sqlite*")}
        listing = client.get("/state").json()["saves"]
        assert [row["name"] for row in listing] == [second, first]
        for row in listing:
            db = tmp_path / row["name"]
            latest_ns = max(stamps[p] for p in (db, db.with_suffix(".sqlite-wal")) if p in stamps)
            assert row["saved_at"] == latest_ns / 1_000_000
        assert {p: p.stat().st_mtime_ns for p in tmp_path.glob("*.sqlite*")} == stamps
        assert (
            client.post("/actions", json={"action": "continue"}).json()["save"]
            == second
        )
        assert state_updates(events) == []
        assert (
            client.post("/actions", json={"action": "load", "save": first}).json()[
                "save"
            ]
            == first
        )
        assert [state["save"] for state in state_updates(events)] == [first]
        records = client.get("/records").json()
        assert {e["kind"] for e in records["entities"]} == {
            "person",
            "calendar",
            "incumbency",
            "night",
            "decree",
        }
        assert all(
            set(e["data"]) <= {"name", "appointments", "location", "status", "identity_description", "transit_to", "waiting_audience", "departure_date", "arrival_date", "travel_speed"}
            for e in records["entities"]
            if e["kind"] == "person"
        )
        people = {e["key"]: e["data"] for e in records["entities"] if e["kind"] == "person"}
        assert "福临" not in people
        assert "status" not in people["黄道周"]
        assert "status" not in people["王在晋"]
        assert "status" not in people["洪承畴"]
        assert people["胡廷宴"]["status"] == "罢官"
        assert (
            client.post(
                "/actions", json={"action": "load", "save": "../outside.sqlite"}
            ).status_code
            == 400
        )
        assert state_updates(events) == []
    with TestClient(create_app(tmp_path)) as client:
        assert {entry["name"] for entry in client.get("/state").json()["saves"]} == {first, second}
        assert client.get("/state").json()["game"] is None
        assert (
            client.post("/actions", json={"action": "continue"}).json()["save"]
            == second
        )


@pytest.mark.parametrize("steps", ["approved"], indirect=True)
@pytest.mark.parametrize("game_db", ["first_night"], indirect=True)
def test_a_failed_translation_is_made_up_beside_the_next_night(game_db: Path, steps, audit) -> None:
    received: dict = {}
    app = create_app(game_db.parent)
    with TestClient(app) as client:
        save = client.post(
            "/actions", json={"action": "load", "save": game_db.name}
        ).json()["save"]
        case = json.loads((RECORDED / "night_approved.json").read_text())
        steps["NightDeclaration"] = replaying([ModelHTTPError(429, "recording"), *case["replies"]])
        for words in case["words"]:
            assert client.post("/actions", json={"action": "say", "words": words}).status_code == 204
        client.post("/actions", json={"action": "load", "save": save})
        assert (
            client.get("/state").json()["game"]["failure"]["action"]
            == "translation"
        )
        received["retry"] = []

        async def retry_translation(messages):
            async with AsyncClient(transport=ASGITransport(app), base_url="http://game") as http:
                state = (await http.get("/state")).json()["game"]
                opened = await http.post("/actions", json={"action": "open"})
                received["retry"].append((state["running"], state["pending"], opened.status_code))
                # Preserve the accepted old-night work, with the new
                # night already open, at the external model boundary.
                (game_db.parent / "recovery").mkdir()
                with closing(sqlite3.connect(game_db)) as source, closing(
                    sqlite3.connect(game_db.parent / "recovery" / game_db.name)
                ) as target:
                    source.backup(target)
            return case["replies"][0]

        steps["NightDeclaration"] = replaying(retry_translation)
        assert (
            client.post("/actions", json={"action": "retry"}).status_code == 204
        )
        assert client.portal is not None
        client.portal.call(app.state.web.game.drain)
        assert received.pop("retry") == [(False, None, 204)]
        # The other HTTP chain opened this night while translation awaited.
        assert client.get("/state").json()["game"]["night"]["closed"] is False
        steps["NightDeclaration"] = replaying(case["replies"])
        with TestClient(create_app(configured_directory(game_db.parent / "recovery"))) as restored:
            events = asyncio.Queue()
            restored.app.state.web.listeners.add(events)
            restored.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
            restored.portal.call(restored.app.state.web.game.drain)
            game = restored.get("/state").json()["game"]
            assert game["night"]["closed"] is False
            # Opening and finishing recovery each refresh once;
            # completion refreshes /records even with the same night.
            assert [
                (state["game"]["night"]["id"], state["game"]["running"], state["game"]["failure"])
                for state in state_updates(events)
            ] == [(game["night"]["id"], False, None)] * 2
            assert [
                entity["data"]["result"]
                for entity in restored.get("/records").json()["entities"]
                if entity["kind"] == "night" and entity["data"]["closed"]
            ] == ["translated"]
        steps["NightDeclaration"] = replaying([(RECORDED / "night_empty.txt").read_text()])
        client.post("/actions", json={"action": "dismiss"}).raise_for_status()
        client.portal.call(app.state.web.game.drain)
        client.post("/actions", json={"action": "month"}).raise_for_status()
        game = client.get("/state").json()["game"]
        assert (game["failure"], game["date"]["month"], game["face"]) == (None, 11, "desk")
        ledger = audit(game_db)
        decree = next(e["id"] for e in ledger["entities"] if e["kind"] == "decree")
        assert {"deliberation", "landed", "worked"} <= {f["kind"] for f in ledger["facts"] if f["entity_id"] == decree}
        assert {f["detail"]["action"] for f in ledger["facts"]
                if f["kind"] == "interaction" and f["detail"]["status"] == "failed"} == {"translation"}


@pytest.mark.parametrize(
    ("step", "failure", "game_db"),
    [
        (
            step,
            RuntimeError,
            "opening_db"
            if step == "month"
            else "first_night"
            if step == "say"
            else "spoken_night",
        )
        for step in (
            "say",
            "translation",
            "month-translation",
            "translation-then-month",
            "month",
        )
    ]
    + [
        ("translation", ConnectionError, "spoken_night"),
        ("translation", UnexpectedModelBehavior, "spoken_night"),
    ],
    indirect=["game_db"],
)
@pytest.mark.usefixtures("clock")
def test_settings_survive_reopening_and_failed_scene_retries_in_place(
    tmp_path: Path, game_db: Path, step: str, failure: type[Exception], steps
) -> None:
    name = (
        "scene"
        if step == "say"
        else "NightDeclaration"
        if "translation" in step
        else "matters"
    )
    working = steps[name]
    setting = {"time_of_day": "子时", "location": "文华殿"}
    if step == "say":
        # The explicit retry is a new run. Its successful declaration survives
        # a transient failure of the subsequent HTTP request.
        setting = {"time_of_day": "亥时", "location": "便殿"}
        working = steps.http(name, [
            ModelResponse(parts=[ToolCallPart("declare_setting", {"setting": setting})]),
            503, RECORDED_REPLIES["scene"],
        ])
    steps[name] = replaying([
        *([ModelResponse(parts=[ToolCallPart("declare_setting", {"setting": {"time_of_day": "子时", "location": "文华殿"}})])] if step == "say" else []),
        *[failure("external backend unavailable")] * 2,
    ])
    settings = Configuration(backend="claude-cli")
    with TestClient(create_app(tmp_path)) as client:
        assert (
            client.post(
                "/actions",
                json={"action": "settings", "settings": {"backend": "unknown"}},
            ).status_code
            == 400
        )
        client.post(
            "/actions", json={"action": "settings", "settings": settings.model_dump()}
        )
        save = client.post(
            "/actions", json={"action": "load", "save": game_db.name}
        ).json()["save"]
        events = asyncio.Queue()
        client.app.state.web.listeners.add(events)
        if step == "month":
            client.post("/actions", json={"action": "month"})
        elif step == "say":
            client.post(
                "/actions", json={"action": "say", "words": INVALID_RECORDING["emperor_words"]}
            )
        else:
            client.post("/actions", json={"action": "dismiss"})
            client.post("/actions", json={"action": "load", "save": save})
            if step == "month-translation":
                client.post("/actions", json={"action": "month"})
        game = client.get("/state").json()["game"]
        seen = [(state["game"]["running"], state["game"]["failure"] and state["game"]["failure"]["action"])
                for state in state_updates(events)]
        # A month shows whatever is ready as it goes; it still starts and ends once.
        assert (seen[:1] + seen[-1:] if step == "month" else seen) == [
            (step in {"say", "month"}, None),
            (False, "translation" if "translation" in step else step),
            *([(True, None), (False, "translation")] if step == "month-translation" else []),
        ]
        if step == "translation-then-month":
            assert game["failure"]["action"] == "translation"
            steps[name] = working
            client.post("/actions", json={"action": "month"})
            state = client.get("/state").json()["game"]
            assert state["failure"] is None
            assert state["date"]["month"] == 11
            assert state["running"] is False
            seen = [(update["game"]["running"], update["game"]["failure"],
                     update["game"]["date"]["month"], update["game"]["night"]["result"])
                    for update in state_updates(events)]
            assert (seen[0], seen[-1]) == ((True, None, 10, None), (False, None, 11, "unhandled"))
            return
        assert game["failure"]["action"] == (
            "translation" if step.endswith("translation") else step
        )
        assert game["failure"]["payload"]["type"] == failure.__name__
        assert not [
            f
            for f in client.get("/records").json()["facts"]
            if f["kind"] == "unhandled"
        ]
        assert game["date"]["month"] == (11 if step == "month" else 10)
        if step == "say":
            assert game["night"]["turns"] == []
            assert game["night"]["setting"] is None
    steps[name] = working
    with TestClient(create_app(tmp_path)) as client:
        events = asyncio.Queue()
        client.app.state.web.listeners.add(events)
        assert client.get("/state").json()["settings"] == settings.model_dump()
        client.post("/actions", json={"action": "continue"})
        assert [
            (state["save"], state["game"]["running"], state["game"]["failure"]["action"])
            for state in state_updates(events)
        ] == [(save, False, game["failure"]["action"])]
        assert client.get("/state").json()["game"]["failure"] == game["failure"]
        client.post("/actions", json={"action": "retry"})
        if step == "translation":
            client.portal.call(client.app.state.web.game.drain)
        game = client.get("/state").json()["game"]
        assert game["failure"] is None
        seen = [(state["game"]["running"], state["game"]["failure"], state["game"]["date"]["month"],
                 state["game"]["night"] and state["game"]["night"]["result"])
                for state in state_updates(events)]
        assert (seen[0], seen[-1]) == (
            (step != "translation", None, 11 if step == "month" else 10, None),
            (False, None, game["date"]["month"], game["night"] and game["night"]["result"]),
        )
        assert "month" in step or len(seen) == 2
        if step == "say":
            assert len(game["night"]["turns"]) == 1
            assert game["night"]["setting"] == setting
        elif step == "translation":
            assert game["date"]["month"] == 10
            assert game["night"]["result"] == "unhandled"
        else:
            assert game["date"]["month"] == 11
        assert game["running"] is False


class CountedModel(WrapperModel):
    """Counts requests at the model seam; the wrapped reply still runs."""

    def __init__(self, wrapped, name, invocations):
        super().__init__(wrapped)
        self.name = name
        self.invocations = invocations

    async def request(self, *args, **kwargs):
        self.invocations[self.name].append(args[0])
        return await super().request(*args, **kwargs)

    @asynccontextmanager
    async def request_stream(self, *args, **kwargs):
        self.invocations[self.name].append(args[0])
        async with super().request_stream(*args, **kwargs) as stream:
            yield stream


def counted(steps):
    invocations = defaultdict(list)
    for name, model in list(steps.items()):
        steps[name] = CountedModel(model, name, invocations)
    return invocations


def test_game_over_stops_the_month_and_survives_reload(game_db, steps):
    ending = {"ending": "边军哗变入关", "title": "宁锦兵变·清兵入关", "epitaph": "关宁久欠，士卒弃守，清兵遂陷京师。"}
    steps["work"] = works(({"kind": "天下事"}, {"facts": [fact("world", "天下", game_over=ending)]})).model()
    calls = counted(steps)
    with reopening(game_db.parent) as open_client:
        game = Player(open_client, game_db, steps)
        opening = game.state["treasury"]
        for advance in (game.press, game.reopen):
            state = advance()
            assert state["game_over"] == ending
            assert state["reign_stats"] == dict(months=2, approved=0, held=0, returned=0, forced=0, audiences=0)
            assert state["treasury"] == game.client.app.state.web.game.court.read.treasury(live=True) != opening
            assert (state["running"], state["face"], state["pending"], state["failure"]) == (False, "desk", None, None)
            for action in ("month", "open", "say", "choose", "dismiss", "retry", "discard"):
                assert game.act(action) == 409
        assert len(calls["work"]) == 1
        assert not any(calls[name] for name in ("matters", "petition", "world", "secret_report"))


def committed(db, product, action, snapshots, session):
    with closing(sqlite3.connect(db)) as source:
        kind, detail = source.execute(
            "SELECT kind, detail FROM facts WHERE kind IN ('interaction', ?) ORDER BY position DESC LIMIT 1", (product,),
        ).fetchone()
        detail = json.loads(detail)
        stage = "product" if kind == product else "accepted" if (
            kind == "interaction" and detail["action"] == action and detail["status"] != "failed"
        ) else None
        if stage is not None and not snapshots[stage].exists():
            with closing(sqlite3.connect(snapshots[stage])) as target:
                source.backup(target)


def freeze_action(game_db, case, steps):
    """Freeze real commits, not a normally drained save or hand-written events."""
    action, product, dismiss = case
    setting = {"time_of_day": "子时", "location": "文华殿"}
    if action == "say":
        # Two declares across a transient failure: books keep the successful run's setting.
        stale = {"time_of_day": "亥时", "location": "便殿"}
        steps["scene"] = steps.http("scene", [
            ModelResponse(parts=[ToolCallPart("declare_setting", {"setting": stale})]),
            503,
            ModelResponse(parts=[ToolCallPart("declare_setting", {"setting": setting}),
                                 *([ToolCallPart("dismiss", {})] if dismiss else [])]),
            RECORDED_REPLIES["scene"],
        ] * 2)
    snapshots = {stage: game_db.parent / stage / game_db.name for stage in ("accepted", "product")}
    for path in snapshots.values():
        path.parent.mkdir()
        configured_directory(path.parent)

    capture = partial(committed, game_db, product, action, snapshots)

    with TestClient(create_app(game_db.parent)) as client:
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        request = {"action": "dismiss" if action == "translation" else action}
        if action == "say":
            request["words"] = INVALID_RECORDING["emperor_words"]
        event.listen(Session, "after_commit", capture)
        try:
            client.post("/actions", json=request).raise_for_status()
            client.portal.call(client.app.state.web.game.drain)
        finally:
            event.remove(Session, "after_commit", capture)
        assert client.get("/state").json()["game"]["failure"] is None
    return snapshots, request, setting


@pytest.mark.parametrize("case,game_db", [
    (("say", "turn", False), "first_night"),
    (("say", "turn", True), "first_night"),
    (("translation", "unhandled", False), "spoken_night"),
    (("month", "month_accounts", False), "opening_db"),
], indirect=["game_db"])
@pytest.mark.usefixtures("clock")
def test_http_reopens_committed_action_gaps(game_db, case, audit, steps):
    action, product, dismiss = case
    snapshots, request, setting = freeze_action(game_db, case, steps)
    model_invocations = counted(steps)
    for stage, path in snapshots.items():
        before = audit(path)
        assert len([f for f in before["facts"] if f["kind"] == product]) == int(stage == "product")
        model_invocations.clear()
        with TestClient(create_app(path.parent)) as client:
            client.post("/actions", json={"action": "load", "save": path.name}).raise_for_status()
            client.portal.call(client.app.state.web.game.drain)
            state = client.get("/state").json()["game"]
            assert (state["failure"], state["running"]) == (None, False)
            assert state["date"]["month"] == (11 if action == "month" else 10)
            if action == "say":
                assert len(state["night"]["turns"]) == 1
                assert state["night"]["setting"] == setting
                assert state["night"]["turns"][0]["emperor_words"] == request["words"]
            after = audit(path)
            assert len([f for f in after["facts"] if f["kind"] == product]) == 1
            assert all(f in after["facts"] for f in before["facts"])
            if dismiss:
                assert (state["night"]["closed"], state["reported"]) == (True, None)
                assert state["night"]["result"] == "unhandled"
                assert stage != "product" or not model_invocations["scene"]
            elif stage == "product" and action != "month":
                assert not model_invocations
                assert after == before


@pytest.mark.parametrize("case", [
    (500, 1, 1, "matters"), (500, 3, 2, "matters"), (429, 1, 0, "matters"),
    (500, 3, 2, "rumour"), (500, 3, 2, "petition"),
    ("structure", 2, 0, "matters"), ("name", 2, 0, "matters"), ("nobody", 2, 0, "matters"),
    ("blank", 2, 0, "petition"), ("unnoted", 2, 0, "petition"),
])
def test_month_transport_retry_is_bounded_and_persistent(game_db: Path, case, steps, clock, audit) -> None:
    status, failures, waits, name = case
    asked = matter("边饷", ["黄立极"])
    petition = json.loads(RECORDED_REPLIES["petition"])
    good = {"matters": json.dumps({"matters": [asked]}), "petition": json.dumps(petition), "rumour": RECORDED_REPLIES["rumour"]}
    steps["matters"] = matters(asked, months=1)
    bad = {
        "structure": {"matters": [{"title": "边饷"}]},
        "name": {"matters": [{**asked, "signers": ["不存在的人"]}]},
        "nobody": {"matters": [{**asked, "signers": []}]},
        "blank": {**petition, "options": [{**petition["options"][0], "note": "　 "}]},
        "unnoted": {**petition, "options": [{"title": "准行"}]},
    }.get(status, status)
    replies = [bad if isinstance(bad, int) else json.dumps(bad)] * failures + [good[name]]
    steps[name] = steps.http(name, replies) if isinstance(status, int) else replaying(replies)
    with reopening(game_db.parent) as reopen:
        client = reopen()
        client.post("/actions", json={"action": "load", "save": game_db.name})
        client.post("/actions", json={"action": "month"})
        state = client.get("/state").json()["game"]
        assert len(clock) == waits
        assert all(2.5 <= delay <= 5 for delay in clock)  # No Retry-After on these responses.
        assert state["date"]["month"] == 11
        before = audit(game_db)
        if failures > 1 or status == 429:
            assert state["failure"]["payload"]["type"] == (
                "OutputRetriesExceeded"
                if isinstance(status, str)
                else "ModelRateLimitError" if status == 429 else "ModelServerError"
            )
            assert not [f for f in before["facts"] if f["kind"] == "unhandled"]
            assert len(state["petitions"]) == (name == "rumour")
            client = reopen()
            client.post("/actions", json={"action": "load", "save": game_db.name})
            assert client.get("/state").json()["game"]["failure"] == state["failure"]
            client.post("/actions", json={"action": "retry"})
            state = client.get("/state").json()["game"]
        assert (state["failure"], state["date"]["month"], len(state["petitions"])) == (None, 11, 1)
        ledger = audit(game_db)
        # Whatever was there when it broke still is, and nothing is paid, asked or written twice.
        assert all(f in ledger["facts"] for f in before["facts"] if f["kind"] != "interaction")
        counted_facts = [(f["kind"], f["detail"].get("section")) for f in ledger["facts"]]
        assert [counted_facts.count(kind) for kind in (
            ("month_accounts", None), ("matters_set", None), ("petition", None), ("reported", "rumour"), ("desk", "waiting"),
        )] == [1] * 5
        assert {e["key"]: e["data"]["taels"] for e in ledger["entities"] if e["kind"] == "account"} == {
            e["key"]: e["data"]["taels"] for e in before["entities"] if e["kind"] == "account"}


def test_treasury_unfreezes_when_desk_fills_before_rulings(game_db: Path, steps, audit) -> None:
    steps["matters"] = matters(matter("边饷", ["黄立极"]), months=1)
    steps["petition"] = steps.http("petition", [429, RECORDED_REPLIES["petition"]])
    with TestClient(create_app(game_db.parent)) as client:
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        opening = client.get("/state").json()["game"]["treasury"]
        client.post("/actions", json={"action": "month"}).raise_for_status()
        client.portal.call(client.app.state.web.game.drain)
        settling = client.get("/state").json()["game"]
        assert settling["date"]["month"] == 11 and not settling["desk"]["filled"]
        settled = {e["key"]: e["data"]["taels"] for e in audit(game_db)["entities"]
                   if e["kind"] == "account" and e["key"] in opening}
        assert settled != opening
        assert settling["treasury"] == opening
        client.post("/actions", json={"action": "retry"}).raise_for_status()
        client.portal.call(client.app.state.web.game.drain)
        pending = client.get("/state").json()["game"]
        assert pending["desk"]["filled"] and pending["petitions"] and not pending["desk"]["closed"]
        assert pending["treasury"] == settled
        choose_all(client)
        client.portal.call(client.app.state.web.game.drain)
        closed = client.get("/state").json()["game"]
        assert closed["desk"]["closed"]
        assert closed["treasury"] == settled


@pytest.mark.parametrize("game_db", ["secret_night"], indirect=True)
@pytest.mark.parametrize("light", ["light", "", None])
def test_light_channel_routes_month_calls(game_db, monkeypatch, light):
    from tests.test_channels import codex_response, install_codex, open_game, play_month

    requests = []
    install_codex(monkeypatch, partial(codex_response, requests=requests))
    api = {"backend": "api", "base_url": "https://recording.test/v1", "api_key": "test"}
    settings = {**api, "model": "main", "month_model": {**api, "model": "month"}}
    with TestClient(create_app(game_db.parent)) as client:
        open_game(client, settings, game_db)
        if light is not None:
            settings["light_model"] = {**api, "model": light, "effort": "low"}
            client.post("/actions", json={"action": "settings", "settings": settings}).raise_for_status()
        client.post("/actions", json={"action": "dismiss"}).raise_for_status()
        client.portal.call(client.app.state.web.game.drain)
        state = play_month(client)
    assert state["game"]["failure"] is None
    assert state["settings"]["light_model"] == (settings["light_model"] | {"interface": "responses"} if light else None)
    assert {(r.extensions["run"][0], json.loads(r.content)["model"]) for r in requests} == {
        *((name, light or "month") for name in ("rumour", "echo", "matters", "world")),
        *((name, "month") for name in ("deliberation", "work", "petition", "secret_report")),
    }
