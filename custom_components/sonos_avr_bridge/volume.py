"""Volume mapping and loop suppression. Pure logic: no Home Assistant imports."""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from time import monotonic

from .profiles import AvrProfile

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class VolumeMap:
    """Linear map between the Sonos slider (0..100) and an AVR range in display units.

    Sonos 0 -> ``low``, Sonos 100 -> ``high``. The AVR can still be turned
    outside the range by its own knob; such values pin the Sonos slider to 0
    or 100 rather than being forced back.
    """

    profile: AvrProfile
    low: float
    high: float

    def sonos_to_avr(self, sonos: int) -> float:
        """Sonos volume (0..100) -> AVR display units, quantized."""
        sonos = min(100, max(0, sonos))
        return self.profile.quantize(self.low + (self.high - self.low) * sonos / 100)

    def avr_to_sonos(self, display: float) -> int:
        """AVR display units -> Sonos volume (0..100)."""
        span = self.high - self.low
        if span <= 0:
            return 0
        return min(100, max(0, round((display - self.low) / span * 100)))


@dataclass(slots=True)
class EchoGuard[T]:
    """Remembers values we recently commanded a device to, so its reports of them are ignored.

    A plain "ignore the other side for N seconds" debounce drops genuine changes
    that happen during the window, and does not stop ping-pong caused by
    rounding. Matching on value is exact about what is an echo. Expectations are
    kept (not consumed) until they expire, because devices often report the same
    value more than once, and a fast slider drag produces echoes of several
    intermediate values.
    """

    window: float
    matches: Callable[[T, T], bool]
    clock: Callable[[], float] = monotonic
    _expected: deque[tuple[float, T]] = field(default_factory=deque)

    def expect(self, value: T) -> None:
        """Record that we have just commanded ``value``."""
        self._expected.append((self.clock() + self.window, value))

    def is_echo(self, value: T) -> bool:
        """Is ``value`` a report of something we commanded recently?"""
        now = self.clock()
        while self._expected and self._expected[0][0] < now:
            self._expected.popleft()
        return any(self.matches(value, v) for _, v in self._expected)

    def clear(self) -> None:
        """Forget all expectations."""
        self._expected.clear()


class LatestWinsSender[T]:
    """Serializes commands to one device, keeping only the newest pending value.

    Dragging the Sonos slider produces a burst of events. Sending each one to a
    receiver that takes ~100 ms per command builds a backlog that keeps
    changing the volume after the user has stopped. Here, while a command is in
    flight, newer values overwrite the pending one, so at most one command is
    queued.
    """

    def __init__(
        self,
        name: str,
        send: Callable[[T], Awaitable[None]],
        spawn: Callable[[Awaitable[None]], asyncio.Future[None]],
    ) -> None:
        self._name = name
        self._send = send
        self._spawn = spawn
        self._pending: T | None = None
        self._has_pending = False
        self._worker: asyncio.Future[None] | None = None

    def submit(self, value: T) -> None:
        """Queue ``value`` for sending, replacing any value not yet sent."""
        self._pending, self._has_pending = value, True
        if self._worker is None or self._worker.done():
            self._worker = self._spawn(self._drain())

    async def _drain(self) -> None:
        while self._has_pending:
            value, self._pending, self._has_pending = self._pending, None, False
            try:
                await self._send(value)  # type: ignore[arg-type]
            except Exception:
                _LOGGER.exception("%s: failed to send %r", self._name, value)

    def cancel(self) -> None:
        """Drop the pending value and stop the worker."""
        self._pending, self._has_pending = None, False
        if self._worker is not None and not self._worker.done():
            self._worker.cancel()
