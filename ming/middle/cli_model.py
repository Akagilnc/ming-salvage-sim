"""Subscription hosts that serve game tools and stream text back.

Claude, Grok and Pi each use their own switches. Codex is not a process host.
No SDK shutdown and no second validation retry. On POSIX, request termination
of a superseded native call's process group, even if its launcher has exited.
"""

import asyncio
import json
import logging
import os
import signal
import socket
import sys
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Generator, Iterator, Sequence
from typing import Any, Protocol, cast
from concurrent.futures import Future
from contextlib import AbstractContextManager, aclosing, asynccontextmanager, contextmanager, nullcontext, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory, TemporaryFile
from time import time
from uuid import uuid4

import uvicorn
from anyio import CancelScope
from mcp.server.mcpserver import MCPServer
from pydantic_ai import RunContext, Tool
from pydantic_ai._instrumentation import get_instructions
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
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

from ming.middle.client_request import current_run
from ming.middle.watch import touch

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


# Native host updates: append text, replace it, or withdraw a provisional suffix.
HostText = str | TextPart | slice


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


async def finish_teardown(task: asyncio.Task[Any]) -> None:
    # A raw Task.cancel() can pierce an AnyIO shield. Defer it until the
    # resource owner has finished, without hiding a failure in teardown.
    cancelled = None
    with CancelScope(shield=True):
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError as error:
                cancelled = error
    task.result()
    if cancelled is not None:
        raise cancelled


@asynccontextmanager
async def court_server(
    tools: Sequence[Tool[Any]],
) -> AsyncGenerator[str | None]:
    if not tools:
        yield None
        return
    mcp = MCPServer("court")
    context = current_run.get().ctx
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
            await finish_teardown(serving)


def prior_turns(messages: list[ModelMessage]) -> str:
    lines = [
        part.content for message in messages[:-1] for part in message.parts
        if isinstance(part, (UserPromptPart, TextPart)) and isinstance(part.content, str) and part.content.strip()
    ]
    if not lines:
        return ""
    return "\n\n## 本夜前文（已成对话，接续此前情景与在场诸人）\n" + "\n".join(lines)


def cli_input(messages: list[ModelMessage], instructions: str | None) -> tuple[str, bytes]:
    """Keep the current request separate from the opening instructions."""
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
    return "\n".join(system), "\n".join(parts).encode("utf-8")


@contextmanager
def host_path[T](resource: AbstractContextManager[T]) -> Generator[T]:
    cancelled = None
    try:
        with resource as value:
            try:
                yield value
            except asyncio.CancelledError as error:
                cancelled = error
                raise
    except PermissionError as error:
        # Only ERROR_SHARING_VIOLATION during cancellation, not a general access denial.
        if cancelled is None or sys.platform != "win32" or getattr(error, "winerror", None) != 32:
            raise
        logging.getLogger(__name__).warning("Temporary path still in use after cancellation: %s", error)
        raise cancelled


@asynccontextmanager
async def owned_process(*command: str, **options: Any) -> AsyncGenerator[asyncio.subprocess.Process]:
    # A launcher and its host may both hold the stream open. Isolate this call.
    if sys.platform != "win32":
        options["process_group"] = 0
    proc = await asyncio.create_subprocess_exec(*command, **options)
    try:
        yield proc
    except BaseException as error:
        if sys.platform == "win32":
            # Even a drain already in progress must yield to a replacement.
            if not isinstance(error, asyncio.CancelledError):
                await proc.communicate()
        else:
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGTERM)
            await finish_teardown(asyncio.create_task(proc.communicate()))
        raise


async def stream_process[T](
    host: "CliHost",
    argv: Sequence[list[str]],
    *,
    prompt: bytes,
    events: Callable[[], HostEvents[T]],
    **options: Any,
) -> AsyncGenerator[T]:
    """Try the opening command only after an explicit native missing-session error."""
    for index, command in enumerate(argv):
        observer = events()
        start = time()
        grok = command[0] == "grok"
        failure, missing = "interrupted", False
        with TemporaryFile() as errors, (nullcontext(None) if grok else TemporaryFile()) as stdin:
            if stdin is not None:
                stdin.write(prompt)
                stdin.seek(0)
            try:
                async with owned_process(
                    *command, stdin=stdin or asyncio.subprocess.DEVNULL, stderr=errors, stdout=asyncio.subprocess.PIPE,
                    limit=sys.maxsize, **options,
                ) as proc:
                    assert proc.stdout is not None
                    message: dict[str, Any] | None = None
                    async for line in proc.stdout:
                        touch()
                        message = cast(dict[str, Any], json.loads(line))
                        for text in observer.observe(message):
                            yield text
                    code = await proc.wait()
                errors.seek(0)
                try:
                    failure = observer.failure(code, errors.read().decode())
                except SessionNotFound as error:
                    failure, missing = str(error), True
            finally:
                current_run.get().record(start, backend=host.host, session_id=host.session_id, argv=command,
                                         input=prompt.decode(), output=host.response.get().text, error=failure)
        if missing and index < len(argv) - 1:
            continue
        if failure is not None:
            raise ModelAPIError(host.model_name, f"{failure}\n{json.dumps(message, ensure_ascii=False)}")
        return


class ClaudeEvents:
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.result: dict[str, Any] | None = None
        self.provisional = 0

    def observe(self, message: dict[str, Any]) -> Iterator[HostText]:
        if message["type"] == "system" and message.get("subtype") == "api_retry":
            if self.provisional:
                yield slice(None, -self.provisional)
                self.provisional = 0
        elif message["type"] == "stream_event":
            event = message["event"]
            # A retry before the next message_start must not withdraw a
            # successful tool round, even if it also contained text.
            if event["type"] == "message_start" or (
                event["type"] == "message_delta" and event["delta"].get("stop_reason") == "tool_use"
            ):
                self.provisional = 0
            elif event["type"] == "content_block_start":
                block = event["content_block"]
                if block["type"] == "text" and block["text"]:
                    self.provisional += len(block["text"])
                    yield block["text"]
            elif event["type"] == "content_block_delta":
                delta = event["delta"]
                if delta["type"] == "text_delta":
                    self.provisional += len(delta["text"])
                    yield delta["text"]
        elif message["type"] == "result":
            self.result = message
            final = message.get("result")
            if not message.get("is_error") and isinstance(final, str):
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
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.has_text = False
        self.terminal: dict[str, Any] | None = None
        self.error: dict[str, Any] | None = None

    def observe(self, message: dict[str, Any]) -> Iterator[HostText]:
        kind = message.get("type")
        data = message.get("data")
        if kind == "tool_call" and self.has_text:
            self.has_text = False
            yield TextPart("")
        elif kind == "text" and isinstance(data, str) and data:
            self.has_text = True
            yield data
        elif kind == "error":
            self.error = message
            self.terminal = message
        elif kind == "end":
            self.terminal = message

    def failure(self, code: int | None, stderr: str) -> str | None:
        if code or self.error is not None or self.terminal is None:
            failure = (
                f"grok exited {code}\n{stderr}\n"
                f"{json.dumps(self.error or self.terminal, ensure_ascii=False)}"
            )
            if code == 1 and self.error is not None and self.terminal is self.error:
                message = self.error.get("message")
                missing = f"No session found with ID: {self.session_id}"
                if isinstance(message, str) and (
                    message == missing or message.startswith(f"{missing}.")
                    or message == (
                        f"No saved copy of session {self.session_id} was found remotely. "
                        "Check the id, or run `grok --resume` to pick a session."
                    )
                ):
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
    _history = ""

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
        if self.host != "pi":
            instructions += self._history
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
        self._history = prior_turns(messages)
        async with aclosing(self._stream(instructions, content, parameters)) as parts:
            self.response = HostStreamedResponse(parameters, self.model_name, parts)
            yield self.response

    async def _stream(
        self, instructions: str, content: bytes, parameters: ModelRequestParameters,
    ) -> AsyncGenerator[HostText]:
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
    ) -> AsyncGenerator[HostText]:
        async with court_server(self.tools) as url:
            config: dict[str, Any] = {"mcpServers": {}}
            if url is not None:
                config = {"mcpServers": {"court": {"type": "http", "url": url}}}
            with host_path(TemporaryDirectory(prefix="ming-claude-")) as directory:
                async with aclosing(stream_process(
                    self, self.argv(config, instructions), cwd=directory, prompt=content,
                    events=partial(ClaudeEvents, self.session_id), env={
                        **os.environ, "DISABLE_COMPACT": "1", "CLAUDE_CODE_MAX_RETRIES": "2",
                        "CLAUDE_CODE_OVERLOADED_RETRY_BASE_DELAY_MS": "5000",
                    },
                )) as parts:
                    async for text in parts:
                        yield text


class GrokCliModel(CliHost):
    host = "grok"

    def argv(self, prompt_path: str, instructions: str) -> list[list[str]]:
        argv = [
            "grok",
            *(["--reasoning-effort", self.effort] if self.effort else []),
            "--trust",
            "--prompt-file",
            prompt_path,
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
        return self.commands(argv, instructions)

    async def _stream(
        self, instructions: str, content: bytes, parameters: ModelRequestParameters,
    ) -> AsyncGenerator[HostText]:
        project = Path.home() / ".ming" / "grok"
        config = project / ".grok" / "config.toml"
        if not config.is_file():
            config.parent.mkdir(parents=True, exist_ok=True)
            config.write_text('[mcp_servers.court]\nurl = "${MING_COURT_URL}"\n', encoding="utf-8")
        with host_path(NamedTemporaryFile(delete_on_close=False)) as prompt:
            prompt.write(content)
            prompt.close()
            async with court_server(self.tools) as url, aclosing(stream_process(
                self, self.argv(prompt.name, instructions), cwd=str(project), prompt=content,
                events=partial(GrokEvents, self.session_id), env=grok_env(url),
            )) as parts:
                async for text in parts:
                    yield text


@dataclass
class HostStreamedResponse(StreamedResponse):
    _model_name: str
    _iter: AsyncIterator[HostText]
    _timestamp: datetime = field(default_factory=partial(datetime.now, UTC))

    async def _get_event_iterator(self) -> AsyncIterator[ModelResponseStreamEvent]:
        async for item in self._iter:
            if not isinstance(item, str):
                current = self._parts_manager.get_part_by_vendor_id("content")
                if isinstance(item, slice):
                    assert isinstance(current, TextPart)
                    item = TextPart(current.content[item])
                if item != current:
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
        seeded = config / "seeded"
        if not seeded.exists():
            instructions += self._history
        config.mkdir(parents=True, exist_ok=True)
        (config / "settings.json").write_text(json.dumps({
            "compaction": {"enabled": False},
            "retry": {"enabled": True, "maxRetries": 2, "baseDelayMs": 5000, "maxAgentDelayMs": 5000,
                      "provider": {"maxRetries": 0}},
        }))
        async with court_server(self.tools) as url:
            if url is not None:
                write_pi_mcp(directory, url)
            async with aclosing(stream_process(
                self, self.argv(instructions, url is not None), cwd=str(directory), prompt=content, events=PiEvents,
            )) as parts:
                async for part in parts:
                    yield part
        seeded.touch()
