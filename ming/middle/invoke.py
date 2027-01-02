"""One transport retry policy, independent of declaration validation retries."""

import asyncio
import json
import logging
from functools import partial
from collections.abc import Awaitable, Callable
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir
from typing import Any, Literal, TypeVar, cast, overload

from httpx2 import NetworkError, RemoteProtocolError, TimeoutException
from openai import APIConnectionError
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.result import AgentStream
from pydantic import BaseModel, field_validator
from pydantic_ai import Agent, AgentRunResult
from pydantic_ai.messages import PartDeltaEvent, PartStartEvent, TextPart, TextPartDelta
from pydantic_ai.models import Model
from pydantic_ai.models.claude_agent import ClaudeAgentModel
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import UsageLimits
from pydantic_ai.toolsets.function import FunctionToolset
from pydantic_ai.providers.claude_agent import ClaudeAgentProvider
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIResponsesModel

from ming.middle.cli_model import CliHost, GrokCliModel, PiCliModel, host_path
from ming.middle.client_request import Call, CallClient, client_record, client_retry, current_run
from ming.middle.codex_auth import codex_model
from ming.middle.records import Materials
from ming.middle.watch import Watch, touch

TextUpdate = str | dict[str, str]
T = TypeVar("T")
D = TypeVar("D")


# Shared by the settings form and the optional channel's completeness check.
REQUIRED_SETTINGS = {"api": ("model", "base_url"), "codex": ("model",)}


def missing_settings(value: dict[str, Any]) -> list[str]:
    return [key for key in REQUIRED_SETTINGS.get(value["backend"], ()) if not value.get(key, "").strip()]


class Settings(BaseModel):
    backend: Literal["api", "claude-cli", "codex", "grok", "pi"] = "api"
    # The API backend's interface is a setting, never guessed from the model or address (ADR 0164).
    interface: Literal["responses", "chat"] = "responses"
    model: str = ""
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    effort: str = ""


class Configuration(Settings):
    month_model: Settings | None = None
    light_model: Settings | None = None

    @field_validator("month_model", "light_model", mode="before")
    @classmethod
    def complete_channel(cls, value: Any) -> Any:
        if not value:
            return None
        if isinstance(value, dict):
            value = cast(dict[str, Any], value)
            if not value.get("backend") or missing_settings(value):
                return None
        return value


def configured_model(settings: Settings, *, audience: bool = False) -> Model:
    if audience and not settings.effort:
        settings = settings.model_copy(update={"effort": "low"})
    if settings.backend == "grok":
        model = GrokCliModel(settings.model, effort=settings.effort)
    elif settings.backend == "pi":
        model = PiCliModel(settings.model, effort=settings.effort)
    else:
        effort = "anthropic_effort" if settings.backend == "claude-cli" else "openai_reasoning_effort"
        native_settings = cast(ModelSettings, {effort: settings.effort}) if settings.effort else None
        if settings.backend == "claude-cli":
            # Claude Code tells the model its working directory, so keep the player's own out of the scene.
            provider = ClaudeAgentProvider(cwd=gettempdir())
            model = ClaudeAgentModel(settings.model or "default", provider=provider, settings=native_settings)
        elif settings.backend == "codex":
            model = codex_model(settings.model, settings=native_settings)
        else:
            responses = settings.interface == "responses"
            model = (OpenAIResponsesModel if responses else OpenAIChatModel)(
                settings.model,
                # The ledger keeps the history; stored items expire, and a night may be taken up long after.
                settings=cast(ModelSettings, {**(native_settings or {}), "openai_store": False}) if responses else native_settings,
                provider=OpenAIProvider(
                    http_client=CallClient(),
                    base_url=settings.base_url, api_key=settings.api_key.strip() or "not-configured"
                ),
            )
    return model


async def stream_text(send: Callable[[TextUpdate], None] | None, deps: Any, events: AgentStream[Any, Any]) -> None:
    started: set[int] = set()
    source = aiter(events)
    while True:
        try:
            event = await anext(source)
        except StopAsyncIteration:
            return
        except ModelAPIError as error:
            cause = error.__cause__
            if not (isinstance(cause, APIConnectionError)
                    and isinstance(cause.__cause__, (NetworkError, TimeoutException, RemoteProtocolError))
                    and events.response.finish_reason in ("stop", "tool_call")):
                raise
            logger = court.log if (court := getattr(deps, "court", None)) else logging.getLogger(__name__)
            logger.warning("Connection failed after provider success: %s", cause.__cause__)
            return  # The provider had already said the answer succeeded; only the tail of the stream was lost.
        touch()
        if send is None:
            continue
        if isinstance(event, PartStartEvent) and isinstance(event.part, TextPart):
            send({"replace": event.part.content} if event.index in started else event.part.content)
            started.add(event.index)
        elif isinstance(event, PartDeltaEvent) and isinstance(event.delta, TextPartDelta):
            send(event.delta.content_delta)


@overload
async def invoke(
    agent: Agent[D, T], prompt: str | dict[str, Any],
    *, model: Model, on_delta: Callable[[TextUpdate], None] | None = None,
    done: None = None, **kwargs: Any,
) -> AgentRunResult[T]: ...


@overload
async def invoke(
    agent: Agent[D, T], prompt: str | dict[str, Any],
    *, model: Model, on_delta: Callable[[TextUpdate], None] | None = None,
    done: Callable[[], bool], **kwargs: Any,
) -> AgentRunResult[T] | None: ...


async def invoke(
    agent: Agent[D, T], prompt: str | dict[str, Any],
    *, model: Model, on_delta: Callable[[TextUpdate], None] | None = None,
    done: Callable[[], bool] | None = None, **kwargs: Any,
) -> AgentRunResult[T] | None:
    with current_run.set(Call()), ExitStack() as resources:
        if isinstance(model, CliHost):
            session_id = kwargs.get("conversation_id")
            tools = [
                tool for toolset in agent.toolsets if isinstance(toolset, FunctionToolset)
                for tool in toolset.tools.values()
            ]
            model = type(model)(model.cli_name, tools, effort=model.effort, session_id=session_id or "")
            if isinstance(model, PiCliModel) and session_id is None:
                # Keep the cwd through declaration and transport retries, not beyond this run.
                model.directory = Path(resources.enter_context(host_path(TemporaryDirectory(prefix="ming-pi-"))))
        if isinstance(prompt, dict):
            prompt = json.dumps(prompt, ensure_ascii=False)
        kwargs.setdefault("usage_limits", UsageLimits(request_limit=None))

        kwargs["capabilities"] = [*(kwargs.get("capabilities") or ()), client_retry, client_record]
        async with agent.iter(prompt, model=model, **kwargs) as run:
            # A command-line host reports its raw lines itself; a client's activity shows only when streamed.
            deps = kwargs.get("deps")
            watched = isinstance(deps, Materials) and deps.watch is not None
            stream = on_delta is not None or (watched and not isinstance(model, CliHost)) or model.profile.get("openai_responses_requires_streaming", False)
            resources.push(partial(current_run.get().finish, run))
            async for node in run:
                if done is not None and Agent.is_model_request_node(node) and done():
                    return None
                if stream and Agent.is_model_request_node(node):
                    async with node.stream(run.ctx) as events:
                        await stream_text(on_delta, deps, events)
                        # Text beside a tool call is narration, not the answer: take it back.
                        if on_delta is not None and events.response.text and events.response.tool_calls:
                            on_delta({"replace": ""})
        result = run.result
        assert result is not None
        return result


async def ask[M: Materials, T](agent: Agent[M, T], prompt: str | dict[str, Any], deps: M, model: Model, watch: Watch) -> T:
    """One month call that hands over its answer whole, started again when it goes silent."""
    deps.watch = watch
    return (await watch.run(lambda: invoke(agent, prompt, deps=deps, model=model))).output


async def gather_or_raise(*awaitables: Awaitable[T]) -> list[T]:
    """Run the awaitables; the first failure is the result, not a swallowed one."""
    results = await asyncio.gather(*awaitables, return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException):
            raise result
    return cast(list[T], results)
