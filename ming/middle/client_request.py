"""Request lifetime and recovery for the two configured HTTP clients."""

from __future__ import annotations

from typing import Any, cast

from pydantic_ai import RunContext
from pydantic_ai.capabilities import TRANSIENT_MODEL_ERRORS, AbstractCapability, CombinedCapability, RetryOnModelErrors
from pydantic_ai.capabilities.abstract import WrapModelRequestHandler
from pydantic_ai.exceptions import ModelAPIError, ModelRateLimitError
from pydantic_ai.messages import ModelResponse
from pydantic_ai.models import Model, ModelRequestContext
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.providers.openai_codex import OpenAICodexProvider

RETRY_ON = tuple(category for category in TRANSIENT_MODEL_ERRORS if not issubclass(category, ModelRateLimitError))


class ClientRequest(AbstractCapability[Any]):
    @classmethod
    def for_client(cls, ctx: RunContext[Any]) -> AbstractCapability[Any] | None:
        model = cast(Model, ctx.model)  # Agent runs here use request/response models, not realtime sessions.
        if not isinstance(model.provider, (OpenAIProvider, OpenAICodexProvider)):
            return None
        return CombinedCapability([cls(), RetryOnModelErrors(
            retry_on=RETRY_ON, max_attempts=3, initial_delay=5, max_delay=5,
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
