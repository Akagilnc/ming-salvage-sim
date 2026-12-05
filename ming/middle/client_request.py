"""Request lifetime and recovery for the two configured HTTP clients."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, cast

from httpx2 import LocalProtocolError, NetworkError, RemoteProtocolError, TimeoutException, UnsupportedProtocol
from openai import APIConnectionError, APIError, APIStatusError
from pydantic_ai import Agent, ModelRequestNode, RunContext
from pydantic_ai.capabilities import AbstractCapability, AgentNode, NodeResult
from pydantic_ai.capabilities.abstract import WrapModelRequestHandler
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.messages import ModelResponse
from pydantic_ai.models import Model, ModelRequestContext
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.providers.openai_codex import OpenAICodexProvider

TRANSIENT_TRANSPORT = (NetworkError, TimeoutException, RemoteProtocolError)


@dataclass
class ClientRequest(AbstractCapability[Any]):
    failures: int = 0

    @classmethod
    def for_client(cls, ctx: RunContext[Any]) -> ClientRequest | None:
        model = cast(Model, ctx.model)  # Agent runs here use request/response models, not realtime sessions.
        return cls() if isinstance(model.provider, (OpenAIProvider, OpenAICodexProvider)) else None

    async def wrap_model_request(self, ctx: RunContext[Any], *, request_context: ModelRequestContext,
                                 handler: WrapModelRequestHandler) -> ModelResponse:
        model = request_context.model
        async with model:
            response = await handler(request_context)
        self.failures = 0  # The next inference (e.g. after a tool) has its own budget.
        reason = (response.provider_details or {}).get("finish_reason")
        if reason not in ("stop", "tool_calls", "function_call", "completed") or response.finish_reason == "content_filter":
            raise ModelAPIError(model.model_name, f"Provider did not complete the response: {reason or 'missing finish reason'}.")
        return response

    async def on_node_run_error(self, ctx: RunContext[Any], *, node: AgentNode[Any], error: Exception) -> NodeResult[Any]:
        if (not Agent.is_model_request_node(node) or not isinstance(error, ModelAPIError)
                or not wire_failure(cast(Model, ctx.model), error)):
            raise error
        self.failures += 1
        if self.failures >= 3:
            raise error
        last = ctx.messages[-1]
        start = -1
        if isinstance(last, ModelResponse):
            if last.state != "interrupted" or last.text:
                raise error
            start = -2
        if ctx.messages[start] is not node.request:
            raise error
        await asyncio.sleep(5)
        # A request node appends its request. Replace only the failed tail, in this same run.
        del ctx.messages[start:]
        return ModelRequestNode(node.request)


def wire_failure(model: Model, error: ModelAPIError) -> bool:
    cause = error.__cause__
    if isinstance(cause, APIConnectionError):
        fault = cause.__cause__
        if isinstance(fault, LocalProtocolError):
            raise ModelAPIError(model.model_name, "LocalProtocolError: invalid HTTP request.") from None
        if isinstance(fault, UnsupportedProtocol):
            raise ModelAPIError(model.model_name, str(fault)) from error
        if not isinstance(fault, TRANSIENT_TRANSPORT):
            return False
        try:
            request = fault.request
        except RuntimeError:
            return False
    elif isinstance(cause, APIError):
        match cause:
            case APIStatusError():
                status = cause.status_code
            case APIError(body={"code": int() as code}) if type(cause) is APIError:
                status = code
            case _:
                return False
        if status != 408 and not 500 <= status < 600:
            return False
        request = cause.request
    else:
        return False
    endpoint = "responses" if isinstance(model.provider, OpenAICodexProvider) else "chat/completions"
    return request.method == "POST" and str(request.url) == f"{model.base_url}{endpoint}"
