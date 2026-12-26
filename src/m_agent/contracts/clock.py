"""Unified physical clock and scheduling context protocols."""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Coroutine
from typing import Any, Protocol


class CancelHandle(Protocol):
    """Handle returned by scheduled callbacks or spawned background tasks."""

    def cancel(self) -> None: ...


class RuntimeContext(Protocol):
    """Unified physical time, timer scheduling, and clock-aware coroutine context.

    Both VirtualClock and RealTimeAsyncClock implement this contract so core and
    subsystems never read naked wall-clock time (INV-2).
    """

    def now_ms(self) -> int:
        """Return monotonically non-decreasing physical time in integer milliseconds."""
        ...

    def schedule_at(self, target_ms: int, callback: Callable[[], None]) -> CancelHandle:
        """Schedule a one-shot callback at the given monotonic timestamp."""
        ...

    def notify_signal_changed(self) -> None:
        """Notify the container that a signal was added or mutated (e.g. kappa <- 0)."""
        ...

    def spawn(self, coro: Coroutine[Any, Any, Any]) -> CancelHandle:
        """Spawn a background coroutine driven by the runtime clock."""
        ...

    def sleep(self, ms: int) -> Awaitable[None]:
        """Clock-aware sleep; the only legal wait primitive for subsystem coroutines."""
        ...
