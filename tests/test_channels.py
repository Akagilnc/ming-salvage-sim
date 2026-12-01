"""Subscription channels from the HTTP entry. Stand-ins sit at the process or HTTP boundary."""

import asyncio
import base64
import gzip
import io
import json
import os
import time
import tomllib
from pathlib import Path
from functools import partial
from shutil import copyfile
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx2
import pytest
from mcp import Client
from openai.types.responses import (
    Response as OpenAIResponse,
    ResponseCompletedEvent,
    ResponseCreatedEvent,
    ResponseFunctionToolCall,
    ResponseOutputItemDoneEvent,
)
from pydantic_ai._run_context import get_current_run_context
from pydantic_ai.providers.openai_codex import OpenAICodexProvider
from pydantic_ai.providers.openai import OpenAIProvider
from starlette.testclient import TestClient

from ming.__main__ import main
from ming.middle import codex_auth
from ming.middle.cli_model import GROK_OFF
from ming.middle.opening import opening_template
from ming.web import create_app
from tests.conftest import INVALID_NIGHT, RECORDED, RECORDED_REPLIES
from tests.test_web import state_updates
from tests.test_court import record_objects, record_results

CODEX_MODEL = "gpt-6.1-sol"
PI_MODEL = f"openai-codex/{CODEX_MODEL}"
REPLIES = RECORDED_REPLIES | {
    "scene": "殿上有人",
    "NightDeclaration": (RECORDED / "night_empty.txt").read_text(),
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
    if args[0] == "claude":
        config = json.loads(args[args.index("--mcp-config") + 1])
        return config["mcpServers"].get("court", {}).get("url")
    if args[0] == "grok":
        config = cwd / ".grok" / "config.toml"
        if not config.is_file():
            return None
        servers = tomllib.loads(config.read_text(encoding="utf-8")).get("mcp_servers", {})
        return servers.get("court", {}).get("url")
    listed = cwd / ".pi" / "mcp.json"
    if not listed.is_file():
        return None
    servers = json.loads(listed.read_text())["mcpServers"]
    return next(iter(servers.values()))["url"]


def mark_trusted(slot: Path) -> None:
    store = Path(os.environ["GROK_HOME"]) / "trusted_folders.toml"
    store.parent.mkdir(parents=True, exist_ok=True)
    existing = store.read_text() if store.is_file() else ""
    key = json.dumps(str(slot))
    if key in existing:
        return
    if "[folders]" not in existing:
        existing = "[folders]\n" + existing
    store.write_text(existing + f"{key} = {{ trusted = true }}\n")


def recorded_stream(binary: str, name: str) -> bytes:
    # Both are free-text streams; replay the native scene envelope for narration.
    sample = "scene" if name == "narration" else name
    format_ = "sse" if binary == "codex" else "jsonl"
    return gzip.decompress((RECORDED / "channels" / binary / f"{sample}.{format_}.gz").read_bytes())


def host_lines(binary: str, chunks: list[str], *, mode: str = "ok") -> list[bytes]:
    if (binary in {"grok", "pi"} and mode == "ok") or (binary == "pi" and mode == "empty"):
        return [recorded_stream(binary, get_current_run_context().agent.name if mode == "ok" else "empty")]
    error = "down" if mode == "error" else None
    events: list[dict[str, object]]
    if binary == "claude":
        events = [
            {"type": "stream_event", "event": {
                "type": "content_block_delta",
                "delta": {"type": "text_delta", "text": chunk},
            }}
            for chunk in chunks
        ]
        events.append({"type": "result", "is_error": bool(error)})
    else:
        # Semantic host errors still await a native recording.
        events = [
            {"type": "message_end", "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": ""}],
                "stopReason": "error",
                "errorMessage": error,
            }},
            {"type": "agent_settled", "aborted": False},
        ]
    return [json.dumps(item).encode() + b"\n" for item in events]


def finished(output: asyncio.StreamReader, code: int = 0) -> SimpleNamespace:
    return SimpleNamespace(
        stdout=output,
        returncode=code,
        communicate=AsyncMock(return_value=(b"", b"")),
        terminate=lambda: None,
    )


async def chunks_for(url: str | None) -> list[str]:
    if url is not None:
        async with Client(url) as client:
            listed = await client.list_tools()
            names = [tool.name for tool in listed.tools]
            if "set_hall" in names:
                await client.call_tool("set_hall", {"add": ["王承恩"], "remove": []})
            if "read_records" in names:
                await client.call_tool("read_records", {})
    text = REPLIES[get_current_run_context().agent.name]
    return [text[: len(text) // 2], text[len(text) // 2 :]]


def install_process(monkeypatch, *, mode: str = "ok", exit_agent: str | None = None, after_month: Event | None = None):
    calls: list[tuple[tuple[str, ...], dict[str, object]]] = []

    async def spawn(*args: str, **kwargs: object) -> SimpleNamespace:
        agent = None if "--trust" in args else get_current_run_context().agent.name
        calls.append((args, {**kwargs, "agent": agent}))
        if args[0] == "grok" and "--trust" in args:
            mark_trusted(Path(args[args.index("--cwd") + 1]))
            return finished(asyncio.StreamReader())
        if mode == "missing":
            raise FileNotFoundError(2, "No such file or directory", args[0])
        if mode == "retry" and agent == "NightDeclaration":
            translations = [info for _, info in calls if info["agent"] == "NightDeclaration"]
            translations[-1]["prompt"] = kwargs["stdin"].read()
            kwargs["stdin"].seek(0)
            if len(translations) == 2:
                raise TimeoutError("transport timeout")
        output = asyncio.StreamReader(limit=kwargs["limit"])
        if mode == "exit" or agent == exit_agent or (
            "--model" in args and args[args.index("--model") + 1] == "rejected-model"
        ):
            output.feed_eof()
            return finished(output, 1)
        if agent == "narration" and after_month is not None:
            assert await asyncio.to_thread(after_month.wait, 10)
        url = mcp_url(args, kwargs)
        chunks = await chunks_for(url) if mode in {"ok", "retry"} else []
        if mode == "retry" and agent == "NightDeclaration" and len(translations) == 1:
            chunks = [INVALID_NIGHT["reply"]]
        for line in host_lines(args[0], chunks, mode="ok" if mode == "retry" else mode):
            output.feed_data(line)
        output.feed_eof()
        if args[0] == "grok" and mode == "ok":
            kwargs["stderr"].write(b"warning: plugin slow\n")
        return finished(output)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    return calls


def codex_stream(name: str) -> httpx2.Response:
    body = recorded_stream("codex", name)
    return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=body)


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
    if requests is not None:
        requests.append(request)
    if rejected:
        return httpx2.Response(400, json={"error": {"message": "unsupported effort"}})
    body = json.loads(request.content)
    name = get_current_run_context().agent.name
    if request.url.path.endswith("/chat/completions"):
        reply = REPLIES[name]
        completion = {
            "id": "chatcmpl-recorded", "object": "chat.completion", "created": 1,
            "model": CODEX_MODEL,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": reply},
                         "finish_reason": "stop"}],
        }
        if read_args is not None and not any(m["role"] == "tool" for m in body["messages"]):
            completion["choices"] = [{"index": 0, "finish_reason": "tool_calls", "message": {
                "role": "assistant", "tool_calls": [{"id": "call_ledger", "type": "function",
                    "function": {"name": "read_records", "arguments": json.dumps(read_args)}}],
            }}]
        if body.get("stream"):
            completion["object"] = "chat.completion.chunk"
            completion["choices"] = [{"index": 0, "delta": {"role": "assistant", "content": reply},
                                       "finish_reason": "stop"}]
            response = httpx2.Response(200, headers={"content-type": "text/event-stream"},
                                       content=f"data: {json.dumps(completion)}\n\ndata: [DONE]\n\n".encode())
        else:
            response = httpx2.Response(200, json=completion)
        return response
    called = any(
        isinstance(item, dict) and item.get("type") == "function_call"
        for item in body.get("input") or []
    )
    records = [item for item in body.get("input") or []
               if isinstance(item, dict) and item.get("type") == "function_call_output" and isinstance(item.get("output"), str)]
    next_args = read_args if not called else None
    if exchange is not None and name == "simulation":
        assert all(len(item["output"].encode("utf-8")) <= 20_000 for item in records)
        exchange["returned"], objects = record_objects(item["output"] for item in records)
        exchange["returned"] = dict(zip((item["call_id"] for item in records), exchange["returned"], strict=True))
        exchange["queries"] = {item["call_id"]: json.loads(item["arguments"]) for item in body.get("input") or []
                               if isinstance(item, dict) and item.get("type") == "function_call"}
        calls = list(exchange["queries"].values())
        asked = [call.get("scope", {}).get("read") for call in calls]
        references = [value["read"] for value in objects if "read" in value]
        after = next(reversed(exchange["returned"].values())).get("next") if records else None
        if after is not None:
            next_args = {**calls[-1], "scope": {**calls[-1].get("scope", {}), "after": after}}
        elif reference := next((reference for reference in references if reference not in asked), None):
            next_args = {**read_args, "scope": {"read": reference}}
    if name == "simulation" and next_args is not None:
        # Schema-only boundary input: keep native recordings unchanged and
        # use SDK events for the keyed query required by #1970.
        call = ResponseFunctionToolCall(
            type="function_call", id=f"fc_ledger_{len(records)}", call_id=f"call_ledger_{len(records)}",
            name="read_records", arguments=json.dumps(next_args), status="completed",
        )
        response = OpenAIResponse(
            id="resp_ledger", created_at=1792748281, model=CODEX_MODEL,
            object="response", output=[call], status="completed",
            parallel_tool_calls=True, tool_choice="auto", tools=[],
        )
        events = [
            ResponseCreatedEvent(type="response.created", sequence_number=0, response=response.model_copy(update={"status": "in_progress", "output": []})),
            ResponseOutputItemDoneEvent(type="response.output_item.done", sequence_number=1, output_index=0, item=call),
            ResponseCompletedEvent(type="response.completed", sequence_number=2, response=response),
        ]
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"},
            content="".join(f"event: {event.type}\ndata: {event.model_dump_json()}\n\n" for event in events),
        )
    if name in {"scene", "simulation"} and not called:
        return codex_stream("scene-tool" if name == "scene" else "read-records")
    return codex_stream(name)


def install_codex(monkeypatch, handler, provider=OpenAICodexProvider):
    codex_auth._PROVIDERS.clear()
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    real = provider.__init__

    def init(self, *args, **kwargs):
        kwargs["http_client"] = client
        real(self, *args, **kwargs)

    monkeypatch.setattr(provider, "__init__", init)


def open_game(client: TestClient, settings: dict[str, object], game_db: Path | None) -> None:
    client.post("/actions", json={"action": "settings", "settings": settings}).raise_for_status()
    client.post("/actions", json={"action": "load", "save": game_db.name}
                if game_db else {"action": "new"}).raise_for_status()


def assert_scene(state: dict[str, object], events: asyncio.Queue) -> None:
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


@pytest.mark.parametrize(
    ("channel", "mode"),
    [(("claude-cli", "", ""), "ok"), (("claude-cli", "sonnet", "native-unknown"), "ok"),
     (("grok", "", ""), "ok"), (("grok", "grok-4.7", "medium"), "ok"),
     (("pi", "", ""), "ok"), (("pi", f"{PI_MODEL}:high", "native-unknown"), "ok"),
     (("claude-cli", "", ""), "retry"),
     (("claude-cli", "", ""), "exit"), (("claude-cli", "", ""), "error"),
     (("grok", "", ""), "exit")],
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
    model_calls = [args for args, _kwargs in calls if "--trust" not in args]
    assert model_calls
    for args in model_calls:
        assert args[0] == ("claude" if backend == "claude-cli" else backend)
        if model:
            assert args[args.index("--model") + 1] == model
        else:
            assert "--model" not in args
        flag = {"claude-cli": "--effort", "grok": "--reasoning-effort", "pi": "--thinking"}[backend]
        if effort:
            assert args[args.index(flag) + 1] == effort
        else:
            assert flag not in args
    args = next(args for args, kwargs in calls if kwargs["agent"] == "scene")
    assert args[args.index("--session-id" if backend == "pi" else "--resume") + 1] == state["game"]["night"]["id"]
    if mode in {"exit", "error"}:
        assert len(model_calls) == 1
        assert "--session-id" not in args
        assert state["game"]["night"]["turns"] == []
        assert state["game"]["failure"]["status"] == "failed"
        assert state["game"]["failure"]["action"] == "say"
        assert state["game"]["failure"]["payload"]["type"] == "ModelAPIError"
        assert Path(state["game"]["failure"]["payload"]["log"]).is_file()
        return
    assert_scene(state, events)
    translation_args = next(args for args, kwargs in calls if kwargs["agent"] == "NightDeclaration")
    assert "--session-id" in translation_args
    assert "--resume" not in translation_args
    assert translation_args[translation_args.index("--session-id") + 1] != state["game"]["night"]["id"]
    if mode == "retry":
        translations = [(args, info) for args, info in calls if info["agent"] == "NightDeclaration"]
        assert len(translations) == 3
        assert clock == [5]
        assert all(args[args.index("--resume") + 1] == translation_args[translation_args.index("--session-id") + 1]
                   for args, _ in translations[1:])
        assert translations[0][1]["prompt"] == translations[2][1]["prompt"]
    if backend == "grok":
        args, kwargs = next((args, kwargs) for args, kwargs in calls if "--trust" not in args)
        assert args[args.index("--tools") + 1] == "search_tool,use_tool"
        assert Path(args[args.index("--prompt-file") + 1]).suffix != ".json"
        assert "--verbatim" in args
        assert "--always-approve" in args and "--no-subagents" in args
        assert "--json-schema" not in args
        args = model_calls[-1]
        assert "decree_events" in json.loads(args[args.index("--json-schema") + 1])["properties"]
        env = kwargs["env"]
        assert isinstance(env, dict)
        assert all(env[key] == "0" for key in GROK_OFF)
    elif backend == "pi":
        args = model_calls[0]
        assert "--approve" in args and "--no-mcp" not in args
        assert args[args.index("--tools") + 1] == "mcp__court__*"
        assert "-e" in args and args[args.index("-e") + 1] == "builtin:mcp"


@pytest.mark.parametrize("channel", [
    ("codex", ""), ("codex", "native-unknown"),
    ("api", ""), ("api", "native-unknown"),
])
def test_codex_scene_lands_and_streams(tmp_path: Path, monkeypatch, game_db: Path, channel) -> None:
    before = {path: stamp(path) for path in USER_FILES}
    home = tmp_path / "codex"
    auth_file(home / "auth.json", expired=channel == ("codex", ""))
    monkeypatch.setenv("CODEX_HOME", str(home))
    bodies = []

    install_codex(monkeypatch, partial(codex_response, requests=bodies,
                                      rejected=channel[1] == "native-unknown"),
                  OpenAICodexProvider if channel[0] == "codex" else OpenAIProvider)
    app = create_app(game_db.parent)
    events = asyncio.Queue()
    app.state.web.listeners.add(events)
    with TestClient(app) as client:
        open_game(client, {"backend": channel[0], "model": CODEX_MODEL, "effort": channel[1],
                           "base_url": "https://api.example.test/v1", "api_key": "test-key"}, game_db)
        client.post("/actions", json={"action": "open"}).raise_for_status()
        client.post("/actions", json={"action": "say", "words": "宣王承恩"}).raise_for_status()
        client.post("/actions", json={"action": "dismiss"}).raise_for_status()
        client.portal.call(app.state.web.game.drain)
        state = client.get("/state").json()
    assert bodies
    for request in bodies:
        body = json.loads(request.content)
        effort = body.get("reasoning", {}).get("effort") if channel[0] == "codex" else body.get("reasoning_effort")
        assert effort == (channel[1] or None)
    if channel[1] == "native-unknown":
        assert state["game"]["failure"]["payload"]["type"] == "ModelHTTPError"
    elif channel[0] == "codex":
        assert_scene(state, events)
        data = json.loads((home / "auth.json").read_text())
        assert data["tokens"]["refresh_token"] == "new-refresh"
        assert data["tokens"]["id_token"] == "kept-id"
        assert data["tokens"]["account_id"] == "acct"
        assert data["auth_mode"] == "chatgpt"
        assert data["OPENAI_API_KEY"] is None
        assert data["last_refresh"]
    else:
        assert state["game"]["failure"] is None
        assert state["game"]["night"]["result"] == "translated"
    assert {path: stamp(path) for path in USER_FILES} == before
    assert not (home / "config.toml").exists()


@pytest.mark.parametrize(
    ("channel", "month_options"),
    [(("grok", ""), None), (("codex", CODEX_MODEL), None),
     (("pi", f"{PI_MODEL}:high"),
      ["--month-backend", "pi", "--month-model", PI_MODEL, "--month-effort", "high"])]
    + [(("pi", PI_MODEL), flags) for flags in (
        [], ["--month-backend", ""], ["--month-model", "ignored"],
        ["--month-backend", "api", "--month-model", CODEX_MODEL, "--month-base-url", ""],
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
    install_codex(monkeypatch, partial(codex_response, requests=bodies))
    actions = [{"action": "say", "words": "宣"}]
    if month_options is not None:
        actions += [{"action": action} for action in ("dismiss", "drain", "month", "drain")]
    monkeypatch.setattr("sys.stdin", io.StringIO("\n".join(json.dumps(action) for action in actions)))
    backend, name = channel
    main(["audience", "--db", str(game_db), "--backend", backend, "--model", name,
          "--effort", "medium", *(month_options or [])])
    state = json.loads(capsys.readouterr().out.splitlines()[-1])
    if "rejected-model" in (month_options or []):
        assert state["date"]["month"] == 10
        assert state["month_error"]["type"] == "ModelAPIError"
        assert set(state["month_error"]) == {"type", "message", "log"}
    else:
        assert state["date"]["month"] == (10 if month_options is None else 11)
        assert state["month_error"] is None
    for args, info in calls:
        if "--trust" not in args and info["agent"] not in {"scene", "NightDeclaration"}:
            assert args[0] == "pi"
            assert args[args.index("--thinking") + 1] == (
                "high" if "--month-effort" in month_options else "medium"
            )
    if backend == "codex":
        assert json.loads(bodies[0].content)["model"] == CODEX_MODEL
        assert all(json.loads(request.content)["reasoning"]["effort"] == "medium" for request in bodies)
        assert not [args for args, _kwargs in calls if args and args[0] == "codex"]
        return
    model_calls = [args for args, _kwargs in calls if args[0] == backend and "--trust" not in args]
    assert model_calls
    if name:
        assert model_calls[0][model_calls[0].index("--model") + 1] == name
    else:
        assert "--model" not in model_calls[0]


def test_codex_settings_require_a_model(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path)) as client:
        response = client.post(
            "/actions", json={"action": "settings", "settings": {"backend": "codex"}}
        )
    assert response.status_code == 400


@pytest.mark.parametrize(("channel", "game_db", "expected_calls"), [
    (("grok", None), "opening_db", {"Declaration"}), (("pi", None), "opening_db", {"Declaration"}),
    (("codex", None), "opening_db", set()), (("api", None), "opening_db", set()),
    (("claude-cli", "narration"), "secret_night", {"secret_report", "Declaration", "narration"}),
    (("claude-cli", None), "backed_night", {"deliberation", "Declaration", "month_final"}),
], indirect=["game_db"])
def test_subscription_month_completes(monkeypatch, channel, game_db: Path, expected_calls, audit) -> None:
    backend, exit_agent = channel
    tmp_path = game_db.parent
    template = opening_template()
    monkeypatch.setenv("GROK_HOME", str(tmp_path / "grok-home"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    opening_template().parent.mkdir(parents=True, exist_ok=True)
    copyfile(template, opening_template())
    # The backed case pauses for a petition; other successful hosts hold the
    # narration response until the client has observed November.
    after_month = Event()
    calls = install_process(monkeypatch, exit_agent=exit_agent, after_month=after_month if backend != "claude-cli" else None)
    if "deliberation" in expected_calls:
        monkeypatch.setitem(REPLIES, "NightDeclaration", json.loads(
            (RECORDED / "night_endorsed.json").read_text()
        )["replies"][0])
        monkeypatch.setitem(REPLIES, "simulation", (RECORDED / "month_petition.txt").read_text())
    bodies = []
    if backend in {"api", "codex"}:
        home = tmp_path / "codex"
        auth_file(home / "auth.json", expired=False)
        monkeypatch.setenv("CODEX_HOME", str(home))

        async def respond(request):
            if get_current_run_context().agent.name == "narration":
                assert await asyncio.to_thread(after_month.wait, 10)
            return codex_response(request, requests=bodies)

        install_codex(monkeypatch, respond, OpenAIProvider if backend == "api" else OpenAICodexProvider)
    app = create_app(game_db.parent)
    with TestClient(app) as client:
        settings = {
            "backend": "claude-cli" if backend == "claude-cli" else "pi",
            "model": PI_MODEL, "effort": "medium",
            "month_model": {"backend": backend, "model": CODEX_MODEL if backend in {"api", "codex"} else PI_MODEL,
                            "effort": "high", "base_url": "https://month.example.test/v1", "api_key": "month-key"},
        }
        open_game(client, {"backend": "claude-cli", "model": "stale-model"}, None if backend == "pi" else game_db)
        client.post("/actions", json={"action": "settings", "settings": settings}).raise_for_status()
        if backend == "pi":
            client.post("/actions", json={"action": "open"}).raise_for_status()
            client.post("/actions", json={"action": "say", "words": "宣王承恩"}).raise_for_status()
        if backend in {"pi", "claude-cli"}:
            client.post("/actions", json={"action": "dismiss"}).raise_for_status()
            client.portal.call(app.state.web.game.drain)
        client.post("/actions", json={"action": "month"}).raise_for_status()
        state = client.get("/state").json()
        write_first = backend == "claude-cli" and not exit_agent
        if write_first:
            assert state["game"]["petitions"] and state["game"]["date"]["month"] == 10
            client.portal.call(app.state.web.game.drain)
        assert write_first or state["game"]["date"]["month"] == 11
        after_month.set()
        for petition in state["game"]["petitions"]:
            client.post("/actions", json={"action": "choose", "petition": petition["id"], "option": 0}).raise_for_status()
        client.portal.call(app.state.web.game.drain)
        state = client.get("/state").json()
        assert [(f["kind"], f["detail"]["date"]["month"]) for f in audit(game_db.parent / state["save"])["facts"]
                if f["kind"] in {"advanced", "narration"}] == ([("narration", 10)] if write_first else []) + [("advanced", 10)]
        if backend == "grok":
            client.post("/actions", json={"action": "month"}).raise_for_status()
            assert client.get("/state").json()["game"]["failure"] is None
    assert state["game"]["failure"] is None
    assert state["game"]["date"]["month"] == 11
    assert state["settings"]["month_model"] == settings["month_model"]
    assert bool(bodies) == (backend in {"api", "codex"})
    for request in bodies:
        body = json.loads(request.content)
        assert body["model"] == CODEX_MODEL
        assert (body["reasoning"]["effort"] if backend == "codex" else body["reasoning_effort"]) == "high"
        assert backend != "api" or (
            request.url.host == "month.example.test"
            and request.headers["authorization"] == "Bearer month-key"
        )
    for args, info in calls:
        if "--trust" in args:
            continue
        if info["agent"] in {"scene", "NightDeclaration"}:
            assert args[0] == ("claude" if backend == "claude-cli" else "pi")
            flag = "--effort" if backend == "claude-cli" else "--thinking"
            assert args[args.index(flag) + 1] == "medium"
        else:
            assert args[0] == ("claude" if backend == "claude-cli" else backend)
            flag = {"claude-cli": "--effort", "grok": "--reasoning-effort", "pi": "--thinking"}[backend]
            assert args[args.index(flag) + 1] == "high"
    assert {info["agent"] for _, info in calls} >= expected_calls
    trust = [args for args, _kwargs in calls if "--trust" in args]
    assert bool(trust) == (backend == "grok")
    assert len(trust) == len({args[args.index("--cwd") + 1] for args in trust})


@pytest.mark.parametrize("optional", [
    {}, {"month_model": ""},
    {"month_model": {"model": PI_MODEL}},
    {"month_model": {"backend": "api", "model": CODEX_MODEL, "base_url": ""}},
])
def test_optional_channel_falls_back_and_configure_reopens(game_db, monkeypatch, optional):
    calls = install_process(monkeypatch)
    settings = {"backend": "claude-cli", "model": "sonnet", "effort": "medium", **optional}
    (game_db.parent / "settings.json").write_text(json.dumps(settings))
    app = create_app(game_db.parent)
    with TestClient(app) as client:
        client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        if not optional:
            for action in ({"action": "open"}, {"action": "say", "words": "宣王承恩"}, {"action": "dismiss"}):
                client.post("/actions", json=action).raise_for_status()
            client.portal.call(app.state.web.game.drain)
        client.post("/actions", json={"action": "month"}).raise_for_status()
        assert client.get("/state").json()["game"]["date"]["month"] == 11
        assert calls
        for args, _ in calls:
            assert args[0] == "claude"
            assert args[args.index("--model") + 1] == "sonnet"
            assert args[args.index("--effort") + 1] == "medium"
        if not optional:
            calls.clear()
            settings["month_model"] = {"backend": "pi", "model": PI_MODEL, "effort": "high"}
            client.post("/actions", json={"action": "settings", "settings": settings}).raise_for_status()
            client.post("/actions", json={"action": "month"}).raise_for_status()
            state = client.get("/state").json()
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
        name = get_current_run_context().agent.name
        if name == "NightDeclaration":
            models.append(body["model"])
            assert body["reasoning_effort"] == "low"
            tools.extend(json.loads(m["content"]) for m in body["messages"] if m["role"] == "tool")
            if len(models) == 1:
                async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app), base_url="http://test") as http:
                    if reopen:
                        (await http.post("/actions", json={"action": "menu"})).raise_for_status()
                    response = await http.post("/actions", json={"action": "settings", "settings": {
                        "backend": "api", "model": "new-model", "effort": "high",
                        "month_model": {"backend": "api", "model": "new-month-model", "effort": "medium",
                                        "base_url": "https://month.example.test/v1"},
                    }})
                    assert response.status_code == 204
                    if reopen:
                        (await http.post("/actions", json={"action": "load", "save": game_db.name})).raise_for_status()
            if len(models) == 3:
                if failure == "timeout":
                    raise httpx2.ReadTimeout("recorded timeout", request=request)
                return httpx2.Response(500, json={"error": {"message": "recorded failure"}})
            with monkeypatch.context() as patch:
                if len(models) == 2:
                    patch.setitem(REPLIES, name, INVALID_NIGHT["reply"])
                return codex_response(request, read_args={"kind": "person", "key": "王承恩"})
        assert body["model"] == ("new-model" if name == "scene" else "new-month-model")
        assert body["reasoning_effort"] == ("high" if name == "scene" else "medium")
        if name == "Declaration":
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app), base_url="http://test") as http:
                (await http.post("/actions", json={"action": "menu"})).raise_for_status()
                assert (await http.get("/state")).json()["game"] is None
                state_updates(events)  # From here the stream shows only the game opened next.
                target = other if reopen else game_db
                (await http.post("/actions", json={"action": "load", "save": target.name})).raise_for_status()
        return codex_response(request)

    install_codex(monkeypatch, exchange, OpenAIProvider)
    with TestClient(app) as client:
        app.state.web.listeners.add(events)
        open_game(client, {"backend": "api", "model": "old-model", "effort": "low"}, game_db)
        client.post("/actions", json={"action": "open"}).raise_for_status()
        game = app.state.web.game
        client.post("/actions", json={"action": "dismiss"}).raise_for_status()
        client.portal.call(game.drain)
        assert client.get("/state").json()["game"]["failure"] is None
        completed = state_updates(events)[-1]
        assert (completed["save"], completed["game"]["night"]["result"], completed["game"]["running"],
                completed["game"]["failure"]) == (game_db.name, "translated", False, None)
        assert models == ["old-model"] * 5
        assert tools and all(t["entities"][0]["key"] == "王承恩" for t in tools)
        assert clock == [5]
        client.post("/actions", json={"action": "month"}).raise_for_status()
        updates = state_updates(events)
        assert updates
        if reopen:
            state = client.get("/state").json()
            assert (state["save"], state["game"]["date"]["month"]) == (other.name, 10)
            assert all(update["save"] == other.name and update["game"]["night"] is None
                       and update["game"]["date"]["month"] == 10 for update in updates)
            client.post("/actions", json={"action": "load", "save": game_db.name}).raise_for_status()
        else:
            latest = updates[-1]
            assert (latest["save"], latest["game"]["date"]["month"], latest["game"]["running"]) == (game_db.name, 11, False)
        state = client.get("/state").json()["game"]
        assert (state["failure"], state["date"]["month"]) == (None, 11)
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
    model_calls = [args for args, _kwargs in calls if args[0] == "pi"]
    assert len(model_calls) == 2
    assert state["game"]["night"]["turns"] == []
    assert state["game"]["failure"]["status"] == "failed"


@pytest.mark.parametrize(("backend", "mode"), [
    ("grok", "exit"), ("grok", "missing"), ("pi", "error"),
    ("claude-cli", "exit"), ("claude-cli", "error"),
])
def test_process_failure_stops_month(tmp_path: Path, monkeypatch, backend: str, mode: str, game_db: Path) -> None:
    monkeypatch.setenv("GROK_HOME", str(tmp_path / "grok-home"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    install_process(monkeypatch)
    app = create_app(game_db.parent)
    with TestClient(app) as client:
        open_game(client, {"backend": "claude-cli", "model": "sonnet", "effort": "medium",
                           "month_model": {"backend": backend, "model": "unknown-native", "effort": "native-unknown"}}, game_db)
        for action in ({"action": "open"}, {"action": "say", "words": "宣王承恩"}, {"action": "dismiss"}) if mode == "exit" else ():
            client.post("/actions", json=action).raise_for_status()
        client.portal.call(app.state.web.game.drain)
        assert client.get("/state").json()["game"]["failure"] is None
        calls = install_process(monkeypatch, mode=mode)
        client.post("/actions", json={"action": "month"}).raise_for_status()
        state = client.get("/state").json()
    model_calls = [args for args, _ in calls if "--trust" not in args]
    assert model_calls
    for args in model_calls:
        assert args[0] == ("claude" if backend == "claude-cli" else backend)
        assert args[args.index("--model") + 1] == "unknown-native"
        assert "--session-id" in args
        assert "--resume" not in args
        flag = {"grok": "--reasoning-effort", "pi": "--thinking", "claude-cli": "--effort"}[backend]
        assert args[args.index(flag) + 1] == "native-unknown"
    failure = state["game"]["failure"]
    assert {"type", "message", "log"} <= failure["payload"].keys()
    assert Path(failure["payload"]["log"]).is_file()
    assert state["game"]["date"]["month"] == 10
    assert failure["status"] == "failed"
    assert failure["action"] == "month"
    assert failure["payload"]["type"] == (
        "FileNotFoundError" if mode == "missing" else "ModelAPIError"
    )


@pytest.mark.parametrize("problem", ["missing", "rejected"])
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
    with TestClient(create_app(game_db.parent)) as client:
        open_game(client, {"backend": "codex", "model": CODEX_MODEL}, game_db)
        client.post("/actions", json={"action": "month"}).raise_for_status()
        state = client.get("/state").json()
    failure = state["game"]["failure"]
    assert state["game"]["date"]["month"] == 10
    assert failure["status"] == "failed"
    assert failure["payload"]["type"] == (
        "UserError" if problem == "missing" else "CredentialsRefreshError"
    )
    assert not (home / "config.toml").exists()
    assert stamp(Path.home() / ".codex" / "config.toml") == before
    if problem == "rejected":
        assert (home / "auth.json").read_bytes() == original
