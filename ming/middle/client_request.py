"""Inference request entry, before the framework starts consuming a response."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from httpx2 import LocalProtocolError, NetworkError, RemoteProtocolError, TimeoutException, UnsupportedProtocol
from openai import APIConnectionError, APIError, APIStatusError
from pydantic_ai import RunContext
from pydantic_ai.capabilities import Hooks
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model, ModelRequestContext, ModelRequestParameters, StreamedResponse
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.models.openai_codex import OpenAICodexModel
from pydantic_ai.settings import ModelSettings
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_fixed

TRANSIENT_TRANSPORT = (NetworkError, TimeoutException, RemoteProtocolError)


class ClientRequest(Model):
    endpoint: str

    def attempts(self) -> AsyncRetrying:
        def wire_failure(error: BaseException) -> bool:
            cause = error.__cause__ if isinstance(error, ModelAPIError) else error
            if isinstance(cause, APIConnectionError):
                cause = cause.__cause__
                if isinstance(cause, LocalProtocolError):
                    raise ModelAPIError(self.model_name, "LocalProtocolError: invalid HTTP request.") from None
                if isinstance(cause, UnsupportedProtocol):
                    raise ModelAPIError(self.model_name, str(cause)) from error
            if isinstance(cause, APIError):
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
            elif isinstance(cause, TRANSIENT_TRANSPORT):
                try:
                    request = cause.request
                except RuntimeError:
                    return False
            else:
                return False
            return request.method == "POST" and str(request.url) == f"{self.base_url}{self.endpoint}"

        return AsyncRetrying(stop=stop_after_attempt(3), wait=wait_fixed(5), retry=retry_if_exception(wire_failure), reraise=True)

    async def request(self, messages: list[ModelMessage], model_settings: ModelSettings | None,
                      model_request_parameters: ModelRequestParameters) -> ModelResponse:
        async with self:
            return await self.attempts()(super().request, messages, model_settings, model_request_parameters)

    @asynccontextmanager
    async def request_stream(self, messages: list[ModelMessage], model_settings: ModelSettings | None,
                             model_request_parameters: ModelRequestParameters,
                             run_context: RunContext[Any] | None = None) -> AsyncGenerator[StreamedResponse]:
        async with self, AsyncExitStack() as resources:
            open_stream = super().request_stream

            async def begin() -> StreamedResponse:
                return await resources.enter_async_context(open_stream(messages, model_settings, model_request_parameters, run_context))

            yield await self.attempts()(begin)


class ChatRequest(ClientRequest, OpenAIChatModel):
    endpoint = "chat/completions"


class CodexRequest(ClientRequest, OpenAICodexModel):
    endpoint = "responses"


client_results = Hooks()


@client_results.on.after_model_request
def completed(ctx: RunContext[Any], *, request_context: ModelRequestContext, response: ModelResponse) -> ModelResponse:
    if isinstance(request_context.model, ClientRequest):
        reason = (response.provider_details or {}).get("finish_reason")
        if reason not in ("stop", "tool_calls", "function_call", "completed") or response.finish_reason == "content_filter":
            raise ModelAPIError(request_context.model.model_name, f"Provider did not complete the response: {reason or 'missing finish reason'}.")
    return response
