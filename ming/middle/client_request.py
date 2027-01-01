"""Record game calls and retry transient HTTP failures."""

import json
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import partial
from time import time
from typing import Any, cast

from httpx2 import Request
from openai import DefaultAsyncHttpxClient
from pydantic_ai import AgentRun, RunContext
from pydantic_ai.messages import ModelResponse
from pydantic_ai.capabilities import AbstractCapability, Hooks, RetryOnModelErrors
from pydantic_ai.exceptions import ModelConnectionError, ModelEmptyResponseError, ModelServerError, ModelUnavailableError
from pydantic_ai.models import Model, ModelRequestContext
from pydantic_ai.providers.claude_agent import ClaudeAgentProvider
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.providers.openai_codex import OpenAICodexProvider
from pydantic_core import to_json


BACKENDS: dict[type[Any], str] = {OpenAIProvider: "api", OpenAICodexProvider: "codex", ClaudeAgentProvider: "claude-cli"}


@dataclass
class Call:
    start: float = field(default_factory=time)
    ctx: RunContext[Any] | None = None
    request: Request | None = None
    context: ModelRequestContext | None = None
    backend: str = ""

    def record(self, start: float, **fields: Any) -> None:
        if self.ctx and self.ctx.agent and (court := getattr(self.ctx.deps, "court", None)):
            with court.db_path.with_suffix(".calls.jsonl").open("a", encoding="utf-8") as file:
                file.write(json.dumps(dict(start=start, end=time(), call=self.ctx.agent.name, **fields), ensure_ascii=False) + "\n")

    def finish(self, run: AgentRun[Any, Any], kind: Any, error: BaseException | None, tb: Any) -> None:
        if not self.backend:
            return
        last = next((m for m in reversed(run.new_messages()) if isinstance(m, ModelResponse)), None)
        output = (last.text or [dict(name=t.tool_name, arguments=t.args) for t in last.tool_calls]) if last else None
        sent = self.request.content.decode() if self.request else None
        if self.context and self.backend == "claude-cli":  # Claude Code sends the HTTP request, so record what it is given.
            sent = to_json(dict(model=self.context.model.model_name, settings=self.context.model_settings,
                                parameters=self.context.model_request_parameters, messages=run.all_messages())).decode()
        token = self.request.headers.get("authorization", "").removeprefix("Bearer ") if self.request else ""
        failure = f"{kind.__name__}: {error}" if error else None
        self.record(self.start, backend=self.backend, session_id=run.conversation_id,
                    input=sent, output=output,
                    error=failure.replace(token, "[redacted]") if failure and token else failure)


current_run = ContextVar[Call]("current_run")


async def first_request(request: Request) -> None:
    call = current_run.get()
    if call.request is None and request.url.path.endswith(("/responses", "/chat/completions")):
        call.request = request


async def first_context(ctx: RunContext[Any], context: ModelRequestContext) -> ModelRequestContext:
    call = current_run.get()
    call.context = call.context or context
    return context


client_record = Hooks[Any](before_model_request=first_context)
CallClient = partial(DefaultAsyncHttpxClient, event_hooks={"request": [first_request]})


def client_retry(ctx: RunContext[Any]) -> AbstractCapability[Any] | None:
    current_run.get().ctx = ctx
    model = cast(Model, ctx.model)  # Agent runs here use request/response models, not realtime sessions.
    backend = BACKENDS.get(type(model.provider))
    if backend is None:
        return None
    current_run.get().backend = backend
    return RetryOnModelErrors(
        # The transient defaults except 429, which is not retried.
        retry_on=(ModelUnavailableError, ModelServerError, ModelConnectionError, ModelEmptyResponseError),
        max_attempts=3, initial_delay=5, max_delay=5,
    )
