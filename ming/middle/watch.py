"""Restart one month call that shows no activity (ADR 0167); other calls are never timed."""

import asyncio
from collections.abc import Awaitable, Callable

from ming.middle.client_request import current_run

SILENCE = 60
ATTEMPTS = 3


def touch() -> None:
    """Any raw line or stream event from the model counts as activity."""
    call = current_run.get(None)
    if call and call.ctx and (watch := getattr(call.ctx.deps, "watch", None)):
        watch.reschedule()


class Watch:
    """One call at a time. An unarmed watch waits for ever until the player presses."""

    def __init__(self, stalled: Callable[[], None], *, ended: Callable[[], None], armed: bool) -> None:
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
        raise AssertionError("unreachable")
