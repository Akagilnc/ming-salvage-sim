"""One inference request, below the agent's message, tool and result hooks."""

from collections.abc import AsyncGenerator, AsyncIterable, AsyncIterator, Awaitable, Callable
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass
from functools import wraps
from typing import Any, Never, cast

from httpx2 import LocalProtocolError, NetworkError, RemoteProtocolError, TimeoutException, UnsupportedProtocol
from openai import APIConnectionError, APIError, APIStatusError, AsyncAPIResponse, AsyncStream
from openai._constants import RAW_RESPONSE_HEADER
from openai._streaming import ServerSentEvent
from openai.types.chat import ChatCompletionChunk
from openai.types.chat.chat_completion_chunk import ChoiceDelta
from openai.types.responses import ResponseStreamEvent
from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.messages import (
    AgentStreamEvent, ModelMessage, ModelResponse, ModelResponseStreamEvent, PartDeltaEvent, PartStartEvent, TextPart, TextPartDelta,
)
from pydantic_ai.models import CompletedStreamedResponse, Model, ModelRequestParameters, StreamedResponse
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.models.openai_codex import OpenAICodexModel
from pydantic_ai.settings import ModelSettings
from tenacity import AsyncRetrying, AttemptManager, retry_if_exception, stop_after_attempt, wait_fixed

LIVE_TEXT_ID = "ming_live_text"
TRANSIENT_TRANSPORT = (NetworkError, TimeoutException, RemoteProtocolError)

TextUpdate = str | dict[str, str]
Delivery = Callable[[TextUpdate], str | None]


@dataclass(kw_only=True)
class LiveText(AbstractCapability[Any]):
    """The local receiver for this run, independent of provider settings."""

    send: Delivery
    id: str | None = LIVE_TEXT_ID

    async def stream_text(self, ctx: RunContext[Any], events: AsyncIterable[AgentStreamEvent]) -> None:
        if isinstance(ctx.model, ClientRequest):
            return  # The adapter already displayed the response live.
        await present(events, self.send)


async def present(events: AsyncIterable[AgentStreamEvent | ModelResponse], send: Delivery | None,
                  attempt: AttemptManager | None = None) -> ModelResponse | None:
    started: set[int] = set()
    checkpoint = None
    source = aiter(events)
    while True:
        try:
            event = await anext(source)
        except StopAsyncIteration:
            return None
        except Exception as error:
            if send is not None and checkpoint is not None:
                send({"replace": checkpoint})
            if attempt is None:
                raise
            attempt.retry_state.set_exception((type(error), error, error.__traceback__))
            return None
        if isinstance(event, ModelResponse):
            return event
        if isinstance(event, PartStartEvent) and isinstance(event.part, TextPart):
            update = {"replace": event.part.content} if event.index in started else event.part.content
            started.add(event.index)
        elif isinstance(event, PartDeltaEvent) and isinstance(event.delta, TextPartDelta):
            update = event.delta.content_delta
        else:
            continue
        # UI code is outside the provider read's exception boundary.
        if send is not None:
            previous = send(update)
            if checkpoint is None:
                checkpoint = previous


class IncompleteResponse(ModelAPIError):
    """The inference stream ended before the response completed."""


class ClientRequest(Model):
    endpoint: str

    def attempts(self) -> AsyncRetrying:
        def wire_failure(error: BaseException) -> bool:
            if isinstance(error, IncompleteResponse):
                return True
            cause = error.__cause__ if isinstance(error, ModelAPIError) else error
            if isinstance(cause, APIConnectionError):
                cause = cause.__cause__
                if isinstance(cause, LocalProtocolError):
                    # The rejected Authorization header can appear in the chained traceback.
                    raise ModelAPIError(self.model_name, "LocalProtocolError: invalid HTTP request.") from None
                if isinstance(cause, UnsupportedProtocol):
                    raise ModelAPIError(self.model_name, str(cause)) from error
            if isinstance(cause, APIError):
                match cause:
                    case APIStatusError():
                        status = cause.status_code
                    # After HTTP 200, the SDK raises plain APIError for an error event.
                    case APIError(body={"code": int() as code}) if type(cause) is APIError:
                        status = code
                    case _:
                        return False
                if not 500 <= status < 600:
                    return False
                request = cause.request
            elif isinstance(cause, TRANSIENT_TRANSPORT):
                # HTTPX associates the request with real send/body-read failures.
                # The same exception class from local preparation is not evidence.
                try:
                    request = cause.request
                except RuntimeError:
                    return False
            else:
                return False
            return request.method == "POST" and str(request.url) == f"{self.base_url}{self.endpoint}"

        return AsyncRetrying(stop=stop_after_attempt(3), wait=wait_fixed(5), retry=retry_if_exception(wire_failure), reraise=True)

    def completed(self, result: ModelResponse) -> ModelResponse:
        if result.state == "incomplete":
            raise IncompleteResponse(self.model_name, "Provider stream ended with an incomplete response.")
        # A fully received response can still be a provider-declared truncation.
        # Responses reports a successful terminal status even for tool rounds;
        # compatible Chat endpoints may instead finish with just [DONE].
        detail = (result.provider_details or {}).get("finish_reason")
        reason = result.finish_reason or ("incomplete" if isinstance(self, OpenAICodexModel) else detail)
        if reason in ("length", "content_filter", "error", "incomplete"):
            raise ModelAPIError(self.model_name, f"Provider did not complete the response: {detail or reason}.")
        return result

    async def request(self, messages: list[ModelMessage], model_settings: ModelSettings | None,
                      model_request_parameters: ModelRequestParameters) -> ModelResponse:
        provider = super()

        async def read() -> ModelResponse:
            return self.completed(await provider.request(messages, model_settings, model_request_parameters))

        async with self:
            return await self.attempts()(read)

    @asynccontextmanager
    async def request_stream(self, messages: list[ModelMessage], model_settings: ModelSettings | None,
                             model_request_parameters: ModelRequestParameters,
                             run_context: RunContext[Any] | None = None) -> AsyncGenerator[StreamedResponse]:
        live = run_context.capabilities.get(LIVE_TEXT_ID) if run_context is not None else None
        send = live.send if isinstance(live, LiveText) else None
        issue = super().request_stream

        async def read() -> AsyncGenerator[ModelResponseStreamEvent | ModelResponse]:
            async with issue(messages, model_settings, model_request_parameters, run_context) as stream:
                async for event in stream:
                    yield event
                result = self.completed(stream.get())
            yield result

        async with self:
            async for attempt in self.attempts():
                async with aclosing(read()) as parts:
                    result = await present(parts, send, attempt)
                if result is not None:
                    # The graph sees only the successful response (including tools).
                    yield CompletedStreamedResponse(result, model_request_parameters=model_request_parameters)
                    return


def stream_ended(stream: AsyncStream[Any], reason: str) -> Never:
    # Use the SDK's connection-failure boundary, retaining the request for retry classification.
    request = stream.response.request
    raise APIConnectionError(message=reason, request=request) from RemoteProtocolError(reason, request=request)


class ChatStream(AsyncStream[ChatCompletionChunk]):
    finished = False

    async def __aiter__(self) -> AsyncIterator[ChatCompletionChunk]:
        async for chunk in super().__aiter__():
            if chunk.choices and (choice := chunk.choices[0]).finish_reason:
                self.finished = True
                # A finish-only choice has no new parts. Let the framework carry
                # its reason into the ModelResponse instead of skipping a null delta.
                if not choice.delta:
                    choice.delta = ChoiceDelta()
            yield chunk

    async def _iter_events(self) -> AsyncIterator[ServerSentEvent]:
        try:
            async for event in super()._iter_events():
                yield event
        except APIConnectionError as error:
            # A failed tail read cannot undo an already decoded finish choice.
            if self.finished and isinstance(error.__cause__, TRANSIENT_TRANSPORT):
                return
            raise
        # The SDK stops pulling this iterator at [DONE]. A finish chunk is
        # sufficient too; a socket EOF by itself isn't an SSE completion.
        if not self.finished:
            stream_ended(self, "Chat stream ended before a finish reason or [DONE].")


class ResponsesStream(AsyncStream[ResponseStreamEvent]):
    async def __aiter__(self) -> AsyncIterator[ResponseStreamEvent]:
        async for event in super().__aiter__():
            yield event
            # The framework has consumed the entire terminal event, including
            # its usage, tool parts or failure detail. No tail read is needed.
            if event.type in ("response.completed", "response.incomplete", "response.failed"):
                return
        stream_ended(self, "Responses stream ended before a terminal event.")


def use_stream[F: Callable[..., Awaitable[Any]]](create: F, stream_type: type[AsyncStream[Any]]) -> F:
    @wraps(create)
    async def issue(self: Model, messages: list[ModelMessage], stream: bool, model_settings: ModelSettings,
                    model_request_parameters: ModelRequestParameters) -> Any:
        if stream:
            headers = {**model_settings.get("extra_headers", {}), RAW_RESPONSE_HEADER: "stream"}
            model_settings = {**model_settings, "extra_headers": headers}
        response = await create(self, messages, stream, model_settings, model_request_parameters)
        if isinstance(response, AsyncAPIResponse):
            return await response.parse(to=stream_type)
        return response

    return cast(F, issue)


class ChatRequest(ClientRequest, OpenAIChatModel):
    endpoint = "chat/completions"
    _completions_create = use_stream(OpenAIChatModel._completions_create, ChatStream)


class CodexRequest(ClientRequest, OpenAICodexModel):
    endpoint = "responses"
    _responses_create = use_stream(OpenAICodexModel._responses_create, ResponsesStream)
