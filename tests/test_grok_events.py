import json

import pytest

from ming.middle.cli_model import GrokEvents, SessionNotFound

SESSION_ID = "96d3b872-93c1-41ce-b925-8036f6c9ee35"
MISSING = f"No session found with ID: {SESSION_ID}"


def test_text_chunks_are_emitted_once() -> None:
    events = GrokEvents(SESSION_ID)
    for chunk in ('{"facts":', '[]}'):
        assert list(events.observe({"type": "text", "data": chunk})) == [chunk]
    assert list(events.observe({"type": "end", "structuredOutput": {"facts": []}})) == []
    assert events.failure(0, "") is None


@pytest.mark.parametrize("message", [
    f"No saved copy of session {SESSION_ID} was found remotely. "
    "Check the id, or run `grok --resume` to pick a session.",
    MISSING,
    f"{MISSING}. Sessions saved to the session registry weren't searched: "
    "no live xAI login is stored here; run 'grok login' to search them.",
])
def test_missing_session(message: str) -> None:
    events = GrokEvents(SESSION_ID)
    list(events.observe({"type": "error", "message": message}))
    with pytest.raises(SessionNotFound):
        events.failure(1, "")


@pytest.mark.parametrize(("code", "message"), [
    (1, "No session found with ID: 96d3b872-93c1-41ce-b925-8036f6c9ee36"),
    (1, f"{MISSING}x. Sessions saved elsewhere."),
    (1, "Login failed"),
    (2, MISSING),
])
def test_other_failures(code: int, message: str) -> None:
    events = GrokEvents(SESSION_ID)
    error = {"type": "error", "message": message}
    list(events.observe(error))
    assert events.failure(code, "stderr") == f"grok exited {code}\nstderr\n{json.dumps(error)}"
