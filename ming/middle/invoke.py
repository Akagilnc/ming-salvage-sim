"""One transport retry policy, independent of declaration validation retries."""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal, TypeVar, cast

from httpx2 import LocalProtocolError, NetworkError, RemoteProtocolError, TimeoutException
from openai import APIConnectionError
from pydantic_ai.exceptions import ModelAPIError, ModelConnectionError
from pydantic_ai.result import AgentStream
from pydantic import BaseModel, field_validator, model_validator
from pydantic_ai import Agent, AgentRunResult
from pydantic_ai.messages import PartDeltaEvent, PartStartEvent, TextPart, TextPartDelta
from pydantic_ai.models import Model
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import UsageLimits
from pydantic_ai.toolsets.function import FunctionToolset
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.models.openai import OpenAIChatModel

from ming.middle.cli_model import ClaudeCliModel, CliHost, GrokCliModel, PiCliModel
from ming.middle.client_request import ClientRequest
from ming.middle.codex_auth import codex_model

TextUpdate = str | dict[str, str]
T = TypeVar("T")
D = TypeVar("D")


# Shared by the settings form and the optional channel's completeness check.
REQUIRED_SETTINGS = {"api": ("model", "base_url"), "codex": ("model",)}


class Settings(BaseModel):
    backend: Literal["api", "claude-cli", "codex", "grok", "pi"] = "api"
    model: str = ""
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    effort: str = ""

    @model_validator(mode="after")
    def codex_has_model(self) -> "Settings":
        if self.backend == "codex" and not self.model.strip():
            raise ValueError("codex requires a model id")
        return self


class Configuration(Settings):
    month_model: Settings | None = None

    @field_validator("month_model", mode="before")
    @classmethod
    def complete_channel(cls, value: Any) -> Any:
        if not value:
            return None
        if isinstance(value, dict):
            value = cast(dict[str, Any], value)
            if not value.get("backend") or any(
                not value.get(key, "").strip()
                for key in REQUIRED_SETTINGS.get(value["backend"], ())
            ):
                return None
        return value


def configured_model(settings: Settings) -> Model:
    if settings.backend == "claude-cli":
        model = ClaudeCliModel(settings.model, effort=settings.effort)
    elif settings.backend == "grok":
        model = GrokCliModel(settings.model, effort=settings.effort)
    elif settings.backend == "pi":
        model = PiCliModel(settings.model, effort=settings.effort)
    else:
        native_settings = (
            cast(ModelSettings, {"openai_reasoning_effort": settings.effort})
            if settings.effort else None
        )
        if settings.backend == "codex":
            model = codex_model(settings.model, settings=native_settings)
        else:
            model = OpenAIChatModel(
                settings.model or "gpt-4.1",
                settings=native_settings,
                provider=OpenAIProvider(
                    base_url=settings.base_url, api_key=settings.api_key or "not-configured"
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
                    and events.response.finish_reason is not None):
                raise
            court = getattr(deps, "court", None)
            log = court.log if court is not None else logging.getLogger(__name__)
            log.warning("Connection failed after provider termination: %s", cause.__cause__)
            return  # The normal response hook still checks success versus truncation.
        if send is None:
            continue
        if isinstance(event, PartStartEvent) and isinstance(event.part, TextPart):
            send({"replace": event.part.content} if event.index in started else event.part.content)
            started.add(event.index)
        elif isinstance(event, PartDeltaEvent) and isinstance(event.delta, TextPartDelta):
            send(event.delta.content_delta)


async def invoke(
    agent: Agent[D, T], prompt: str | dict[str, Any],
    *, model: Model, on_delta: Callable[[TextUpdate], None] | None = None,
    **kwargs: Any,
) -> AgentRunResult[T]:
    with ExitStack() as resources:
        if isinstance(model, CliHost):
            session_id = kwargs.get("conversation_id")
            tools = [
                tool for toolset in agent.toolsets if isinstance(toolset, FunctionToolset)
                for tool in toolset.tools.values()
            ]
            model = type(model)(model.cli_name, tools, effort=model.effort, session_id=session_id or "")
            if isinstance(model, PiCliModel) and session_id is None:
                # Keep the cwd through declaration and transport retries, not beyond this run.
                model.directory = Path(resources.enter_context(TemporaryDirectory(prefix="ming-pi-")))
        if isinstance(prompt, dict):
            prompt = json.dumps(prompt, ensure_ascii=False)
        kwargs.setdefault("usage_limits", UsageLimits(request_limit=None))

        kwargs["capabilities"] = [*(kwargs.get("capabilities") or ()), ClientRequest.for_client]
        try:
            async with agent.iter(prompt, model=model, **kwargs) as run:
                deps = run.ctx.deps
                stream = on_delta is not None or deps.model.profile.get("openai_responses_requires_streaming", False)
                async for node in run:
                    if stream and Agent.is_model_request_node(node):
                        async with node.stream(run.ctx) as events:
                            await stream_text(on_delta, deps.user_deps, events)
            result = run.result
            assert result is not None
            return result
        except ModelConnectionError as error:
            cause = error.__cause__
            if not isinstance(cause, APIConnectionError) or not isinstance(cause.__cause__, LocalProtocolError):
                raise
            # A rejected header can appear verbatim in the transport's message. Keep its stack, not its value.
            safe = LocalProtocolError("Invalid local HTTP request (header values omitted).")
            raise error from safe.with_traceback(cause.__cause__.__traceback__)


async def gather_or_raise(*awaitables: Awaitable[T]) -> list[T]:
    """Run the awaitables; the first failure is the result, not a swallowed one."""
    results = await asyncio.gather(*awaitables, return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException):
            raise result
    return cast(list[T], results)
