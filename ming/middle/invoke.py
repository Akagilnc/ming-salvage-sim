"""Configure the provider and run each agent on its own conversation."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal, TypeVar, cast

import httpx2
from httpx2._utils import get_environment_proxies
from pydantic import BaseModel, field_validator, model_validator
from pydantic_ai import Agent, AgentRunResult, AgentRunResultEvent
from pydantic_ai.messages import PartStartEvent, PartDeltaEvent, PartEndEvent, TextPart, TextPartDelta
from pydantic_ai.models import Model
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import UsageLimits
from pydantic_ai.toolsets.function import FunctionToolset
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIResponsesModel
from pydantic_ai.retries import AsyncHTTPX2TenacityTransport, RetryConfig
from tenacity import RetryCallState, retry_if_exception_type, retry_if_result, stop_after_attempt, wait_fixed

from ming.middle.cli_model import ClaudeCliModel, CliHost, GrokCliModel, PiCliModel
from ming.middle.codex_auth import codex_model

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


TextUpdate = str | dict[str, str]


def http_client() -> httpx2.AsyncClient:
    # Close discarded 5xx responses, but hand the final response (body included)
    # to the SDK. Neither agent tools nor reads of an opened stream run here.
    async def discard(state: RetryCallState) -> None:
        if state.outcome is not None and not state.outcome.failed:
            await state.outcome.result().aclose()

    policy: RetryConfig = {
        "retry": retry_if_exception_type(httpx2.TransportError) | retry_if_result(lambda r: r.is_server_error),
        "wait": wait_fixed(5), "stop": stop_after_attempt(3), "before_sleep": discard,
        "retry_error_callback": lambda state: state.outcome.result() if state.outcome else None,
    }
    # A custom default transport disables HTTPX's automatic proxy mounts.
    # Use the same environment map, including its NO_PROXY bypass entries.
    return httpx2.AsyncClient(transport=AsyncHTTPX2TenacityTransport(policy), mounts={
        url: AsyncHTTPX2TenacityTransport(policy, httpx2.AsyncHTTPTransport(proxy=proxy)) if proxy else None
        for url, proxy in get_environment_proxies().items()
    }, timeout=httpx2.Timeout(600, connect=5))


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
            model = codex_model(settings.model, http_client, settings=native_settings)
        else:
            model = OpenAIChatModel(
                settings.model or "gpt-4.1", settings=native_settings,
                provider=OpenAIProvider(base_url=settings.base_url, api_key=settings.api_key or "not-configured", http_client=http_client()),
            )
    if isinstance(model, (OpenAIChatModel, OpenAIResponsesModel)):
        model.client.max_retries = 0
    return model


async def invoke(
    agent: Agent[D, T], prompt: str | dict[str, Any],
    *, model: Model, on_delta: Callable[[TextUpdate], None] | None = None, **kwargs: Any,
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
                model.directory = Path(resources.enter_context(TemporaryDirectory(prefix="ming-pi-")))
        if isinstance(prompt, dict):
            prompt = json.dumps(prompt, ensure_ascii=False)
        kwargs.setdefault("usage_limits", UsageLimits(request_limit=None))
        if on_delta is None:
            return await agent.run(prompt, model=model, **kwargs)
        # The screen consumes framework events. Closing the consumer disconnects
        # delivery even when a provider raises while unwinding cancellation.
        async with agent.run_stream_events(prompt, model=model, **kwargs) as stream:
            started: set[int] = set()
            async for event in stream:
                if isinstance(event, AgentRunResultEvent):
                    return event.result
                if isinstance(event, PartStartEvent) and isinstance(event.part, TextPart):
                    on_delta({"replace": event.part.content} if event.index in started else event.part.content)
                    started.add(event.index)
                elif isinstance(event, PartDeltaEvent) and isinstance(event.delta, TextPartDelta):
                    on_delta(event.delta.content_delta)
                elif isinstance(event, PartEndEvent) and event.next_part_kind is None:
                    started.clear()
        raise AssertionError("agent stream ended without a result")


async def gather_or_raise(*awaitables: Awaitable[T]) -> list[T]:
    """Run the awaitables; the first failure is the result, not a swallowed one."""
    results = await asyncio.gather(*awaitables, return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException):
            raise result
    return cast(list[T], results)
