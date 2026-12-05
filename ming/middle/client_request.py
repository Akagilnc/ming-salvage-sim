"""Request lifetime and recovery for the two configured HTTP clients."""

from dataclasses import dataclass
from typing import Any

from httpx2 import LocalProtocolError, NetworkError, RemoteProtocolError, TimeoutException, UnsupportedProtocol
from openai import APIConnectionError, APIError, APIStatusError
from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.capabilities.abstract import WrapModelRequestHandler
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model, ModelRequestContext
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.providers.openai_codex import OpenAICodexProvider

TRANSIENT_TRANSPORT = (NetworkError, TimeoutException, RemoteProtocolError)


@dataclass
class ClientRequest(AbstractCapability[Any]):
    model: Model | None = None
    failures: int = 0
    history: list[ModelMessage] | None = None

    async def wrap_model_request(self, ctx: RunContext[Any], *, request_context: ModelRequestContext,
                                 handler: WrapModelRequestHandler) -> ModelResponse:
        model = request_context.model
        if not isinstance(model.provider, (OpenAIProvider, OpenAICodexProvider)):
            return await handler(request_context)
        self.model = model
        async with model:
            response = await handler(request_context)
        self.model = None
        self.failures = 0  # The next inference (e.g. after a tool) has its own budget.
        reason = (response.provider_details or {}).get("finish_reason")
        if reason not in ("stop", "tool_calls", "function_call", "completed") or response.finish_reason == "content_filter":
            raise ModelAPIError(model.model_name, f"Provider did not complete the response: {reason or 'missing finish reason'}.")
        return response

    def retry(self, error: BaseException) -> bool:
        if self.model is None or not isinstance(error, ModelAPIError) or not wire_failure(self.model, error) or not self.history:
            return False
        last = self.history[-1]
        if isinstance(last, ModelResponse):
            if last.state != "interrupted" or last.text:
                return False
            # An interrupted response isn't a new turn to validate. Keep the request and tool results.
            self.history = self.history[:-1]
        self.failures += 1
        return self.failures < 3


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
