"""Subscription channels from the HTTP entry. Stand-ins sit at the process or HTTP boundary."""

import asyncio
import base64
import io
import json
from collections import Counter
import os
from string import Template
import time
import tomllib
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from pathlib import Path
from functools import partial
from shutil import copyfile

import httpx2
import pytest
from mcp import Client
from openai.types.responses import (
    Response as OpenAIResponse,
    ResponseCompletedEvent,
    ResponseCreatedEvent,
    ResponseFunctionToolCall,
    ResponseOutputItemDoneEvent,
    ResponseOutputMessage,
    ResponseOutputText,
    ResponseTextDeltaEvent,
)
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.claude_agent import ClaudeAgentModel
from pydantic_ai.models.openai import OpenAIResponsesModel
from pydantic_ai.providers.openai import OpenAIProvider
from starlette.testclient import TestClient

from ming.__main__ import main
from ming.middle import codex_auth, invoke
from ming.middle.cli_model import GROK_OFF
from ming.month_steps.bench import Bench
from ming.middle.client_request import current_run
from ming.web import create_app
from tests.desk_models import choose_all, matter, echoed
from tests.recorded import INVALID_NIGHT, INVALID_RECORDING, RECORDED, RECORDED_REPLIES, stream_bytes
from tests.test_web import state_updates
from tests.test_court import feedback_payload, record_objects, record_results

CHAT_MODEL = "gpt-5.2"
CODEX_MODEL = "gpt-6.1-sol"
PI_MODEL = f"openai-codex/{CODEX_MODEL}"
REPLIES = RECORDED_REPLIES | {
    "scene": "殿上有人",
    "NightDeclaration": (RECORDED / "night_empty.txt").read_text(),
    "matters": json.dumps({"matters": [matter("边饷", ["黄立极"])]}),
    "work": "完",
}
USER_FILES = (
    Path.home() / ".codex" / "auth.json",
    Path.home() / ".codex" / "config.toml",
    Path.home() / ".grok" / "config.toml",
    Path.home() / ".grok" / "trusted_folders.toml",
    Path.home() / ".pi" / "agent" / "settings.json",
    Path.home() / ".pi" / "agent" / "mcp.json",
)


def stamp(path: Path) -> tuple[int, int] | None:
    if not path.exists():
        return None
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size


def jwt(payload: dict[str, object]) -> str:
    def enc(value: dict[str, object]) -> str:
        raw = json.dumps(value, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    return f"{enc({'alg': 'none'})}.{enc(payload)}.x"


def auth_file(path: Path, *, expired: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    exp = int(time.time()) - 100 if expired else int(time.time()) + 3600
    path.write_text(
        json.dumps(
            {
                "OPENAI_API_KEY": None,
                "auth_mode": "chatgpt",
                "tokens": {
                    "access_token": jwt({"exp": exp, "account_id": "acct"}),
                    "account_id": "acct",
                    "id_token": "kept-id",
                    "refresh_token": "old-refresh",
                },
            }
        )
    )


def mcp_url(args: tuple[str, ...], kwargs: dict[str, object]) -> str | None:
    cwd = Path(str(kwargs.get("cwd") or "."))
    if args[0] == "grok":
        config = cwd / ".grok" / "config.toml"
        if not config.is_file():
            return None
        servers = tomllib.loads(config.read_text(encoding="utf-8")).get("mcp_servers", {})
        env = kwargs["env"]
        assert isinstance(env, dict)
        return Template(servers.get("court", {}).get("url", "")).substitute(env) or None
    listed = cwd / ".pi" / "mcp.json"
    if not listed.is_file():
        return None
    servers = json.loads(listed.read_text())["mcpServers"]
    return next(iter(servers.values()))["url"]


def recorded_stream(binary: str, name: str) -> bytes | None:
    # Free prose about the month came back the same way from the call the rumour replaced.
    format_ = "sse" if binary == "codex" else "jsonl"
    path = RECORDED / "channels" / binary / f"{'gazette' if name == 'rumour' else name}.{format_}.gz"
    return stream_bytes(path) if path.exists() else None


def tool_calls(deps) -> list[tuple[str, dict[str, object]]]:
    if not isinstance(deps, Bench):
        return []
    return [("declare", {"items": [
        {"id": str(key), "declaration": {"facts": []}, "proposal": "边饷请裁。" if task.kind == "天下事" else ""}
        for key, task in deps.pending.items()]})]


def reply_for(name):
    if name == "world":
        return echoed(json.loads(current_run.get().ctx.prompt))
    return REPLIES[name]


def host_lines(binary: str, chunks: list[str], *, mode: str = "ok") -> list[bytes]:
    native = {"ok": current_run.get().ctx.agent.name, "empty": "empty"}.get(mode)
    if native and (stream := recorded_stream(binary, native)):
        return [stream]
    error = "down" if mode == "error" else None
    events: list[dict[str, object]]
    if binary == "grok":
        events = [{"type": "text", "data": chunk} for chunk in chunks]
        events.append({"type": "error", "message": error} if error else {"type": "end"})
    else:
        # Semantic host errors and the month's own calls still await a native recording.
        events = [
            {"type": "message_end", "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "".join(chunks)}],
                **({"stopReason": "error", "errorMessage": error} if error else {"stopReason": "stop"}),
            }},
            {"type": "agent_settled", "aborted": False},
        ]
    return [json.dumps(item).encode() + b"\n" for item in events]


async def chunks_for(url: str | None) -> list[str]:
    if url is not None:
        async with Client(url) as client:
            listed = await client.list_tools()
            names = [tool.name for tool in listed.tools]
            if "set_hall" in names:
                await client.call_tool("set_hall", {"add": ["王承恩"], "remove": []})
            if "read_records" in names:
                await client.call_tool("read_records", {})
            for name, args in tool_calls(current_run.get().ctx.deps):
                await client.call_tool(name, args)
    text = reply_for(current_run.get().ctx.agent.name)
    return [text[: len(text) // 2], text[len(text) // 2 :]]


def install_process(monkeypatch, *, mode: str = "ok"):
    calls: list[tuple[tuple[str, ...], dict[str, object]]] = []

    async def spawn(*args, **kwargs):
        output = asyncio.StreamReader(limit=kwargs.get("limit", 65536))
        proc = SimpleNamespace(stdout=output, returncode=0, wait=AsyncMock(return_value=0), communicate=AsyncMock(return_value=(b"", b"")))
        agent = current_run.get().ctx.agent.name
        calls.append((args, {**kwargs, "agent": agent}))
        if mode == "missing":
            raise FileNotFoundError(2, "No such file or directory", args[0])
        if mode == "retry" and agent == "NightDeclaration":
            translations = [info for _, info in calls if info["agent"] == "NightDeclaration"]
            translations[-1]["prompt"] = Path(args[args.index("--prompt-file") + 1]).read_text(encoding="utf-8")
        if mode == "exit" or ("--model" in args and args[args.index("--model") + 1] == "rejected-model"):
            output.feed_eof()
            proc.returncode = 1
            proc.wait.return_value = 1
            return proc
        url = mcp_url(args, kwargs)
        chunks = await chunks_for(url) if mode in {"ok", "retry"} else []
        if mode == "retry" and agent == "NightDeclaration" and len(translations) == 1:
            chunks = [INVALID_RECORDING["cases"]["unknown_entity"]["reply"]]
        for line in host_lines(args[0], chunks, mode="ok" if mode == "retry" else mode):
            output.feed_data(line)
        output.feed_eof()
        if args[0] == "grok" and mode == "ok":
            kwargs["stderr"].write(b"warning: plugin slow\n")
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    return calls


def codex_stream(name: str, stream: bool) -> httpx2.Response:
    """A recorded Responses answer; a request that does not stream gets the stream's completed response."""
    body = recorded_stream("codex", name) or codex_events([spoken(reply_for(name))])
    if not stream:
        _, _, completed = body.partition(b"event: response.completed\ndata: ")
        return httpx2.Response(200, json=json.loads(completed.split(b"\n\n")[0])["response"])
    return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=body)


def spoken(text: str) -> ResponseOutputMessage:
    return ResponseOutputMessage(type="message", id="msg_month", role="assistant", status="completed",
                                 content=[ResponseOutputText(type="output_text", text=text, annotations=[])])


def codex_events(output: list) -> bytes:
    """An answer the SDK itself spells, for calls no native recording exists of."""
    response = OpenAIResponse(
        id="resp_month", created_at=1792748281, model=CODEX_MODEL, object="response", output=output, status="completed",
        parallel_tool_calls=True, tool_choice="auto", tools=[],
    )
    events = [ResponseCreatedEvent(type="response.created", sequence_number=0,
                                   response=response.model_copy(update={"status": "in_progress", "output": []}))]
    for index, item in enumerate(output):
        if isinstance(item, ResponseOutputMessage):
            events.append(ResponseTextDeltaEvent(
                type="response.output_text.delta", sequence_number=len(events), item_id=item.id, output_index=index,
                content_index=0, delta=item.content[0].text, logprobs=[]))
        events.append(ResponseOutputItemDoneEvent(
            type="response.output_item.done", sequence_number=len(events), output_index=index, item=item))
    events.append(ResponseCompletedEvent(type="response.completed", sequence_number=len(events), response=response))
    return "".join(f"event: {event.type}\ndata: {event.model_dump_json()}\n\n" for event in events).encode()


def codex_response(
    request: httpx2.Request, exchange: dict | None = None,
    *, requests: list[httpx2.Request] | None = None, rejected: bool = False,
    read_args: dict[str, object] | None = None,
) -> httpx2.Response:
    if request.url.host == "auth.openai.com":
        return httpx2.Response(200, json={
            "access_token": jwt({"exp": int(time.time()) + 3600, "account_id": "acct"}),
            "refresh_token": "new-refresh",
        })
    context = current_run.get().ctx
    name = context.agent.name
    if requests is not None:
        request.extensions["run"] = (name, context.run_id)
        requests.append(request)
    if rejected:
        return httpx2.Response(400, json={"error": {"message": "unsupported effort"}})
    body = json.loads(request.content)
    if request.url.path.endswith("/chat/completions"):
        reply = reply_for(name)
        if read_args is not None and not any(m["role"] == "tool" for m in body["messages"]):
            reply = ModelResponse(parts=[ToolCallPart("read_records", read_args, tool_call_id="call_ledger")])
        return chat_response(body, reply(body["messages"]) if callable(reply) else reply)
    given = [item for item in body.get("input") or [] if isinstance(item, dict)]
    called = any(item.get("type") == "function_call" for item in given)
    records = [item for item in given if item.get("type") == "function_call_output" and isinstance(item.get("output"), str)]
    next_args = read_args if not called else None
    if exchange is not None and name == "matters":
        assert all(len(item["output"].encode("utf-8")) <= 20_000 for item in records)
        exchange["returned"], objects = record_objects(item["output"] for item in records)
        exchange["returned"] = dict(zip((item["call_id"] for item in records), exchange["returned"], strict=True))
        exchange["queries"] = {item["call_id"]: json.loads(item["arguments"]) for item in given if item.get("type") == "function_call"}
        calls = list(exchange["queries"].values())
        asked = [call.get("scope", {}).get("read") for call in calls]
        references = [value["read"] for value in objects if "read" in value]
        after = next(reversed(exchange["returned"].values())).get("next") if records else None
        if after is not None:
            next_args = {**calls[-1], "scope": {**calls[-1].get("scope", {}), "after": after}}
        elif reference := next((reference for reference in references if reference not in asked), None):
            next_args = {**read_args, "scope": {"read": reference}}
    calls = ([("read_records", next_args)] if name == "matters" and next_args is not None
             else [] if called else tool_calls(context.deps))
    if calls:
        # Schema-only boundary input: keep native recordings unchanged and
        # use SDK events for the calls whose arguments the application decides.
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=codex_events([
            ResponseFunctionToolCall(
                type="function_call", id=f"fc_{len(records)}_{index}", call_id=f"call_{len(records)}_{index}",
                name=tool, arguments=json.dumps(args), status="completed",
            ) for index, (tool, args) in enumerate(calls)
        ]))
    return codex_stream(({"scene": "scene-tool", "rumour": "read-records"}.get(name) if not called else None) or name,
                        body.get("stream"))


class TailBreak(httpx2.AsyncByteStream):
    """The given part of a recorded stream, then the connection drops while the client still reads."""

    def __init__(self, body: bytes) -> None:
        self.body = body

    async def __aiter__(self):
        yield self.body
        raise httpx2.ReadError("recorded tail break")


def tail_broken(handler, drop: str, seen: set[bytes], request: httpx2.Request) -> httpx2.Response:
    """Break each distinct request's stream once; a repeat is answered whole.

    `drop` is the last thing the provider said: "after" is its success ending, "length" an ending
    that says the answer was cut short, "before" (Codex) no ending at all.
    """
    response = handler(request)
    if response.headers.get("content-type") != "text/event-stream" or request.content in seen:
        return response
    seen.add(request.content)
    if request.url.path.endswith("/chat/completions"):
        # A Chat stream ends at [DONE]; the connection drops before it.
        body = response.content.replace(b"data: [DONE]\n\n", b"")
        if drop != "after":
            body = body.replace(b'"finish_reason": "stop"', b'"finish_reason": "%s"' % drop.encode())
    else:
        body, _, completed = response.content.partition(b"event: response.completed\ndata: ")
        if drop == "after":
            body = response.content
        elif drop == "length":
            event = json.loads(completed)
            event["response"] |= {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}
            body += f"event: response.incomplete\ndata: {json.dumps(event | {'type': 'response.incomplete'})}\n\n".encode()
    headers = {"content-type": "text/event-stream"}
    return httpx2.Response(response.status_code, headers=headers, stream=TailBreak(body))


def install_codex(monkeypatch, handler):
    monkeypatch.setattr(codex_auth, "_PROVIDERS", {})
    for module in (invoke, codex_auth):
        monkeypatch.setattr(module, "CallClient", partial(module.CallClient, transport=httpx2.MockTransport(handler)))

    def request_stream(self, messages, settings, parameters, run_context=None):
        # Claude Code sends its own HTTP: what the framework hands it is answered by the same recordings.
        provider = OpenAIProvider(http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)), api_key="recorded")
        settings = {**settings, "openai_reasoning_effort": settings["anthropic_effort"]}
        return OpenAIResponsesModel(self.model_name, provider=provider).request_stream(messages, settings, parameters, run_context)

    monkeypatch.setattr(ClaudeAgentModel, "request_stream", request_stream)


def chat_response(body, reply):
    if isinstance(reply, int):
        return httpx2.Response(reply, json={"error": {"message": "recorded failure"}})
    stream = body.get("stream")
    message = {"role": "assistant"}
    if isinstance(reply, ModelResponse):
        message["tool_calls"] = [
            {"id": p.tool_call_id, "type": "function", "function": {"name": p.tool_name, "arguments": p.args_as_json_str()},
             **({"index": index} if stream else {})} for index, p in enumerate(reply.parts)
        ]
    else:
        message["content"] = reply
    completion = {"id": "chatcmpl-recorded", "object": "chat.completion.chunk" if stream else "chat.completion",
                  "created": 1, "model": body["model"], "choices": [{"index": 0, "delta" if stream else "message": message,
                  "finish_reason": "tool_calls" if "tool_calls" in message else "stop"}]}
    if stream:
        return httpx2.Response(200, headers={"content-type": "text/event-stream"},
                               content=f"data: {json.dumps(completion)}\n\ndata: [DONE]\n\n".encode())
    return httpx2.Response(200, json=completion)


def open_game(client: TestClient, settings: dict[str, object], game_db: Path) -> None:
    client.post("/actions", json={"action": "settings", "settings": settings}).raise_for_status()
    client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()


def assert_scene(state: dict[str, object], events: asyncio.Queue, game_db: Path) -> None:
    game = state["game"]
    assert isinstance(game, dict)
    assert game["failure"] is None
    night = game["night"]
    assert isinstance(night, dict)
    assert night["result"] == "translated"
    assert "王承恩" in night["hall"]
    deltas = []
    while not events.empty():
        event = events.get_nowait()
        if event["event"] == "delta":
            deltas.append(event["data"])
    assert deltas
    live = ""
    for data in deltas:
        assert set(data) == {"text"}
        text = data["text"]
        assert isinstance(text, str) or (
            isinstance(text, dict) and set(text) == {"replace"}
            and isinstance(text["replace"], str)
        )
        live = text["replace"] if isinstance(text, dict) else live + text
    assert live == night["turns"][-1]["scene"]
    scene, = (c for c in map(json.loads, game_db.with_suffix(".calls.jsonl").read_text().splitlines()) if c["call"] == "scene")
    assert "宣王承恩" in scene["input"] and live == scene["output"] and scene["error"] is None
    assert not game_db.with_suffix(".errors.log").read_text()


@pytest.mark.parametrize(
    ("channel", "mode"),
    [(("grok", "", ""), "ok"), (("grok", "grok-4.7", "medium"), "ok"),
     (("pi", "", ""), "ok"), (("pi", f"{PI_MODEL}:high", "native-unknown"), "ok"),
     (("grok", "", ""), "retry"), (("grok", "", ""), "exit"), (("grok", "", ""), "error")],
)
def test_process_subscription_scene_lands_and_streams(
    game_db: Path, monkeypatch, clock, channel: tuple[str, str, str], mode: str
) -> None:
    backend, model, effort = channel
    before = {path: stamp(path) for path in USER_FILES}
    monkeypatch.setenv("GROK_HOME", str(game_db.parent / "grok-home"))
    monkeypatch.setenv("HOME", str(game_db.parent))
    monkeypatch.setenv("USERPROFILE", str(game_db.parent))
    calls = install_process(monkeypatch, mode=mode)
    app = create_app(game_db.parent)
    events = asyncio.Queue()
    app.state.web.listeners.add(events)
    with TestClient(app) as client:
        open_game(client, {"backend": backend, "model": model, "effort": effort}, game_db)
        client.post("/actions", json={"action": "open"}).raise_for_status()
        client.post("/actions", json={"action": "say", "words": "宣王承恩"}).raise_for_status()
        if mode not in {"exit", "error"}:
            client.post("/actions", json={"action": "dismiss"}).raise_for_status()
            client.portal.call(app.state.web.game.drain)
        state = client.get("/state").json()
    assert {path: stamp(path) for path in USER_FILES} == before
    assert state["settings"]["backend"] == backend
    assert state["settings"]["model"] == model
    assert calls
    for args, _ in calls:
        assert args[0] == backend
        if model:
            assert args[args.index("--model") + 1] == model
        else:
            assert "--model" not in args
        flag = {"grok": "--reasoning-effort", "pi": "--thinking"}[backend]
        assert args[args.index(flag) + 1] == (effort or "low")
    args, scene_info = next(call for call in calls if call[1]["agent"] == "scene")
    assert args[args.index("--session-id" if backend == "pi" else "--resume") + 1] == state["game"]["night"]["id"]
    if mode in {"exit", "error"}:
        assert [info["agent"] for _, info in calls].count("scene") == 1
        assert "--session-id" not in args
        assert state["game"]["night"]["turns"] == []
        assert state["game"]["failure"]["status"] == "failed"
        assert state["game"]["failure"]["action"] == "say"
        assert state["game"]["failure"]["payload"]["type"] == "ModelAPIError"
        assert Path(state["game"]["failure"]["payload"]["log"]).is_file()
        assert json.loads(game_db.with_suffix(".calls.jsonl").read_text().splitlines()[-1])["error"]
        return
    assert_scene(state, events, game_db)
    translation_args = next(args for args, kwargs in calls if kwargs["agent"] == "NightDeclaration")
    assert "--session-id" in translation_args
    assert "--resume" not in translation_args
    assert translation_args[translation_args.index("--session-id") + 1] != state["game"]["night"]["id"]
    if mode == "retry":
        translations = [(args, info) for args, info in calls if info["agent"] == "NightDeclaration"]
        assert len(translations) == 2
        assert clock == []
        assert all(args[args.index("--resume") + 1] == translation_args[translation_args.index("--session-id") + 1]
                   for args, _ in translations[1:])
        # The second turn hands the host the rule the recorded reply broke and what to do about it.
        feedback = feedback_payload(translations[1][1]["prompt"])
        assert set(feedback) == {"field", "current", "expected", "action"}
        assert (feedback["field"], feedback["expected"]) == ("decrees[0].people[0]", {"catalogue": "person"})
    if backend == "grok":
        assert "--trust" in args
        assert args[args.index("--tools") + 1] == "search_tool,use_tool"
        assert Path(args[args.index("--prompt-file") + 1]).suffix != ".json"
        assert "--verbatim" in args
        assert "--always-approve" in args and "--no-subagents" in args
        assert "--json-schema" not in args
        assert "--json-schema" not in translation_args
        env = scene_info["env"]
        assert isinstance(env, dict)
        assert all(env[key] == "0" for key in GROK_OFF)
    elif backend == "pi":
        assert "--approve" in args and "--no-mcp" not in args
        assert args[args.index("--tools") + 1] == "mcp__court__*"
        assert "-e" in args and args[args.index("-e") + 1] == "builtin:mcp"


# (backend, interface, model, effort, key[, drop]); interface None leaves the setting out.
@pytest.mark.parametrize("channel", [
    ("claude-cli", None, "", "", ""), ("codex", None, CODEX_MODEL, "", "test key"), ("codex", None, CODEX_MODEL, "native-unknown", "test key"),
    ("api", "chat", CHAT_MODEL, "", "test key"), ("api", "chat", CHAT_MODEL, "native-unknown", "test key"),
    # The official interface is the default; it carries a reasoning model's effort together with tools.
    ("api", None, CODEX_MODEL, "medium", "test key"), ("api", "responses", CODEX_MODEL, "", "test key"),
    # The framework itself rejects reasoning with tools over Chat Completions for this model.
    ("api", "chat", CODEX_MODEL, "medium", "test key"),
    # Pasted with surrounding whitespace: used without it, its middle untouched. A wrong key simply fails.
    ("api", "chat", CHAT_MODEL, "", " test key\n"), ("api", "chat", CHAT_MODEL, "", "test ke"),
    # The connection drops while each reply's tail is read, after a tool call and after the final answer:
    # both arrived once the provider said so; an answer the provider cut short did not.
    ("api", "chat", CHAT_MODEL, "", "test key", "after"), ("api", "chat", CHAT_MODEL, "", "test key", "length"),
])
def test_codex_scene_lands_and_streams(tmp_path: Path, monkeypatch, game_db: Path, channel) -> None:
    backend, interface, model, effort, key, *drop = channel
    drop = drop[0] if drop else None
    before = {path: stamp(path) for path in USER_FILES}
    home = tmp_path / "codex"
    auth_file(home / "auth.json", expired=(backend, effort) == ("codex", ""))
    monkeypatch.setenv("CODEX_HOME", str(home))
    bodies = []

    def provider(request: httpx2.Request) -> httpx2.Response:
        response = codex_response(request, requests=bodies, rejected=effort == "native-unknown",
                                  read_args={"kind": "person", "key": "王承恩"} if drop else None)
        # The API provider accepts exactly one key.
        if request.url.host == "api.example.test" and request.headers["authorization"] != "Bearer test key":
            return httpx2.Response(401, json={"error": {"message": "Incorrect API key provided."}})
        if backend == "claude-cli" and len(bodies) == 1:  # Narration beside the tool call is no part of the scene.
            return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=codex_events([
                spoken("先宣人。"), ResponseFunctionToolCall(type="function_call", id="fc_hall", call_id="call_hall", name="set_hall",
                                                   arguments=json.dumps({"add": ["王承恩"], "remove": []}))]))
        return response

    install_codex(monkeypatch, partial(tail_broken, provider, drop, set()) if drop else provider)
    app = create_app(game_db.parent)
    events = asyncio.Queue()
    app.state.web.listeners.add(events)
    with TestClient(app) as client:
        open_game(client, {"backend": backend, "model": model, "effort": effort, "base_url": "https://api.example.test/v1",
                           "api_key": key, **({"interface": interface} if interface else {})}, game_db)
        client.post("/actions", json={"action": "open"}).raise_for_status()
        client.post("/actions", json={"action": "say", "words": "宣王承恩"}).raise_for_status()
        client.post("/actions", json={"action": "dismiss"}).raise_for_status()
        client.portal.call(app.state.web.game.drain)
        state = client.get("/state").json()
    # Only the framework's own refusal sends nothing.
    assert bool(bodies) != (interface == "chat" and model == CODEX_MODEL)
    for request in bodies:
        body = json.loads(request.content)
        assert body["model"] == (model or "default")
        assert request.url.path.endswith("/chat/completions" if interface == "chat" else "/responses")
        assert (body.get("reasoning_effort") if interface == "chat"
                else body.get("reasoning", {}).get("effort")) == (effort or "low")
        assert bool(body["tools"])
    # Nothing is asked again: every agent ran once (each request carries its run).
    runs = {request.extensions["run"] for request in bodies}
    assert len(runs) == len({agent for agent, _ in runs})
    if effort == "native-unknown" or not bodies:
        assert state["game"]["failure"]["payload"]["type"] == "ModelRequestRejectedError"
    elif key == "test ke" or drop == "length":
        # The night was dismissed after the failed turn, so the desk reports it (ADR 0158, 2026-12-07).
        assert (state["game"]["reported"]["action"], state["game"]["reported"]["payload"]["type"]) == (
            "say", "ModelConnectionError" if drop else "ModelAuthenticationError")
    elif backend == "claude-cli":
        assert_scene(state, events, game_db)
        data = json.loads(json.loads(game_db.with_suffix(".calls.jsonl").read_text().splitlines()[0])["input"])
        assert data["parameters"]["function_tools"] and any(part["part_kind"] == "tool-return" for message in data["messages"] for part in message["parts"])
    elif backend == "codex":
        assert_scene(state, events, game_db)
        data = json.loads((home / "auth.json").read_text())
        assert data["tokens"]["refresh_token"] == "new-refresh"
        assert data["tokens"]["id_token"] == "kept-id"
        assert data["tokens"]["account_id"] == "acct"
        assert data["auth_mode"] == "chatgpt"
        assert data["OPENAI_API_KEY"] is None
        assert data["last_refresh"]
    else:
        assert state["game"]["failure"] is None and state["game"]["reported"] is None
        assert state["game"]["night"]["result"] == "translated"
    assert {path: stamp(path) for path in USER_FILES} == before
    assert not (home / "config.toml").exists()


@pytest.mark.parametrize(
    ("channel", "month_options"),
    [(("api", ""), None), (("grok", ""), None), (("codex", CODEX_MODEL), None),
     (("pi", f"{PI_MODEL}:high"),
      ["--month-backend", "pi", "--month-model", PI_MODEL, "--month-effort", "high"])]
    + [(("pi", PI_MODEL), flags) for flags in (
        [], ["--month-backend", ""], ["--month-model", "ignored"],
        ["--month-backend", "api", "--month-model", CHAT_MODEL, "--month-base-url", ""],
        ["--month-backend", "pi", "--month-model", "rejected-model", "--month-effort", "high"],
    )],
)
def test_cli_channel_reaches_its_host(
    game_db: Path, monkeypatch, capsys, channel: tuple[str, str], month_options
) -> None:
    tmp_path = game_db.parent
    monkeypatch.setenv("GROK_HOME", str(tmp_path / "grok-home"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    home = tmp_path / "codex"
    auth_file(home / "auth.json", expired=False)
    monkeypatch.setenv("CODEX_HOME", str(home))
    calls = install_process(monkeypatch)
    bodies: list[httpx2.Request] = []
    backend, name = channel
    install_codex(monkeypatch, partial(codex_response, requests=bodies, rejected=backend == "api"))
    actions = [{"action": "say", "words": "宣"}]
    if month_options is not None:
        actions += [{"action": action} for action in ("dismiss", "drain", "month", "drain")]
    monkeypatch.setattr("sys.stdin", io.StringIO("\n".join(json.dumps(action) for action in actions)))
    argv = ["audience", "--db", str(game_db), "--backend", backend, "--model", name,
            "--effort", "medium", *(month_options or [])]
    main(argv)
    state = json.loads(capsys.readouterr().out.splitlines()[-1])
    if state["petitions"]:
        actions = [{"action": "choose", "petition": p["id"], "option": 0} for p in state["petitions"]]
        monkeypatch.setattr("sys.stdin", io.StringIO("\n".join(json.dumps(a) for a in [*actions, {"action": "drain"}])))
        main(argv)
        state = json.loads(capsys.readouterr().out.splitlines()[-1])
    if backend == "api":
        assert json.loads(bodies[0].content)["model"] == "" and bodies[0].url.path.endswith("/responses")
        failed = json.loads(game_db.with_suffix(".calls.jsonl").read_text())
        assert failed["input"] == bodies[0].content.decode() and failed["error"]
        assert state["month_error"]["type"] == "ModelRequestRejectedError"
        return
    if "rejected-model" in (month_options or []):
        assert state["date"]["month"] == 11
        assert state["month_error"]["type"] == "ModelAPIError"
        assert set(state["month_error"]) == {"type", "message", "log"}
    else:
        assert state["date"]["month"] == (10 if month_options is None else 11)
        assert state["month_error"] is None
    for args, info in calls:
        if info["agent"] not in {"scene", "NightDeclaration"}:
            assert args[0] == backend
            assert args[args.index("--reasoning-effort" if backend == "grok" else "--thinking") + 1] == (
                "high" if "--month-effort" in (month_options or []) else "medium"
            )
    if backend == "codex":
        assert json.loads(bodies[0].content)["model"] == CODEX_MODEL
        assert all(json.loads(request.content)["reasoning"]["effort"] == "medium" for request in bodies)
        assert not [args for args, _kwargs in calls if args and args[0] == "codex"]
        return
    model_calls = [args for args, info in calls if args[0] == backend and info["agent"] == "scene"]
    assert model_calls
    if name:
        assert model_calls[0][model_calls[0].index("--model") + 1] == name
    else:
        assert "--model" not in model_calls[0]


def test_codex_settings_require_a_model(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path)) as client:
        client.post(
            "/actions", json={"action": "settings", "settings": {"backend": "codex", "model": "   "}}
        ).raise_for_status()
    with TestClient(create_app(tmp_path)) as client:
        assert client.get("/state").json()["missing_settings"] == ["model"]
        assert client.post("/actions", json={"action": "new"}).status_code == 409


def play_month(client):
    client.post("/actions", json={"action": "month"}).raise_for_status()
    return rule_all(client)


def rule_all(client):
    choose_all(client)
    client.portal.call(client.app.state.web.game.drain)
    return client.get("/state").json()


FAILED_CALLS = Counter({"work": 1})
MONTH_CALLS = FAILED_CALLS + Counter({"rumour": 1, "matters": 1, "petition": 1, "world": 1})


@pytest.mark.parametrize(("channel", "game_db", "expected_calls"), [
    (("pi", None), "opening_db", MONTH_CALLS + Counter({"scene": 1, "NightDeclaration": 1})),
    (("codex", None), "opening_db", MONTH_CALLS), (("claude-cli", None), "opening_db", MONTH_CALLS), (("api", None), "opening_db", MONTH_CALLS),
    # Every stream drops after the provider's completed answer: same month, nothing asked again.
    (("codex", "after"), "opening_db", MONTH_CALLS),
    # The stream drops before the provider completed: a connection failure, no half answer, nothing asked again.
    (("codex", "before"), "opening_db", FAILED_CALLS),
    # The provider ended the answer as cut short, then the stream drops: the same failure.
    (("codex", "length"), "opening_db", FAILED_CALLS),
    (("pi", None), "secret_night", MONTH_CALLS + Counter({"work": 1, "secret_report": 1, "deliberation": 1})),
    (("pi", None), "backed_night", MONTH_CALLS + Counter({"NightDeclaration": 1, "deliberation": 1, "work": 1})),
], indirect=["game_db"])
def test_subscription_month_completes(monkeypatch, caplog, channel, game_db: Path, expected_calls) -> None:
    backend, drop = channel
    tmp_path = game_db.parent
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    calls = install_process(monkeypatch)
    if expected_calls["deliberation"]:
        monkeypatch.setitem(REPLIES, "NightDeclaration", json.loads(
            (RECORDED / "night_endorsed.json").read_text()
        )["replies"][0])
    bodies = []
    if backend != "pi":
        home = tmp_path / "codex"
        auth_file(home / "auth.json", expired=False)
        monkeypatch.setenv("CODEX_HOME", str(home))

        respond = partial(codex_response, requests=bodies)
        install_codex(monkeypatch, partial(tail_broken, respond, drop, set()) if drop else respond)
    app = create_app(game_db.parent)
    with TestClient(app) as client:
        settings = {
            "backend": "pi", "model": PI_MODEL, "effort": "medium",
            "month_model": {"backend": backend, "model": {"api": CHAT_MODEL, "codex": CODEX_MODEL}.get(backend, PI_MODEL),
                            "effort": "high", "base_url": "https://month.example.test/v1", "api_key": "month-key"},
        }
        waiting = expected_calls["deliberation"]  # A dismissed night is already being translated.
        open_game(client, settings if waiting else {"backend": "grok", "model": "stale-model"}, game_db)
        if not waiting:
            client.portal.call(app.state.web.game.drain)
            assert not calls
        client.post("/actions", json={"action": "settings", "settings": settings}).raise_for_status()
        if expected_calls["scene"]:
            client.post("/actions", json={"action": "open"}).raise_for_status()
            client.post("/actions", json={"action": "say", "words": "宣王承恩"}).raise_for_status()
        if backend == "pi":
            client.post("/actions", json={"action": "dismiss"}).raise_for_status()
            client.portal.call(app.state.web.game.drain)
        state = play_month(client)
    failure = state["game"]["failure"]
    assert (failure and (failure["action"], failure["payload"]["type"]), state["game"]["date"]["month"]) == (
        None if drop in {None, "after"} else ("month", "ModelConnectionError"), 11,
    )
    # A channel saved without an interface gets the official default.
    assert state["settings"]["month_model"] == {"interface": "responses", **settings["month_model"]}
    assert bool(bodies) == (backend != "pi")
    for request in bodies:
        body = json.loads(request.content)
        assert body["model"] == settings["month_model"]["model"]
        # The API month channel leaves the interface out: the official default applies.
        assert request.url.path.endswith("/responses") and body["reasoning"]["effort"] == "high"
        assert backend != "api" or (
            request.url.host == "month.example.test"
            and request.headers["authorization"] == "Bearer month-key"
        )
    for args, info in calls:
        if info["agent"] in {"scene", "NightDeclaration"}:
            assert args[0] == "pi" and args[args.index("--thinking") + 1] == "medium"
        else:
            assert args[0] == backend and args[args.index("--thinking") + 1] == "high"
    # Whatever the channel, a model is told the shape of its answer, in Chinese rather than escape codes.
    told = [(request.extensions["run"][0], json.dumps(json.loads(request.content)["input"], ensure_ascii=False)) for request in bodies]
    told += [(info["agent"], " ".join(args)) for args, info in calls]
    assert not [agent for agent, text in told if "\\u" in text]
    assert not [agent for agent, text in told if agent not in {"scene", "work", "rumour", "secret_report"} and "properties" not in text]
    # A completed answer is never asked for again: no request of a run repeats an earlier one.
    assert len({(request.extensions["run"], request.content) for request in bodies}) == len(bodies)
    # Only a drop after completion is logged as one; the player sees neither it nor a retry.
    assert any(isinstance(arg, httpx2.ReadError) for record in caplog.records for arg in record.args or ()) == (drop == "after")
    # Process hosts spawn once per call; over HTTP every request of one agent run shares its run_id.
    assert Counter(info["agent"] for _, info in calls) + Counter(
        agent for agent, _ in {request.extensions["run"] for request in bodies}
    ) == expected_calls


@pytest.mark.parametrize("optional", [
    {}, {"month_model": ""},
    {"month_model": {"model": PI_MODEL}},
    {"month_model": {"backend": "api", "model": CHAT_MODEL, "base_url": ""}},
])
def test_optional_channel_falls_back_and_configure_reopens(game_db, monkeypatch, optional):
    calls = install_process(monkeypatch)
    settings = {"backend": "pi", "model": PI_MODEL, "effort": "medium", **optional}
    (game_db.parent / "settings.json").write_text(json.dumps(settings))
    app = create_app(game_db.parent)
    with TestClient(app) as client:
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        if not optional:
            for action in ({"action": "open"}, {"action": "say", "words": "宣王承恩"}, {"action": "dismiss"}):
                client.post("/actions", json=action).raise_for_status()
            client.portal.call(app.state.web.game.drain)
        assert play_month(client)["game"]["date"]["month"] == 11
        assert calls
        for args, _ in calls:
            assert args[0] == "pi"
            assert args[args.index("--model") + 1] == PI_MODEL
            assert args[args.index("--thinking") + 1] == "medium"
        if not optional:
            calls.clear()
            settings["month_model"] = {"backend": "pi", "model": PI_MODEL, "effort": "high"}
            client.post("/actions", json={"action": "settings", "settings": settings}).raise_for_status()
            state = play_month(client)
            assert state["game"]["failure"] is None
            assert state["game"]["date"]["month"] == 12
            assert calls
            for args, _ in calls:
                assert args[args.index("--thinking") + 1] == "high"


@pytest.mark.parametrize(("failure", "reopen"), [(500, False), ("timeout", True)])
def test_background_call_keeps_its_model_across_tools_validation_and_retry(game_db, monkeypatch, clock, failure, reopen):
    app = create_app(game_db.parent)
    other = game_db.with_name("other.sqlite")
    if reopen:
        copyfile(game_db, other)
    events = asyncio.Queue()
    models = []
    tools = []

    async def exchange(request):
        body = json.loads(request.content)
        name = current_run.get().ctx.agent.name
        if name == "NightDeclaration":
            models.append(body["model"])
            assert body["reasoning_effort"] == "low"
            tools.extend(json.loads(m["content"]) for m in body["messages"] if m["role"] == "tool")
            if len(models) == 1:
                async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app), base_url="http://test") as http:
                    if reopen:
                        (await http.post("/actions", json={"action": "menu"})).raise_for_status()
                    # Each channel keeps its own interface.
                    response = await http.post("/actions", json={"action": "settings", "settings": {
                        "backend": "api", "interface": "chat", "model": "new-model", "effort": "high",
                        "month_model": {"backend": "api", "interface": "responses", "model": "new-month-model",
                                        "effort": "medium", "base_url": "https://month.example.test/v1"},
                    }})
                    assert response.status_code == 204
                    if reopen:
                        (await http.post("/actions", json={"action": "load", "save": game_db.name})).raise_for_status()
            if len(models) == 3:
                if failure == "timeout":
                    raise httpx2.ReadTimeout("recorded timeout", request=request)
                return httpx2.Response(500, headers={"Retry-After": "1"}, json={"error": {"message": "recorded failure"}})
            with monkeypatch.context() as patch:
                if len(models) == 2:
                    patch.setitem(REPLIES, name, INVALID_NIGHT["reply"])
                return codex_response(request, read_args={"kind": "person", "key": "王承恩"})
        assert body["model"] == ("new-model" if name == "scene" else "new-month-model")
        assert (body["reasoning_effort"] if name == "scene" else body["reasoning"]["effort"]) == (
            "high" if name == "scene" else "medium")
        assert request.url.path.endswith("/chat/completions" if name == "scene" else "/responses")
        if name == "world":
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app), base_url="http://test") as http:
                (await http.post("/actions", json={"action": "menu"})).raise_for_status()
                assert (await http.get("/state")).json()["game"] is None
                state_updates(events)  # From here the stream shows only the game opened next.
                target = other if reopen else game_db
                (await http.post("/actions", json={"action": "load", "save": target.name})).raise_for_status()
        return codex_response(request)

    install_codex(monkeypatch, exchange)
    with TestClient(app) as client:
        app.state.web.listeners.add(events)
        open_game(client, {"backend": "api", "interface": "chat", "model": "old-model", "effort": "low"}, game_db)
        client.post("/actions", json={"action": "open"}).raise_for_status()
        game = app.state.web.game
        client.post("/actions", json={"action": "dismiss"}).raise_for_status()
        client.portal.call(game.drain)
        assert client.get("/state").json()["game"]["failure"] is None
        completed = state_updates(events)[-1]
        assert (completed["save"], completed["game"]["night"]["result"], completed["game"]["running"],
                completed["game"]["failure"]) == (game_db.name, "translated", False, None)
        # Tool call, validation, failed follow-up, then only that follow-up again.
        assert models == ["old-model"] * 4
        assert tools and all(t["entities"][0]["key"] == "王承恩" for t in tools)
        (delay,) = clock
        assert delay == 1 if failure == 500 else 2.5 <= delay <= 5
        state = play_month(client)
        updates = state_updates(events)
        assert updates
        if reopen:
            assert (state["save"], state["game"]["date"]["month"]) == (other.name, 10)
            assert all(update["save"] == other.name and update["game"]["night"] is None
                       and update["game"]["date"]["month"] == 10 for update in updates)
            client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
            state = rule_all(client)
        else:
            latest = updates[-1]
            assert (latest["save"], latest["game"]["date"]["month"], latest["game"]["running"]) == (game_db.name, 11, False)
        assert (state["game"]["failure"], state["game"]["date"]["month"]) == (None, 11)
        client.post("/actions", json={"action": "open"}).raise_for_status()
        client.post("/actions", json={"action": "say", "words": "宣王承恩"}).raise_for_status()
        assert client.get("/state").json()["game"]["failure"] is None


def test_codex_forwards_a_ledger_sized_tool_result(tmp_path: Path, monkeypatch, game_db: Path) -> None:
    home = tmp_path / "codex"
    auth_file(home / "auth.json", expired=False)
    monkeypatch.setenv("CODEX_HOME", str(home))
    planted = {
        "samples": [None, True, False, [], {}, *range(2500)], "body": '汉\\"\n𠮷' * 1200,
        "axis": {"field": "loyalty", **{str(index): index for index in range(1200)}, "value": 90, "loyalty": 90,
                 "nested": {"ability": 90}},
    }
    exchange = {}
    offices = [row["name"] for row in json.loads((Path(__file__).parents[1] / "content/official_titles.json").read_text())["offices"][:24]]

    install_codex(
        monkeypatch,
        lambda request: codex_response(request, exchange, read_args={"kind": "incumbency", "key": offices}),
    )
    app = create_app(game_db.parent)
    with TestClient(app) as client:
        open_game(client, {"backend": "codex", "model": CODEX_MODEL}, game_db)
        court = app.state.web.game.court
        appointment = next(row for row in court.read.entities("audit", kind="incumbency") if row.data["office"] == "户部尚书")
        court.record(appointment.id, [("note", planted)])
        client.post("/actions", json={"action": "month"}).raise_for_status()
        state = client.get("/state").json()
    assert state["game"]["failure"] is None
    root = next(iter(exchange["queries"]))
    material = record_results(exchange["queries"], exchange["returned"], dict.fromkeys(exchange["queries"], root))[root]
    assert [item["office"] for office in material["offices"] for item in office["appointments"]] == offices
    assert [fact["detail"] for fact in material["facts"] if fact["kind"] == "note"] == [
        {**planted, "axis": {**planted["axis"], "value": "可托腹心", "loyalty": "可托腹心", "nested": {"ability": "足任大事"}}},
    ]


def test_pi_empty_assistant_is_not_a_transport_failure(
    game_db: Path, monkeypatch
) -> None:
    calls = install_process(monkeypatch, mode="empty")
    app = create_app(game_db.parent)
    with TestClient(app) as client:
        open_game(client, {"backend": "pi", "model": ""}, game_db)
        client.post("/actions", json={"action": "open"}).raise_for_status()
        client.post("/actions", json={"action": "say", "words": "无"}).raise_for_status()
        state = client.get("/state").json()
    assert [info["agent"] for _, info in calls].count("scene") == 2
    assert state["game"]["night"]["turns"] == []
    assert state["game"]["failure"]["status"] == "failed"


@pytest.mark.parametrize(("backend", "mode"), [("grok", "exit"), ("grok", "missing"), ("pi", "error")])
def test_process_failure_stops_month(tmp_path: Path, monkeypatch, backend: str, mode: str, game_db: Path) -> None:
    monkeypatch.setenv("GROK_HOME", str(tmp_path / "grok-home"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    install_process(monkeypatch)
    app = create_app(game_db.parent)
    with TestClient(app) as client:
        open_game(client, {"backend": "pi", "model": PI_MODEL, "effort": "medium",
                           "month_model": {"backend": backend, "model": "unknown-native", "effort": "native-unknown"}}, game_db)
        for action in ({"action": "open"}, {"action": "say", "words": "宣王承恩"}, {"action": "dismiss"}) if mode == "exit" else ():
            client.post("/actions", json=action).raise_for_status()
        client.portal.call(app.state.web.game.drain)
        assert client.get("/state").json()["game"]["failure"] is None
        calls = install_process(monkeypatch, mode=mode)
        client.post("/actions", json={"action": "month"}).raise_for_status()
        state = client.get("/state").json()
    assert calls
    # Verify every CLI call carries the expected native model, effort and fresh session flags.
    for args, _ in calls:
        assert args[0] == backend
        assert args[args.index("--model") + 1] == "unknown-native"
        assert "--session-id" in args
        assert "--resume" not in args
        flag = {"grok": "--reasoning-effort", "pi": "--thinking"}[backend]
        assert args[args.index(flag) + 1] == "native-unknown"
    failure = state["game"]["failure"]
    assert {"type", "message", "log"} <= failure["payload"].keys()
    assert Path(failure["payload"]["log"]).is_file()
    # The month opened at the press; what is still to come of it is what failed.
    assert state["game"]["date"]["month"] == 11
    assert failure["status"] == "failed"
    assert failure["action"] == "month"
    assert failure["payload"]["type"] == (
        "FileNotFoundError" if mode == "missing" else "ModelAPIError"
    )


@pytest.mark.parametrize("problem", ["missing", "rejected", "uninstalled"])
def test_codex_credential_failure_stops_month(tmp_path: Path, monkeypatch, problem: str, game_db: Path) -> None:
    before = stamp(Path.home() / ".codex" / "config.toml")
    home = tmp_path / "codex"
    monkeypatch.setenv("CODEX_HOME", str(home))
    if problem == "rejected":
        auth_file(home / "auth.json", expired=True)
        original = (home / "auth.json").read_bytes()

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "auth.openai.com":
            return httpx2.Response(
                400, json={"error": "invalid_grant", "error_description": "REFRESH-REJECTED"}
            )
        return httpx2.Response(401, json={"error": {"message": "expired"}})

    install_codex(monkeypatch, handler)
    absent = ModelHTTPError(500, "default", {"type": "error", "error": {"type": "api_error", "message": "Claude Code not found"}})
    monkeypatch.setattr(ClaudeAgentModel, "request_stream", Mock(side_effect=absent))
    with TestClient(create_app(game_db.parent)) as client:
        open_game(client, {"backend": "claude-cli" if problem == "uninstalled" else "codex", "model": CODEX_MODEL}, game_db)
        client.post("/actions", json={"action": "month"}).raise_for_status()
        state = client.get("/state").json()
    failure = state["game"]["failure"]
    assert state["game"]["date"]["month"] == 11
    assert failure["status"] == "failed"
    assert failure["payload"]["type"] == {"missing": "UserError", "rejected": "CredentialsRefreshError"}.get(problem, "ModelHTTPError")
    assert (failure["payload"]["message"] == "Claude Code not found") == (problem == "uninstalled")
    assert not (home / "config.toml").exists()
    assert stamp(Path.home() / ".codex" / "config.toml") == before
    if problem == "rejected":
        assert (home / "auth.json").read_bytes() == original
