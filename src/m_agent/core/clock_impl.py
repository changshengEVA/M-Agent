"""VirtualClock and RealTimeAsyncClock implementations.

This is the ONLY module in m_agent.core/subsystems permitted to read real wall/loop time (INV-2).
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
import heapq
from typing import Any


class _Sleep:
    """Clock-aware sleep awaitable consumed by VirtualClock coroutine driver."""

    __slots__ = ("ms",)

    def __init__(self, ms: int) -> None:
        self.ms = max(0, int(ms))

    def __await__(self):
        yield self
        return None


class _EventHandle:
    """Cancellable handle for a scheduled callback in a clock heap."""

    __slots__ = ("cancelled", "callback")

    def __init__(self, callback: Callable[[], None]) -> None:
        self.cancelled = False
        self.callback = callback

    def cancel(self) -> None:
        self.cancelled = True


class _VirtualTask:
    """Single-threaded coroutine driver scheduled entirely on VirtualClock."""

    def __init__(
        self,
        clock: VirtualClock,
        coro: Coroutine[Any, Any, Any],
        on_error: Callable[[BaseException], None] | None,
    ) -> None:
        self._clock = clock
        self._coro = coro
        self._on_error = on_error
        self._handle: _EventHandle | None = None
        self._done = False
        self._cancelled = False
        self._handle = self._clock.schedule_at(self._clock.now_ms(), self._step)

    def _step(self) -> None:
        self._handle = None
        if self._done or self._cancelled:
            return
        try:
            yielded = self._coro.send(None)
        except StopIteration:
            self._done = True
            return
        except BaseException as exc:
            self._done = True
            if self._on_error is not None:
                self._on_error(exc)
            return

        if isinstance(yielded, _Sleep):
            target = self._clock.now_ms() + yielded.ms
            self._handle = self._clock.schedule_at(target, self._step)
        else:
            self._done = True
            try:
                self._coro.close()
            except Exception:
                pass
            err = RuntimeError("real async I/O is not supported under VirtualClock")
            if self._on_error is not None:
                self._on_error(err)
            else:
                raise err

    def cancel(self) -> None:
        if self._done or self._cancelled:
            return
        self._cancelled = True
        if self._handle is not None:
            self._handle.cancel()
            self._handle = None
        try:
            self._coro.close()
        except BaseException:
            pass


class VirtualClock:
    """Deterministic fast-forward clock for invariant testing and fixtures."""

    def __init__(
        self,
        start_ms: int = 0,
        *,
        on_task_error: Callable[[BaseException], None] | None = None,
    ) -> None:
        self._now_ms: int = int(start_ms)
        self._seq: int = 0
        self._heap: list[tuple[int, int, _EventHandle]] = []
        self._on_task_error = on_task_error

    def set_task_error_handler(self, handler: Callable[[BaseException], None] | None) -> None:
        self._on_task_error = handler

    def now_ms(self) -> int:
        return self._now_ms

    def schedule_at(self, target_ms: int, callback: Callable[[], None]) -> _EventHandle:
        clamped = max(self._now_ms, int(target_ms))
        handle = _EventHandle(callback)
        self._seq += 1
        heapq.heappush(self._heap, (clamped, self._seq, handle))
        return handle

    def sleep(self, ms: int) -> Awaitable[None]:
        return _Sleep(ms)

    def spawn(self, coro: Coroutine[Any, Any, Any]) -> _VirtualTask:
        return _VirtualTask(self, coro, self._on_task_error)

    def _prune_top(self) -> None:
        while self._heap and self._heap[0][2].cancelled:
            heapq.heappop(self._heap)

    def pending_count(self) -> int:
        return sum(1 for _, _, h in self._heap if not h.cancelled)

    def next_event_ms(self) -> int | None:
        self._prune_top()
        if not self._heap:
            return None
        return self._heap[0][0]

    def advance_to(self, target_ms: int) -> None:
        target = int(target_ms)
        if target < self._now_ms:
            raise ValueError(f"Cannot rewind VirtualClock from {self._now_ms} to {target}")
        while True:
            self._prune_top()
            if not self._heap or self._heap[0][0] > target:
                break
            ev_t, _, handle = heapq.heappop(self._heap)
            self._now_ms = ev_t
            handle.callback()
        self._now_ms = target

    def run_for(self, ms: int) -> None:
        self.advance_to(self._now_ms + max(0, int(ms)))


class _AsyncTaskHandle:
    """CancelHandle wrapper around an asyncio.Task."""

    __slots__ = ("_task",)

    def __init__(self, task: asyncio.Task[Any]) -> None:
        self._task = task

    def cancel(self) -> None:
        if not self._task.done():
            self._task.cancel()


class RealTimeAsyncClock:
    """Real-time asyncio clock with speed scaling, pause, and skip_to support.

    Maintains a single loop.call_later timer aimed at the earliest queued event.
    """

    def __init__(
        self,
        start_ms: int = 0,
        speed: float = 1.0,
        *,
        loop: asyncio.AbstractEventLoop | None = None,
        on_task_error: Callable[[BaseException], None] | None = None,
    ) -> None:
        self._loop = loop
        self._base_sim_ms: float = float(start_ms)
        self._base_real_s: float = self._read_real_s()
        self._speed: float = max(0.0, float(speed))
        self._override_now_ms: int | None = None
        self._seq: int = 0
        self._heap: list[tuple[int, int, _EventHandle]] = []
        self._timer: asyncio.TimerHandle | None = None
        self._on_task_error = on_task_error

    def _get_loop(self) -> asyncio.AbstractEventLoop:
        if self._loop is not None:
            return self._loop
        return asyncio.get_running_loop()

    def _read_real_s(self) -> float:
        try:
            loop = self._get_loop()
            return loop.time()
        except RuntimeError:
            return 0.0

    def set_task_error_handler(self, handler: Callable[[BaseException], None] | None) -> None:
        self._on_task_error = handler

    @property
    def speed(self) -> float:
        return self._speed

    def now_ms(self) -> int:
        if self._override_now_ms is not None:
            return self._override_now_ms
        if self._speed <= 0.0:
            return int(self._base_sim_ms)
        elapsed_s = max(0.0, self._read_real_s() - self._base_real_s)
        return int(self._base_sim_ms + elapsed_s * 1000.0 * self._speed)

    def _rebase(self, new_sim_ms: float) -> None:
        self._base_sim_ms = float(new_sim_ms)
        self._base_real_s = self._read_real_s()

    def _prune_top(self) -> None:
        while self._heap and self._heap[0][2].cancelled:
            heapq.heappop(self._heap)

    def _cancel_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _arm_timer(self) -> None:
        self._cancel_timer()
        if self._speed <= 0.0:
            return
        self._prune_top()
        if not self._heap:
            return
        target_ms = self._heap[0][0]
        now = self.now_ms()
        delay_s = max(0.0, (target_ms - now) / (1000.0 * self._speed))
        try:
            loop = self._get_loop()
        except RuntimeError:
            return
        self._timer = loop.call_later(delay_s, self._fire_due)

    def _fire_due(self) -> None:
        self._timer = None
        if self._speed <= 0.0:
            return
        limit_ms = self.now_ms()
        self._fire_until(limit_ms)
        self._arm_timer()

    def _fire_until(self, limit_ms: int) -> None:
        prev_override = self._override_now_ms
        try:
            while True:
                self._prune_top()
                if not self._heap or self._heap[0][0] > limit_ms:
                    break
                ev_t, _, handle = heapq.heappop(self._heap)
                self._override_now_ms = ev_t
                handle.callback()
        finally:
            self._override_now_ms = prev_override

    def schedule_at(self, target_ms: int, callback: Callable[[], None]) -> _EventHandle:
        clamped = max(self.now_ms(), int(target_ms))
        handle = _EventHandle(callback)
        self._seq += 1
        heapq.heappush(self._heap, (clamped, self._seq, handle))
        if self._override_now_ms is None:
            self._arm_timer()
        return handle

    def sleep(self, ms: int) -> Awaitable[None]:
        loop = self._get_loop()
        fut: asyncio.Future[None] = loop.create_future()
        target = self.now_ms() + max(0, int(ms))

        def _resolve() -> None:
            if not fut.done():
                fut.set_result(None)

        handle = self.schedule_at(target, _resolve)

        def _on_done(f: asyncio.Future[None]) -> None:
            if f.cancelled():
                handle.cancel()

        fut.add_done_callback(_on_done)
        return fut

    def spawn(self, coro: Coroutine[Any, Any, Any]) -> _AsyncTaskHandle:
        loop = self._get_loop()
        task = loop.create_task(coro)

        def _done(t: asyncio.Task[Any]) -> None:
            if t.cancelled():
                return
            exc = t.exception()
            if exc is not None and self._on_task_error is not None:
                self._on_task_error(exc)

        task.add_done_callback(_done)
        return _AsyncTaskHandle(task)

    def set_speed(self, speed: float) -> None:
        new_speed = max(0.0, float(speed))
        current_sim = self.now_ms()
        self._rebase(current_sim)
        self._speed = new_speed
        self._arm_timer()

    def skip_to(self, target_ms: int) -> None:
        target = int(target_ms)
        current_sim = self.now_ms()
        if target <= current_sim:
            return
        self._cancel_timer()
        self._rebase(target)
        self._fire_until(target)
        self._arm_timer()

    def pending_count(self) -> int:
        return sum(1 for _, _, h in self._heap if not h.cancelled)

    def next_event_ms(self) -> int | None:
        self._prune_top()
        if not self._heap:
            return None
        return self._heap[0][0]

    def close(self) -> None:
        self._cancel_timer()
