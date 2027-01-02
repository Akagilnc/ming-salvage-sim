"""Medium: unchanged CLI arguments and JSONL protocol use the shared actions."""

import asyncio
import io
import json
from functools import partial
from pathlib import Path
from shutil import copyfile
from threading import Event
from types import SimpleNamespace

import pytest
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.models.test import TestModel
from starlette.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

from ming.web import create_app

from ming.__main__ import main
from tests.desk_models import matter, matters, worlds
from tests.recorded import INVALID_RECORDING, RECORDED, RECORDED_REPLIES
from tests.test_court import replaying
from tests.test_desk import kinds, player
from tests.test_web import committed, state_updates


def test_waiting_people_follow_admissions_only_in_the_current_month(player):
    court = player.client.app.state.web.game.court
    assert player.act("open") == 204
    court.set_hall(court.latest_night().id, ["黄立极"], [])
    assert player.act("dismiss") == 204
    player.settle()
    date = player.press()["date"]
    player.answer()
    court.record(("person", "郭允厚"), [("changed", {})], {"status": "active", "waiting_audience": True})
    court.record(("calendar", "world"), [("desk", {
        "section": "waiting", "waiting_people": ["黄立极", "郭允厚"], "line": "王承恩禀，黄立极、郭允厚候见。", "date": date,
    })])
    assert player.state["waiting_people"] == ["郭允厚", "黄立极"]
    assert player.act("open") == 204
    court.set_hall(court.latest_night().id, ["黄立极"], [])
    assert player.state["waiting_people"] == ["郭允厚"]


@pytest.mark.parametrize("game_db", ["opening_desk"], indirect=True)
def test_pending_petitions_allow_audience_and_only_unanswered_are_held_on_advance(player, game_db, audit):
    desk, opened = player.desk, player.state["date"]["month"]
    assert desk["filled"] and not desk["closed"]
    assert player.act("open") == 204
    assert player.state["face"] == "audience"
    assert player.act("dismiss") == 204
    assert player.settle()["desk"] == desk
    papers = player.state["petitions"]
    first = papers[0]["id"]
    assert player.act("choose", petition=first, option=0) == 204
    player.reopen()
    # Nothing is left to hold, and no save falls between, where the opening has but one petition.
    stages = ("accepted", "product") if len(papers) > 1 else ("accepted",)
    snapshots = {stage: game_db.with_name(f"{stage}.sqlite") for stage in stages}
    capture = partial(committed, game_db, "choice", "month", snapshots)
    event.listen(Session, "after_commit", capture)
    try:
        assert player.press()["failure"] is None
    finally:
        event.remove(Session, "after_commit", capture)
    # Reopen both right after confirmation and partway through holding the remaining papers.
    for player.save in (game_db, *snapshots.values()):
        resumed = player.reopen()
        assert resumed["failure"] is None and resumed["date"]["month"] == opened % 12 + 1
        ledger = audit(player.save, replay=True)
        assert sorted((f["detail"]["petition_id"], f["detail"]["disposition"]) for f in kinds(ledger, "choice")) == sorted(
            (p["id"], None if p["id"] == first else "held") for p in papers)
        assert len(kinds(ledger, "ruled")) == len({p["matter_id"] for p in papers})


def state_before_the_month_ends():
    """Ask for state while the read-only world brief is outstanding."""
    script, whole, asked = worlds(), Event(), Event()

    async def lingering(messages, info):
        whole.set()
        await asyncio.to_thread(asked.wait, 10)
        async for part in script.stream(messages, info):
            yield part

    def lines():
        yield '{"action":"month"}\n'
        whole.wait(10)
        yield '{"action":"state"}\n'
        asked.set()
        yield from ('{"action":"drain"}\n', '{"action":"state"}\n')

    return FunctionModel(stream_function=lingering), SimpleNamespace(readline=partial(next, lines(), ""))


@pytest.mark.parametrize("game_db", ["approved_night"], indirect=True)
def test_cli_preserves_jsonl_and_resumes_failed_month(
    game_db: Path, steps, monkeypatch, capsys: pytest.CaptureFixture[str], opening_db
) -> None:
    steps["matters"] = matters(matter("边饷", ["黄立极"]))
    db = str(game_db)
    main(["month", "--db", db, "--backend", "claude-cli"])
    pending = json.loads(capsys.readouterr().out)
    assert set(pending) == {"date", "petitions"}
    assert pending["date"]["month"] == 11
    assert len(pending["petitions"]) == 1
    petition = pending["petitions"][0]
    rejected = [
        "not json", "1", ' {"words":"x"}', "[]", '{"action":["x"]}',
        '{"action":"say","words":5}',
        '{"action":"choose"}', '{"action":"choose","petition":null}',
        *(json.dumps({"action": "choose", "petition": petition["id"], "option": option})
          for option in (-1, len(petition["options"]), "0", 0.5, True)),
        '{"action":"choose","petition":"00000000-0000-0000-0000-000000000000","option":0}',
        '{"action":"month"}',
    ]
    with TestClient(create_app(game_db.parent)) as client:
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        client.portal.call(client.app.state.web.game.drain)
        assert client.post("/actions", json={"action": "say", "words": "退朝后说话"}).status_code == 409
        assert client.post("/actions", json={"action": "open"}).status_code == 204
        main(["read", "--db", db, "--identity", "audit"])
        before = json.loads(capsys.readouterr().out)
        events = asyncio.Queue()
        client.app.state.web.listeners.add(events)
        statuses = [([client.post("/actions", content=line).status_code for line in rejected],
                     client.get("/state").json()["game"]["failure"])]
        assert state_updates(events) == []
    main(["read", "--db", db, "--identity", "audit"])
    ledger = [json.loads(capsys.readouterr().out)]
    monkeypatch.setattr("sys.stdin", io.StringIO("\n".join([*rejected, '{"action":"state"}'])))
    main(["audience", "--db", db, "--backend", "claude-cli"])
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    statuses.append(([r["error"]["status"] for r in rows[1:-1]], rows[-1]["month_error"]))
    assert set(rows[0]) == {"night"}
    assert rows[-1]["petitions"] == pending["petitions"]
    main(["read", "--db", db, "--identity", "audit"])
    ledger.append(json.loads(capsys.readouterr().out))
    assert statuses == [([400] * 14 + [409], None)] * 2
    assert ledger == [before] * 2
    alternate = str(copyfile(game_db, game_db.with_name("choose.sqlite")))
    monkeypatch.setattr("sys.stdin", io.StringIO(
        json.dumps({"action": "choose", "petition": petition["id"], "option": 0})
        + '\n{"action":"drain"}\n{"action":"state"}\n'
    ))
    main(["audience", "--db", db, "--backend", "claude-cli"])
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    main(["choose", "--db", alternate, "--backend", "claude-cli", "--petition", petition["id"], "--option", "0"])
    result = json.loads(capsys.readouterr().out)
    assert set(result) == {"date", "petitions"}
    assert {key: rows[-1][key] for key in result} == result
    assert (result["petitions"], result["date"]["month"]) == ([], 11)
    main(["read", "--db", db, "--identity", "audit"])
    ledger = json.loads(capsys.readouterr().out)
    assert not [f for f in ledger["facts"] if f["kind"] == "interaction" and f["detail"]["status"] == "done"]
    steps["matters"] = replaying([RuntimeError("backend unavailable"), RECORDED_REPLIES["matters"]])
    monkeypatch.setattr(
        "sys.stdin",
        io.StringIO(
            "\n".join(json.dumps(action) for action in [
                {"action": "open"},
                {"action": "say", "words": INVALID_RECORDING["emperor_words"]},
                *({"action": action} for action in (
                    "dismiss", "drain", "state", "month", "drain", "state", "month", "drain", "state",
                )),
            ])
        ),
    )
    main(["audience", "--db", db, "--backend", "claude-cli"])
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert set(rows[0]) == {"night"}
    assert all(set(row) == {"scene", "night", "month_running", "month_error", "petitions", "desk", "date", "game_over"} for row in rows[1:])
    assert (rows[5]["month_error"], rows[5]["month_running"], rows[5]["petitions"]) == (None, False, [])
    assert rows[5]["night"]["closed"] is True
    assert [turn["emperor_words"] for turn in rows[5]["night"]["turns"]] == [INVALID_RECORDING["emperor_words"]]
    assert rows[8]["month_error"]["type"] == "RuntimeError"
    assert set(rows[8]["month_error"]) == {"type", "message", "log"}
    assert rows[-1]["month_error"] is None
    # The month opened at the press; going on with it does not open another.
    assert rows[-1]["date"] == rows[8]["date"]
    assert rows[8]["date"]["month"] == rows[5]["date"]["month"] + 1
    for entry in ("month", "audience"):
        steps["matters"] = replaying([RuntimeError("backend unavailable"), RECORDED_REPLIES["matters"]])
        with pytest.raises(SystemExit) as stopped:
            main(["month", "--db", db, "--backend", "claude-cli"])
        assert stopped.value.code == 1
        pending = json.loads(capsys.readouterr().out)
        main(["read", "--db", db, "--identity", "audit"])
        ledger = json.loads(capsys.readouterr().out)
        assert any(
            f["kind"] == "interaction" and f["detail"]["status"] == "failed"
            for f in ledger["facts"]
        )
        if entry == "audience":
            monkeypatch.setattr("sys.stdin", io.StringIO('{"action":"month"}\n{"action":"drain"}\n{"action":"state"}\n'))
        main([entry, "--db", db, "--backend", "claude-cli"])
        resumed = json.loads(capsys.readouterr().out.splitlines()[-1])
        assert resumed["date"] == pending["date"]
        assert resumed["petitions"] == []
    main(["read", "--db", db, "--identity", "audit"])
    ledger = json.loads(capsys.readouterr().out)
    assert not {"words", "petition", "option"}.intersection(next(
        f["detail"]["payload"] for f in reversed(ledger["facts"])
        if f["kind"] == "interaction" and f["detail"]["action"] == "month"
        and f["detail"]["status"] == "accepted"))
    # A world-only month can also be continued through JSONL before any audience exists.
    db = str(copyfile(opening_db, game_db.with_name("world.sqlite")))
    steps["matters"] = matters(matter("边饷", ["黄立极"]))
    main(["month", "--db", db, "--backend", "claude-cli"])
    petition = json.loads(capsys.readouterr().out)["petitions"][0]
    steps["scene"] = replaying([RuntimeError("scene unavailable")])
    monkeypatch.setattr("sys.stdin", io.StringIO("\n".join(json.dumps(r) for r in [
        {"action": "open"}, {"action": "choose", "petition": petition["id"], "option": 0},
        {"action": "drain"}, {"action": "open"}, {"action": "say", "words": INVALID_RECORDING["emperor_words"]},
    ])))
    main(["audience", "--db", db, "--backend", "claude-cli"])
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert rows[0]["night"] == rows[1]["night"]["id"] == rows[3]["night"]["id"]
    assert rows[1]["petitions"] == [petition]
    assert rows[3]["petitions"] == [] and rows[3]["date"]["month"] == 11
    opened = rows[4]["night"]
    assert opened["closed"] is False
    assert rows[5]["month_error"]["type"] == "RuntimeError"
    # Interrupt the accepted retry and its turn commit on the new month's desk.
    snapshots = {entry: Path(db).with_name(f"retry-{entry}.sqlite") for entry in ("accepted", "product")}
    capture = partial(committed, db, "turn", "say", snapshots)
    steps["scene"] = TestModel(call_tools=["dismiss"], custom_output_text=RECORDED_REPLIES["scene"])
    monkeypatch.setattr("sys.stdin", io.StringIO('{"action":"retry"}\n{"action":"drain"}\n{"action":"state"}\n'))
    event.listen(Session, "after_commit", capture)
    try:
        main(["audience", "--db", db, "--backend", "claude-cli"])
    finally:
        event.remove(Session, "after_commit", capture)
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert rows[-1]["date"]["month"] == 11
    assert rows[-1]["month_error"] is None
    for entry, alternate in snapshots.items():
        steps["scene"] = replaying([RuntimeError("scene unavailable")])
        monkeypatch.setattr("sys.stdin", io.StringIO('{"action":"state"}\n'))
        main(["audience", "--db", str(alternate), "--backend", "claude-cli"])
        rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        if entry == "accepted":
            assert rows[-1]["date"]["month"] == 11
            assert rows[-1]["night"]["id"] == rows[0]["night"] == opened["id"]
            assert rows[-1]["month_error"]["type"] == "RuntimeError"
            steps["scene"] = TestModel(call_tools=["dismiss"], custom_output_text=RECORDED_REPLIES["scene"])
            monkeypatch.setattr("sys.stdin", io.StringIO('{"action":"retry"}\n{"action":"drain"}\n{"action":"state"}\n'))
            main(["audience", "--db", str(alternate), "--backend", "claude-cli"])
            rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
            assert rows[-1]["night"]["closed"] is True
            assert [turn["emperor_words"] for turn in rows[-1]["night"]["turns"]] == [INVALID_RECORDING["emperor_words"]]
        else:
            assert rows[-1]["night"]["closed"] is False
            assert rows[-1]["night"]["date"] == {"year": 1627, "month": 11}
            assert rows[0]["night"] == rows[-1]["night"]["id"]
        assert rows[-1]["date"]["month"] == 11
        assert rows[-1]["month_error"] is None
    steps["NightDeclaration"] = replaying(
        [RuntimeError("translation unavailable")] * 2 + [(RECORDED / "night_empty.txt").read_text()]
    )
    monkeypatch.setattr("sys.stdin", io.StringIO('{"action":"dismiss"}\n{"action":"drain"}\n'))
    main(["audience", "--db", db, "--backend", "claude-cli"])
    before = json.loads(capsys.readouterr().out.splitlines()[-1])
    monkeypatch.setattr("sys.stdin", io.StringIO('{"action":"state"}\n{"action":"month"}\n{"action":"drain"}\n'))
    main(["audience", "--db", db, "--backend", "claude-cli"])
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert rows[0] == {"night": before["night"]["id"]}
    assert rows[2]["night"]["id"] == rows[0]["night"]
    for row in (before, rows[1], rows[-1]):
        assert row["night"]["closed"] is True
        assert row["month_error"]["type"] == "RuntimeError"
        assert row["date"]["month"] == 11
    steps["world"], stdin = state_before_the_month_ends()
    monkeypatch.setattr("sys.stdin", stdin)
    main(["audience", "--db", db])
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [(row["date"]["month"], row["month_running"]) for row in rows[2:]] == [(12, True), (12, False), (12, False)]
