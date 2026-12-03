"""Subscription hosts that serve game tools and stream text back.

Claude, Grok and Pi each use their own switches. Codex is not a process host.
No SDK shutdown and no second validation retry. Explicit replacement terminates
only the superseded native call.
"""

import asyncio
import json
import os
import socket
import sys
import tomllib
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterator, Sequence
from typing import Any, Protocol, cast
from concurrent.futures import Future
from contextlib import AsyncExitStack, aclosing, asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from uuid import uuid4

import uvicorn
from mcp.server.mcpserver import MCPServer
from anyio import CancelScope
from pydantic_ai import RunContext, Tool
from pydantic_ai._instrumentation import get_instructions
from pydantic_ai._run_context import get_current_run_context
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    RetryPromptPart,
    SystemPromptPart,
    UserPromptPart,
    ModelResponse,
    ModelResponseStreamEvent,
    TextPart,
    TextPartDelta,
)
from pydantic_ai.models import Model, ModelRequestParameters, StreamedResponse
from pydantic_ai.profiles import ModelProfile
from pydantic_ai.settings import ModelSettings

GROK_SLOT_COUNT = 16
GROK_MAX_OUTPUT = 256 * 1024 * 1024
# Compat scans are the CLI's own switches. User MCP under ~/.grok has no
# switch that does not rewrite that file, so it stays; the trust list is the
# one authorized write, and only for a directory that is not already trusted.
GROK_OFF = (
    "GROK_CLAUDE_MCPS_ENABLED",
    "GROK_CLAUDE_SKILLS_ENABLED",
    "GROK_CLAUDE_AGENTS_ENABLED",
    "GROK_CLAUDE_HOOKS_ENABLED",
    "GROK_CLAUDE_RULES_ENABLED",
    "GROK_CURSOR_MCPS_ENABLED",
    "GROK_CURSOR_SKILLS_ENABLED",
    "GROK_CURSOR_AGENTS_ENABLED",
    "GROK_CURSOR_HOOKS_ENABLED",
    "GROK_CURSOR_RULES_ENABLED",
)


class SessionNotFound(RuntimeError):
    """The native host explicitly reported the requested session absent."""


class HostEvents[T](Protocol):
    def observe(self, message: dict[str, Any]) -> Iterator[T]: ...

    def failure(self, code: int | None, stderr: str) -> str | None: ...


async def wait_until_started(
    server: uvicorn.Server,
    serving: asyncio.Future[Any] | Future[Any],
) -> None:
    while not server.started:
        if serving.done():
            serving.result()
            raise RuntimeError("local server exited before startup")
        await asyncio.sleep(0.01)


def as_dict(value: object) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return cast(dict[str, Any], value)
    return None


@asynccontextmanager
async def court_server(
    tools: Sequence[Tool[Any]],
) -> AsyncGenerator[str | None]:
    if not tools:
        yield None
        return
    mcp = MCPServer("court")
    context = get_current_run_context()
    for tool in tools:
        function = tool.function
        if tool.takes_ctx:
            function = partial(function, context)
            setattr(function, "__name__", tool.name)
        mcp.add_tool(function, name=tool.name, description=tool.description)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        server = uvicorn.Server(
            uvicorn.Config(
                mcp.streamable_http_app(),
                log_config=None,
                access_log=False,
            )
        )
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            await wait_until_started(server, serving)
            yield f"http://127.0.0.1:{listener.getsockname()[1]}/mcp"
        finally:
            server.should_exit = True
            await asyncio.shield(serving)


def cli_input(messages: list[ModelMessage], instructions: str | None) -> tuple[str, bytes]:
    """Only the current request goes to a host; history belongs to its session."""
    system = [part.content for message in messages if isinstance(message, ModelRequest)
              for part in message.parts if isinstance(part, SystemPromptPart)]
    if instructions:
        system.append(instructions)
    current = messages[-1]
    assert isinstance(current, ModelRequest)
    parts: list[str] = []
    for part in current.parts:
        if isinstance(part, UserPromptPart):
            assert isinstance(part.content, str)
            parts.append(part.content)
        elif isinstance(part, RetryPromptPart):
            parts.append(part.model_response())
    return "\n".join(system), "\n".join(parts).encode("utf-8")


@asynccontextmanager
async def owned_process(*command: str, **options: Any) -> AsyncGenerator[asyncio.subprocess.Process]:
    proc = await asyncio.create_subprocess_exec(*command, **options)
    try:
        yield proc
    finally:
        if proc.returncode is None:
            if os.name == "posix":
                with suppress(ProcessLookupError):
                    proc.terminate()
            # Keep the leased cwd until its process exits, even on repeated cancel.
            with CancelScope(shield=True):
                while proc.returncode is None:
                    with suppress(asyncio.CancelledError):
                        await proc.communicate()


async def stream_process[T](
    argv: Sequence[list[str]],
    *,
    prompt: Any,
    events: Callable[[], HostEvents[T]],
    **options: Any,
) -> AsyncGenerator[T]:
    """Try the opening command only after an explicit native missing-session error."""
    for index, command in enumerate(argv):
        observer = events()
        if not isinstance(prompt, int):
            prompt.seek(0)
        with TemporaryFile() as errors:
            async with owned_process(
                *command, stdin=prompt, stderr=errors, stdout=asyncio.subprocess.PIPE,
                limit=sys.maxsize, **options,
            ) as proc:
                assert proc.stdout is not None
                message: dict[str, Any] | None = None
                async for line in proc.stdout:
                    message = cast(dict[str, Any], json.loads(line))
                    for text in observer.observe(message):
                        yield text
                code = await proc.wait()
            errors.seek(0)
            try:
                failure = observer.failure(code, errors.read().decode())
            except SessionNotFound as error:
                if index < len(argv) - 1:
                    continue
                failure = str(error)
        if failure is not None:
            ctx = get_current_run_context()
            raise ModelAPIError(ctx.model.model_name if ctx else command[0], f"{failure}\n{json.dumps(message, ensure_ascii=False)}")
        return


class ClaudeEvents:
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.result: dict[str, Any] | None = None
        self.fragments: list[str] = []
        self.start = 0

    def observe(self, message: dict[str, Any]) -> Iterator[str | TextPart]:
        if message["type"] == "system" and message.get("subtype") == "api_retry":
            if self.start < len(self.fragments):
                del self.fragments[self.start:]
                yield TextPart("".join(self.fragments))
        elif message["type"] == "stream_event":
            event = message["event"]
            # A retry before the next message_start must not withdraw a
            # successful tool round, even if it also contained text.
            if event["type"] == "message_start" or (
                event["type"] == "message_delta" and event["delta"].get("stop_reason") == "tool_use"
            ):
                self.start = len(self.fragments)
            elif event["type"] == "content_block_start":
                block = event["content_block"]
                if block["type"] == "text" and block["text"]:
                    self.fragments.append(block["text"])
                    yield block["text"]
            elif event["type"] == "content_block_delta":
                delta = event["delta"]
                if delta["type"] == "text_delta":
                    self.fragments.append(delta["text"])
                    yield delta["text"]
        elif message["type"] == "result":
            self.result = message
            final = message.get("result")
            if not message.get("is_error") and isinstance(final, str) and final != "".join(self.fragments):
                yield TextPart(final)

    def failure(self, code: int | None, stderr: str) -> str | None:
        result = self.result
        if code or result is None or result.get("is_error"):
            failure = (
                f"claude CLI exited {code}\n{stderr}\n"
                f"{json.dumps(result, ensure_ascii=False)}"
            )
            if (code == 1 and result is not None
                    and result.get("subtype") == "error_during_execution"
                    and result.get("num_turns") == 0
                    and result.get("errors") == [f"No conversation found with session ID: {self.session_id}"]):
                raise SessionNotFound(failure)
            return failure
        return None


class GrokEvents:
    def __init__(self, session_id: str, *, structured: bool = False) -> None:
        self.session_id = session_id
        self.terminal: dict[str, Any] | None = None
        self.error: dict[str, Any] | None = None
        self.structured = structured

    def observe(self, message: dict[str, Any]) -> Iterator[str]:
        kind = message.get("type")
        data = message.get("data")
        if kind == "text" and not self.structured and isinstance(data, str) and data:
            yield data
        elif kind == "error":
            self.error = message
            self.terminal = message
        elif kind == "end":
            self.terminal = message
            # Text also contains intermediate tool-turn replies; this is the native result.
            if self.structured and "structuredOutput" in message:
                yield json.dumps(message["structuredOutput"], ensure_ascii=False)

    def failure(self, code: int | None, stderr: str) -> str | None:
        if code or self.error is not None or self.terminal is None:
            failure = (
                f"grok exited {code}\n{stderr}\n"
                f"{json.dumps(self.error or self.terminal, ensure_ascii=False)}"
            )
            if (code == 1 and self.error is not None and self.terminal is self.error
                    and self.error.get("message") == (
                        f"No saved copy of session {self.session_id} was found remotely. "
                        "Check the id, or run `grok --resume` to pick a session."
                    )):
                raise SessionNotFound(failure)
            return failure
        return None


def pi_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for item in cast(list[object], content):
        body = as_dict(item)
        text = body.get("text") if body is not None and body.get("type") == "text" else None
        if isinstance(text, str):
            parts.append(text)
    return "".join(parts)


class PiEvents:
    def __init__(self) -> None:
        self.error: dict[str, Any] | None = None
        self.settled = False
        self.completed = TextPart("")

    def observe(self, message: dict[str, Any]) -> Iterator[str | TextPart]:
        kind = message.get("type")
        if kind == "message_update":
            event = as_dict(message.get("assistantMessageEvent"))
            if event is not None and event.get("type") == "text_delta":
                delta = event.get("delta")
                if isinstance(delta, str) and delta:
                    yield delta
            return
        body = as_dict(message.get("message"))
        if kind == "auto_retry_start" or (
            kind == "message_start" and body is not None and body.get("role") == "assistant"
        ):
            yield self.completed
        if (
            kind == "message_end"
            and body is not None
            and body.get("role") == "assistant"
        ):
            self.error = message if body.get("stopReason") in {"error", "aborted"} else None
            part = TextPartDelta(pi_text(body.get("content"))).apply(self.completed)
            if self.error is None:
                self.completed = part
            yield part
        if kind == "auto_retry_end":
            self.error = None if message.get("success") else message
        if kind == "agent_settled":
            self.settled = True
            if message.get("aborted"):
                self.error = message

    def failure(self, code: int | None, stderr: str) -> str | None:
        if code or self.error is not None or not self.settled:
            return (
                f"pi exited {code}\n{stderr}\n"
                f"{json.dumps(self.error, ensure_ascii=False)}"
            )
        return None


def grok_home() -> Path:
    return Path(os.environ.get("GROK_HOME") or Path.home() / ".grok")


def slot_trusted(slot: Path) -> bool:
    store = grok_home() / "trusted_folders.toml"
    if not store.is_file():
        return False
    folders = as_dict(tomllib.loads(store.read_text(encoding="utf-8")).get("folders"))
    if folders is None:
        return False
    target = slot.resolve()
    for key, value in folders.items():
        body = as_dict(value)
        if body is None:
            continue
        try:
            same = Path(key).resolve() == target
        except OSError:
            same = False
        if same and body.get("trusted") is True:
            return True
    return False


@asynccontextmanager
async def grok_slot() -> AsyncGenerator[tuple[Path, int]]:
    root = Path.home() / ".ming" / "grok-slots"
    root.mkdir(parents=True, exist_ok=True)
    while True:
        for index in range(GROK_SLOT_COUNT):
            slot = root / str(index)
            # Grok reads --prompt-file. Its otherwise empty stdin carries the
            # lease through exec: close the parent's copy, never unlock early.
            if sys.platform == "win32":
                try:
                    fd = os.open(slot.with_suffix(".stdin"), os.O_RDONLY | os.O_CREAT | os.O_EXCL | os.O_TEMPORARY, 0o600)
                except FileExistsError:
                    continue
            else:
                import fcntl

                fd = os.open(slot.with_suffix(".lock"), os.O_RDONLY | os.O_CREAT, 0o600)
            try:
                if sys.platform != "win32":
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        continue
                slot.mkdir(exist_ok=True)
                yield slot, fd
                return
            finally:
                os.close(fd)
        await asyncio.sleep(0.25)


async def trust_slot(slot: Path, stdin: int) -> None:
    if slot_trusted(slot):
        return
    async with owned_process(
        "grok", "--trust", "--cwd", str(slot.resolve()), stdin=stdin,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
    ) as proc:
        _, message = await proc.communicate()
    if not slot_trusted(slot):
        raise RuntimeError(message.decode() or f"grok --trust exited {proc.returncode}")


def grok_env(url: str | None) -> dict[str, str]:
    env = dict(os.environ)
    for key in GROK_OFF:
        env[key] = "0"
    env["GROK_MAX_MCP_OUTPUT_BYTES"] = str(GROK_MAX_OUTPUT)
    env["MING_COURT_URL"] = url or ""
    # This native overlay merges with user TOML. Don't shadow an explicit
    # overlay (including one supplied by path) or rewrite the player's config.
    if not env.get("GROK_CONFIG") and not env.get("GROK_CONFIG_PATH"):
        # Grok 1.0.89 counts the first send in this inference budget.
        env["GROK_CONFIG"] = json.dumps({"models": {"max_retries": 3}})
    return env


def write_grok_config(slot: Path) -> None:
    path = slot / ".grok" / "config.toml"
    # Shared by invocations; only the host's own environment supplies a URL.
    body = (f"[mcp]\nmax_output_bytes = {GROK_MAX_OUTPUT}\n".encode()
            + b'\n[mcp_servers.court]\nurl = "${MING_COURT_URL}"\n')
    if path.exists() and path.read_bytes() == body:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as directory:
        prepared = Path(directory) / path.name
        prepared.write_bytes(body)
        prepared.replace(path)


def write_pi_mcp(directory: Path, url: str) -> None:
    path = directory / ".pi" / "mcp.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {"mcpServers": {"court": {"url": url, "exposure": "direct"}}}
        ),
        encoding="utf-8",
    )


class CliHost(Model):
    host = "cli"

    def __init__(
        self, name: str = "", tools: Sequence[Tool[Any]] = (), *, effort: str = "", session_id: str = ""
    ) -> None:
        self.tools = tools
        self.cli_name = name
        self.effort = effort
        self.session_id = session_id
        super().__init__(profile=ModelProfile(supports_json_schema_output=True, supports_json_object_output=True))

    @property
    def model_name(self) -> str:
        return self.cli_name or self.host

    @property
    def system(self) -> str:
        return self.host

    def commands(self, argv: list[str], instructions: str) -> list[list[str]]:
        # Only an existing identity needs a resume attempt; Pi opens-or-creates.
        resume = [[*argv, "--resume", self.session_id]] if self.session_id and self.host != "pi" else []
        self.session_id = self.session_id or str(uuid4())
        opening = [*argv, "--session-id", self.session_id,
                   "--system-prompt-override" if self.host == "grok" else "--system-prompt", instructions]
        return [*resume, opening]

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        """Prepare once in the streaming path, then return its final response."""
        async with self.request_stream(messages, model_settings, model_request_parameters) as response:
            async for _ in response:
                pass
            return response.get()

    @asynccontextmanager
    async def request_stream(
        self, messages: list[ModelMessage], model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters, run_context: RunContext[Any] | None = None,
    ) -> AsyncGenerator[StreamedResponse]:
        _, parameters = self.prepare_request(model_settings, model_request_parameters)
        instructions, content = cli_input(messages, get_instructions(messages, parameters))
        async with aclosing(self._stream(instructions, content, parameters)) as parts:
            yield HostStreamedResponse(parameters, self.model_name, parts)

    async def _stream(
        self, instructions: str, content: bytes, parameters: ModelRequestParameters,
    ) -> AsyncGenerator[str | TextPart]:
        raise NotImplementedError
        yield ""


class ClaudeCliModel(CliHost):
    host = "claude-cli"

    def argv(self, config: dict[str, Any], instructions: str) -> list[list[str]]:
        argv = [
            "claude",
            "-p",
            *(["--effort", self.effort] if self.effort else []),
            *(["--model", self.cli_name] if self.cli_name else []),
            "--tools",
            "",
            "--setting-sources",
            "",
            "--strict-mcp-config",
            "--mcp-config",
            json.dumps(config),
            *(
                [
                    "--allowedTools",
                    *[f"mcp__court__{tool.name}" for tool in self.tools],
                ]
                if self.tools
                else []
            ),
            "--output-format",
            "stream-json",
            "--verbose",
            "--include-partial-messages",
            "--disable-slash-commands",
        ]
        return self.commands(argv, instructions)

    async def _stream(
        self, instructions: str, content: bytes, parameters: ModelRequestParameters,
    ) -> AsyncGenerator[str | TextPart]:
        async with court_server(self.tools) as url:
            config: dict[str, Any] = {"mcpServers": {}}
            if url is not None:
                config = {"mcpServers": {"court": {"type": "http", "url": url}}}
            with (
                TemporaryDirectory(prefix="ming-claude-") as directory,
                TemporaryFile() as prompt,
            ):
                prompt.write(content)
                async with aclosing(stream_process(
                    self.argv(config, instructions), cwd=directory, prompt=prompt,
                    events=partial(ClaudeEvents, self.session_id), env={
                        **os.environ, "DISABLE_COMPACT": "1", "CLAUDE_CODE_MAX_RETRIES": "2",
                        "CLAUDE_CODE_OVERLOADED_RETRY_BASE_DELAY_MS": "5000",
                        "CLAUDE_CODE_OVERLOADED_RETRY_MAX_DELAY_MS": "5000",
                    },
                )) as parts:
                    async for text in parts:
                        yield text


class GrokCliModel(CliHost):
    host = "grok"

    def argv(self, slot: Path, prompt_path: Path, parameters: ModelRequestParameters, instructions: str) -> list[list[str]]:
        argv = [
            "grok",
            *(["--reasoning-effort", self.effort] if self.effort else []),
            "--cwd",
            str(slot),
            "--prompt-file",
            str(prompt_path),
            "--verbatim",
            "--output-format",
            "streaming-json",
            "--always-approve",
            "--tools",
            "search_tool,use_tool",
            "--no-subagents",
            "--disable-web-search",
        ]
        if self.cli_name:
            argv.extend(["--model", self.cli_name])
        output = parameters.output_object
        if output is not None:
            argv.extend(["--json-schema", json.dumps(output.json_schema)])
        return self.commands(argv, instructions)

    async def _stream(
        self, instructions: str, content: bytes, parameters: ModelRequestParameters,
    ) -> AsyncGenerator[str]:
        async with grok_slot() as (slot, stdin):
            await trust_slot(slot, stdin)
            async with court_server(self.tools) as url, AsyncExitStack() as cleanup:
                write_grok_config(slot)
                prompt_path = slot / "prompt.txt"
                with prompt_path.open("wb") as prompt:
                    cleanup.callback(prompt_path.unlink, missing_ok=True)
                    prompt.write(content)
                argv = self.argv(slot, prompt_path, parameters, instructions)
                async with aclosing(stream_process(
                    argv, cwd=str(slot), prompt=stdin,
                    events=partial(GrokEvents, self.session_id, structured="--json-schema" in argv[0]), env=grok_env(url),
                )) as parts:
                    async for text in parts:
                        yield text


@dataclass
class HostStreamedResponse(StreamedResponse):
    _model_name: str
    _iter: AsyncIterator[str | TextPart]
    _timestamp: datetime = field(default_factory=partial(datetime.now, UTC))

    async def _get_event_iterator(self) -> AsyncIterator[ModelResponseStreamEvent]:
        async for item in self._iter:
            if isinstance(item, TextPart):
                yield self._parts_manager.handle_part(vendor_part_id="content", part=item)
            else:
                for event in self._parts_manager.handle_text_delta(
                    vendor_part_id="content", content=item
                ):
                    yield event

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def provider_name(self) -> None:
        return None

    @property
    def provider_url(self) -> None:
        return None

    @property
    def timestamp(self) -> datetime:
        return self._timestamp


class PiCliModel(CliHost):
    host = "pi"
    directory: Path | None = None

    def argv(self, instructions: str, tools: bool) -> list[list[str]]:
        argv = [
            "pi",
            *(["--thinking", self.effort] if self.effort else []),
            "--mode",
            "json",
            "-p",
            "--approve",
            "--no-skills",
            "--no-prompt-templates",
            "--no-context-files",
            "--no-builtin-tools",
            "--no-extensions",
        ]
        if tools:
            argv.extend(
                ["-e", "builtin:mcp", "--tools", "mcp__court__*"]
            )
        else:
            argv.append("--no-mcp")
        if self.cli_name:
            argv.extend(["--model", self.cli_name])
        return self.commands(argv, instructions)

    async def _stream(
        self, instructions: str, content: bytes, parameters: ModelRequestParameters,
    ) -> AsyncGenerator[str | TextPart]:
        directory = self.directory or Path.home() / ".ming" / "pi" / self.session_id
        config = directory / ".pi"
        config.mkdir(parents=True, exist_ok=True)
        (config / "settings.json").write_text(json.dumps({
            "compaction": {"enabled": False},
            "retry": {"enabled": True, "maxRetries": 2, "baseDelayMs": 5000, "maxAgentDelayMs": 5000,
                      "provider": {"maxRetries": 0}},
        }))
        async with court_server(self.tools) as url:
            with TemporaryFile() as prompt:
                if url is not None:
                    write_pi_mcp(directory, url)
                prompt.write(content)
                async with aclosing(
                    stream_process(
                        self.argv(instructions, url is not None),
                        cwd=str(directory),
                        prompt=prompt,
                        events=PiEvents,
                    )
                ) as parts:
                    async for part in parts:
                        yield part
