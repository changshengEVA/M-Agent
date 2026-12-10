"""Cooperative deadlines shared by the host, subsystems and test adapters."""
from __future__ import annotations

import asyncio
import math
from datetime import datetime, timedelta, timezone


class ManualClock:
    """Advance explicitly; advancing time never waits for business work to finish."""
    def __init__(self, start: datetime | None = None, value: float = 0.0):
        self.start = start or datetime(2026, 9, 12, tzinfo=timezone.utc)
        if self.start.utcoffset() is None or not math.isfinite(value):
            raise ValueError("An aware time and finite monotonic value are required")
        self.value = value
        self._sleepers: dict[asyncio.Future, float] = {}

    def now(self):
        return self.start + timedelta(seconds=self.value)

    def monotonic(self):
        return self.value

    def advance(self, seconds: float):
        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError("Clock advances must be finite and nonnegative")
        self.value += seconds
        for future, deadline in tuple(self._sleepers.items()):
            if deadline <= self.value + 1e-9 and not future.done():
                future.set_result(None)

    async def sleep(self, seconds: float):
        if seconds <= 0:
            await asyncio.sleep(0)
            return
        future = asyncio.get_running_loop().create_future()
        self._sleepers[future] = self.value + seconds
        try:
            await future
        finally:
            self._sleepers.pop(future, None)


async def sleep(clock, seconds: float):
    await getattr(clock, "sleep", asyncio.sleep)(seconds)


async def wait_for(clock, awaitable, timeout: float):
    """Cancel only the supplied waiter. Owners pass shield(task) for owned work."""
    if not hasattr(clock, "sleep"):
        return await asyncio.wait_for(awaitable, timeout)
    waiter = asyncio.ensure_future(awaitable)
    timer = asyncio.create_task(sleep(clock, timeout))
    try:
        done, _ = await asyncio.wait((waiter, timer), return_when=asyncio.FIRST_COMPLETED)
        if waiter in done or waiter.done():
            return waiter.result()
        raise asyncio.TimeoutError
    finally:
        for task in (waiter, timer):
            if not task.done():
                task.cancel()
        await asyncio.gather(waiter, timer, return_exceptions=True)
