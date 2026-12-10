"""Speech adapter contract and an explicitly silent, cancellable simulator."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Protocol

from ..contracts.data import OperationRef, Outcome, ProtocolError, SpeechProgress
from ..contracts.interfaces import SystemClock
from ..clock import wait_for


@dataclass(frozen=True)
class SpeechCompletion:
    outcome: Outcome
    playback_started: bool | None
    playback_completed: bool | None
    output_stopped_confirmed: bool
    confirmed_played_ms: int | None
    total_audio_ms: int | None = None
    failure: ProtocolError | None = None


class SpeechAdapter(Protocol):
    device_id: str

    async def open(self) -> None: ...
    async def close(self) -> None: ...
    async def speak(self, operation_ref: OperationRef, text: str, stop: asyncio.Event,
                    progress: Callable[[SpeechProgress], None]) -> SpeechCompletion: ...
    async def reconcile(self, operation_ref: OperationRef) -> SpeechCompletion | None: ...


class SimulatedSpeechAdapter:
    """Simulates synthesis/playback timing. Never produces audio or uses a network."""

    def __init__(self, device_id: str = "simulated-speaker", synthesis_ms: int = 10,
                 playback_ms: int = 100, clock=None) -> None:
        if any(type(value) is not int or value < 0 for value in (synthesis_ms, playback_ms)):
            raise ValueError("Simulation durations must be nonnegative integers")
        self.device_id = device_id
        self.synthesis_ms = synthesis_ms
        self.playback_ms = playback_ms
        self.clock = clock or SystemClock()
        self._results: dict[OperationRef, SpeechCompletion] = {}
        self._opened = False

    async def open(self) -> None:
        self._opened = True

    async def close(self) -> None:
        self._opened = False

    async def _wait(self, stop: asyncio.Event, milliseconds: int) -> bool:
        if stop.is_set():
            return True
        if milliseconds == 0:
            return False
        try:
            await wait_for(self.clock, stop.wait(), milliseconds / 1000)
            return True
        except asyncio.TimeoutError:
            return False

    async def speak(self, operation_ref: OperationRef, text: str, stop: asyncio.Event,
                    progress: Callable[[SpeechProgress], None]) -> SpeechCompletion:
        if not self._opened:
            raise RuntimeError("Simulator is not open")
        progress(SpeechProgress("synthesizing", self.clock.now(), 0))
        if await self._wait(stop, self.synthesis_ms):
            result = SpeechCompletion("cancelled", False, False, True, 0)
        else:
            progress(SpeechProgress("playing", self.clock.now(), 0, self.playback_ms))
            stopped = await self._wait(stop, self.playback_ms)
            # The simulator confirms only start or full completion, not a guessed position.
            result = SpeechCompletion("cancelled" if stopped else "succeeded", True, not stopped,
                                      True, None if stopped else self.playback_ms, self.playback_ms)
        self._results[operation_ref] = result
        return result

    async def reconcile(self, operation_ref: OperationRef) -> SpeechCompletion | None:
        return self._results.get(operation_ref)
