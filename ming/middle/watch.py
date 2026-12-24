"""Restart one month call that shows no activity (ADR 0167); other calls are never timed."""

import asyncio
from collections.abc import Awaitable, Callable
from contextvars import ContextVar

SILENCE = 20
ATTEMPTS = 4

_current: ContextVar["Watch | None"] = ContextVar("watch", default=None)


def touch() -> None:
    """Any raw line or stream event from the model counts as activity."""
    if watch := _current.get():
        watch.reschedule()


def watched() -> bool:
    return _current.get() is not None


class Watch:
    """One call at a time. An unarmed watch waits for ever until the player presses."""

    def __init__(
        self, stalled: Callable[[], None] = lambda: None, *, ended: Callable[[], None] = lambda: None, armed: bool = True,
    ) -> None:
        self.stalled, self.ended = stalled, ended
        self.armed = armed
        self.timer: asyncio.Timeout | None = None

    def arm(self) -> None:
        self.armed = True
        self.reschedule()

    def reschedule(self) -> None:
        if self.armed and self.timer is not None and not self.timer.expired():
            self.timer.reschedule(asyncio.get_running_loop().time() + SILENCE)

    async def run[T](self, call: Callable[[], Awaitable[T]]) -> T:
        """The factory rebuilds its input, so what already landed is not asked for twice."""
        try:
            return await self.attempts(call)
        finally:
            self.ended()

    async def attempts[T](self, call: Callable[[], Awaitable[T]]) -> T:
        for attempt in range(ATTEMPTS):
            token = _current.set(self)
            try:
                async with asyncio.timeout(None) as timer:
                    self.timer = timer
                    self.reschedule()
                    return await call()
            except TimeoutError as error:
                if self.timer is None or not self.timer.expired():
                    raise
                if attempt == ATTEMPTS - 1:
                    raise TimeoutError(f"模型连续 {ATTEMPTS} 次、每次 {SILENCE} 秒没有动静") from error
                self.stalled()
            finally:
                self.timer = None
                _current.reset(token)
        raise AssertionError("unreachable")
