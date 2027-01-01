"""The Claude subscription from the HTTP entry. The stand-in sits where the framework hands a request to Claude Code."""

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from pydantic_ai.exceptions import ModelServerError
from pydantic_ai.messages import ModelResponse
from pydantic_ai.models.claude_agent import ClaudeAgentModel
from pydantic_ai.models.function import DeltaToolCall, FunctionModel
from starlette.testclient import TestClient

from ming.middle.client_request import current_run
from ming.web import create_app
from tests.test_channels import MONTH_CALLS, assert_scene, open_game, play_month, reply_for, tool_calls


async def claude_answer(messages, info):
    """One tool round, then the recorded reply: what Claude Code hands back to the framework."""
    deps = current_run.get().ctx.deps
    offered = {tool.name for tool in info.function_tools}
    if not any(isinstance(message, ModelResponse) for message in messages):
        rounds = [("set_hall", {"add": ["王承恩"], "remove": []})] if "set_hall" in offered else []
        rounds += [("read_records", {"kind": "person", "key": "王承恩"}), *tool_calls(deps)]
        yield {index: DeltaToolCall(name, json.dumps(args), tool_call_id=f"call_{index}")
               for index, (name, args) in enumerate(rounds)}
        return
    text = reply_for(current_run.get().ctx.agent.name)
    yield text[: len(text) // 2]
    yield text[len(text) // 2 :]


# The saved name and effort, and what reaches Claude Code: a blank name asks for the account's default.
@pytest.mark.parametrize(("saved", "sent"), [(("", ""), ("default", "low")), (("sonnet", "high"), ("sonnet", "high"))])
def test_claude_subscription_plays_a_night_and_a_month(game_db: Path, monkeypatch, clock, saved, sent) -> None:
    requests = []
    standin = FunctionModel(stream_function=claude_answer)

    @asynccontextmanager
    async def request_stream(self, messages, settings, parameters, run_context=None):
        name = current_run.get().ctx.agent.name
        requests.append((name, self.model_name, settings["anthropic_effort"]))
        if len(requests) == 1:
            raise ModelServerError(self.model_name, "recorded failure")
        async with standin.request_stream(messages, settings, parameters, run_context) as response:
            yield response

    monkeypatch.setattr(ClaudeAgentModel, "request_stream", request_stream)
    app = create_app(game_db.parent)
    events = asyncio.Queue()
    app.state.web.listeners.add(events)
    with TestClient(app) as client:
        open_game(client, {"backend": "claude-cli", "model": saved[0], "effort": saved[1],
                           "month_model": {"backend": "claude-cli", "model": "opus", "effort": "medium"}}, game_db)
        for action in ({"action": "open"}, {"action": "say", "words": "宣王承恩"}, {"action": "dismiss"}):
            client.post("/actions", json=action).raise_for_status()
        client.portal.call(app.state.web.game.drain)
        assert_scene(client.get("/state").json(), events, game_db)
        state = play_month(client)
    assert (state["game"]["failure"], state["game"]["date"]["month"]) == (None, 11)
    assert len(clock) == 1  # The game's own retry asked the failed request again.
    assert {request[1:] for request in requests if request[0] in {"scene", "NightDeclaration"}} == {sent}
    assert {request[1:] for request in requests if request[0] not in {"scene", "NightDeclaration"}} == {("opus", "medium")}
    # The save keeps what the model was given: settings, tools, every message and tool result.
    calls = [json.loads(line) for line in game_db.with_suffix(".calls.jsonl").read_text().splitlines()]
    assert {call["backend"] for call in calls} == {"claude-cli"} and {"scene", "NightDeclaration", *MONTH_CALLS} <= {c["call"] for c in calls}
    given = json.loads(next(call for call in calls if call["call"] == "scene")["input"])
    assert (given["model"], given["settings"]["anthropic_effort"]) == sent
    assert "read_records" in {tool["name"] for tool in given["parameters"]["function_tools"]}
    assert any(part["part_kind"] == "tool-return" and part["tool_name"] == "read_records" and "王承恩" in json.dumps(part["content"], ensure_ascii=False)
               for message in given["messages"] for part in message["parts"])
