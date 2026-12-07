"""Transport retry for the two configured HTTP clients."""

from __future__ import annotations

from typing import Any, cast

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability, RetryOnModelErrors
from pydantic_ai.exceptions import ModelConnectionError, ModelEmptyResponseError, ModelServerError, ModelUnavailableError
from pydantic_ai.models import Model
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.providers.openai_codex import OpenAICodexProvider


def client_retry(ctx: RunContext[Any]) -> AbstractCapability[Any] | None:
    model = cast(Model, ctx.model)  # Agent runs here use request/response models, not realtime sessions.
    if not isinstance(model.provider, (OpenAIProvider, OpenAICodexProvider)):
        return None
    return RetryOnModelErrors(
        # The transient defaults except 429, which is not retried.
        retry_on=(ModelUnavailableError, ModelServerError, ModelConnectionError, ModelEmptyResponseError),
        max_attempts=3, initial_delay=5, max_delay=5,
    )
