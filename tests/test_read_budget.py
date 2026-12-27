"""Medium: HTTP query work excludes closed nights and settled months.

Closed nights or settled empty months precede the same current work and questions.
The measured requests need the current night and unresolved question, not those
older nights. Scene generation is excluded: #1978 explicitly makes the earlier
witnessed nights part of its readable catalogue, so those nights are relevant.
Month opening (which legitimately reads all emperor material) is outside the
measurement; the measured month request resumes an already open month.
"""

from contextlib import contextmanager
from shutil import copyfile

import pytest
from sqlalchemy import Engine, event
from starlette.testclient import TestClient

from ming.web import create_app
from tests.test_court import configured_directory



@contextmanager
def measure_reads():
    """Observe SQL without consuming or replacing its real cursor."""
    result = {"budget": [0, 0], "entity_writes": 0, "event_rows": 0, "distinct": set()}

    def count_reads(**query):
        compiled = query["context"].compiled
        if compiled is None:
            return
        if compiled.statement.is_insert and compiled.statement.table.name == "entities":
            result["entity_writes"] += len(query["parameters"]) if query["executemany"] else 1
        if compiled.statement.is_select:
            result["distinct"].add((query["statement"], query["parameters"]))
            result["budget"][0] += 1
            probe = query["conn"].connection.cursor()
            try:
                probe.execute(query["statement"], query["parameters"])
                row_count = len(probe.fetchall())
                result["budget"][1] += row_count
                if any(getattr(table, "name", None) == "ledger_events"
                       for table in compiled.statement.get_final_froms()):
                    result["event_rows"] += row_count
            finally:
                probe.close()

    event.listen(Engine, "after_cursor_execute", count_reads, named=True)
    try:
        yield result
    finally:
        event.remove(Engine, "after_cursor_execute", count_reads)


def test_idle_load_reads_the_desk_once(game_db, steps):
    with TestClient(create_app(game_db.parent)) as client, measure_reads() as reads:
        assert client.post("/actions", json={"action": "load", "save": game_db.name}).status_code == 200
        client.portal.call(client.app.state.web.game.drain)
    assert reads["budget"][0] == len(reads["distinct"])


@pytest.mark.parametrize(
    "pending_histories",
    [
        pytest.param("night", marks=pytest.mark.xdist_group("history-night")),
        pytest.param("month", marks=pytest.mark.xdist_group("history-month")),
    ],
    indirect=True,
)
@pytest.mark.parametrize("action", ["state", "choose"])
def test_http_read_work_ignores_unrelated_history(
    tmp_path, steps, action, pending_histories, audit
):
    budgets = []
    for size in (1, 2, 4):
        source = pending_histories[size]
        ledger = audit(source)
        signer = next(e["id"] for e in ledger["entities"] if (e["kind"], e["key"]) == ("person", "崔呈秀"))
        directory = tmp_path / str(size)
        directory.mkdir()
        save = copyfile(source, directory / source.name).name
        app = create_app(configured_directory(directory))
        with TestClient(app) as client:
            client.post("/actions", json={"action": "load", "save": save})
            client.portal.call(app.state.web.game.drain)
            payload = {"action": action, "words": "召见。"}
            pending = client.get("/state").json()["game"]["petitions"]
            if action == "choose":
                # Another petition of the same matter stays open, so nothing is worked in the background yet.
                petition = next(p for p in pending if p["signer"] == "崔呈秀")
                payload.update(petition=petition["id"], option=0)

            with measure_reads() as reads:
                response = (
                    client.get("/state")
                    if action == "state"
                    else client.post("/actions", json=payload)
                )
                client.portal.call(app.state.web.game.drain)
            assert response.status_code == (200 if action == "state" else 204)
            state = (response if action == "state" else client.get("/state")).json()["game"]
            assert state["failure"] is None
            assert len(state["petitions"]) == len(pending) - (action == "choose")
            # The one aggregate written is rebuilt from its Created event and its own recorded facts.
            expected = 1 + sum(f["entity_id"] == signer for f in ledger["facts"]) if action == "choose" else 0
            assert reads["event_rows"] == expected
            budgets.append((reads["budget"][0], reads["budget"][1] - expected))

    assert budgets[0] == budgets[1] == budgets[2]
