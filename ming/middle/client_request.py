"""Request lifetime and recovery for the two configured HTTP clients."""

from __future__ import annotations

from functools import partial
from typing import Any, cast

from httpx2 import LocalProtocolError, NetworkError, RemoteProtocolError, TimeoutException, UnsupportedProtocol
from openai import APIConnectionError, APIError, APIStatusError
from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability, CombinedCapability, RetryOnModelErrors
from pydantic_ai.capabilities.abstract import WrapModelRequestHandler
from pydantic_ai.exceptions import ModelAPIError, ModelEmptyResponseError, ModelServerError
from pydantic_ai.messages import ModelResponse
from pydantic_ai.models import Model, ModelRequestContext
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.providers.openai_codex import OpenAICodexProvider

TRANSIENT_TRANSPORT = (NetworkError, TimeoutException, RemoteProtocolError)


class ClientRequest(AbstractCapability[Any]):
    @classmethod
    def for_client(cls, ctx: RunContext[Any]) -> AbstractCapability[Any] | None:
        model = cast(Model, ctx.model)  # Agent runs here use request/response models, not realtime sessions.
        if not isinstance(model.provider, (OpenAIProvider, OpenAICodexProvider)):
            return None
        return CombinedCapability([cls(), RetryOnModelErrors(
            retry_on=partial(wire_failure, model), max_attempts=3, initial_delay=5, max_delay=5,
        )])

    async def wrap_model_request(self, ctx: RunContext[Any], *, request_context: ModelRequestContext,
                                 handler: WrapModelRequestHandler) -> ModelResponse:
        model = request_context.model
        async with model:
            response = await handler(request_context)
        reason = (response.provider_details or {}).get("finish_reason")
        if reason not in ("stop", "tool_calls", "function_call", "completed") or response.finish_reason == "content_filter":
            raise ModelAPIError(model.model_name, f"Provider did not complete the response: {reason or 'missing finish reason'}.")
        return response


def wire_failure(model: Model, error: Exception) -> bool:
    cause = error.__cause__ if isinstance(error, ModelAPIError) else None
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
        # Early stream failures can be classified by the framework without an SDK cause.
        return cause is None and isinstance(error, (ModelServerError, ModelEmptyResponseError))
    endpoint = "responses" if isinstance(model.provider, OpenAICodexProvider) else "chat/completions"
    return request.method == "POST" and str(request.url) == f"{model.base_url}{endpoint}"
