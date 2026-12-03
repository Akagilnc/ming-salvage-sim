"""One inference request, below the agent's message, tool and result hooks."""

from collections.abc import AsyncGenerator, AsyncIterable, AsyncIterator, Callable
from contextlib import aclosing, asynccontextmanager
from contextvars import ContextVar
from typing import Any, Literal, overload

from httpx2 import LocalProtocolError, NetworkError, RemoteProtocolError, TimeoutException, UnsupportedProtocol
from openai import APIConnectionError, APIError, APIStatusError, AsyncAPIResponse, AsyncStream
from openai._constants import RAW_RESPONSE_HEADER
from openai._streaming import ServerSentEvent
from openai.types.chat import ChatCompletion, ChatCompletionChunk
from openai.types.chat.chat_completion_chunk import ChoiceDelta
from pydantic_ai import RunContext
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.messages import (
    AgentStreamEvent, ModelMessage, ModelResponse, ModelResponseStreamEvent, PartDeltaEvent, PartStartEvent, TextPart, TextPartDelta,
)
from pydantic_ai.models import CompletedStreamedResponse, Model, ModelRequestParameters, StreamedResponse
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIChatModelSettings
from pydantic_ai.models.openai_codex import OpenAICodexModel
from pydantic_ai.settings import ModelSettings
from tenacity import AsyncRetrying, AttemptManager, retry_if_exception, stop_after_attempt, wait_fixed

TRANSIENT_TRANSPORT = (NetworkError, TimeoutException, RemoteProtocolError)

TextUpdate = str | dict[str, str]
Delivery = Callable[[TextUpdate], str | None]
delivery: ContextVar[Delivery | None] = ContextVar("delivery", default=None)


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
        send = delivery.get()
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
            raise RemoteProtocolError("Chat stream ended before a finish reason or [DONE].", request=self.response.request)


class ChatRequest(ClientRequest, OpenAIChatModel):
    endpoint = "chat/completions"

    @overload
    async def _completions_create(self, messages: list[ModelMessage], stream: Literal[True], model_settings: OpenAIChatModelSettings,
                                  model_request_parameters: ModelRequestParameters) -> AsyncStream[ChatCompletionChunk]: ...

    @overload
    async def _completions_create(self, messages: list[ModelMessage], stream: Literal[False], model_settings: OpenAIChatModelSettings,
                                  model_request_parameters: ModelRequestParameters) -> ChatCompletion | ModelResponse: ...

    async def _completions_create(self, messages: list[ModelMessage], stream: bool, model_settings: OpenAIChatModelSettings,
                                  model_request_parameters: ModelRequestParameters) -> AsyncStream[ChatCompletionChunk] | ChatCompletion | ModelResponse:
        if not stream:
            return await super()._completions_create(messages, False, model_settings, model_request_parameters)
        # Request the SDK's unparsed streaming response so parse(to=...) creates
        # the terminal-aware stream as the original stream, with one decoder.
        headers = {**model_settings.get("extra_headers", {}), RAW_RESPONSE_HEADER: "stream"}
        raw = await super()._completions_create(messages, True, {**model_settings, "extra_headers": headers}, model_request_parameters)
        assert isinstance(raw, AsyncAPIResponse)
        return await raw.parse(to=ChatStream)


class CodexRequest(ClientRequest, OpenAICodexModel):
    endpoint = "responses"
