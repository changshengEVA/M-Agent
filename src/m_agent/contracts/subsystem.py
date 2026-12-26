"""Peer subsystem, streaming consciousness, and pre-valve calibrator protocols."""
from __future__ import annotations

from typing import Protocol, runtime_checkable

from m_agent.contracts.clock import RuntimeContext
from m_agent.contracts.signals import BroadcastPacket, SignalEnvelope, StageItemSnapshot


@runtime_checkable
class Subsystem(Protocol):
    """Minimal contract shared by all peer asynchronous subsystems inside the stage."""

    @property
    def name(self) -> str: ...

    def observe_envelopes(self, now_ms: int) -> list[SignalEnvelope]:
        """Return currently live signal envelopes owned by this subsystem."""
        ...

    def on_broadcast(self, packet: BroadcastPacket, ctx: RuntimeContext) -> None:
        """Receive a global broadcast without blocking; run slow work via ctx.spawn."""
        ...


@runtime_checkable
class StreamingConsciousness(Subsystem, Protocol):
    """Extension protocol for in-stage autoregressive streaming consciousness."""

    @property
    def is_streaming(self) -> bool: ...

    def on_interrupt_broadcast(self, packet: BroadcastPacket, ctx: RuntimeContext) -> None:
        """Handle a broadcast arriving mid-stream to splice and continue generation."""
        ...


class PreValveCalibrator(Protocol):
    """Reserved v2 world_sync calibration hook before the competition valve."""

    def calibrate_onset_urgency(
        self,
        envelope: SignalEnvelope,
        current_stage: tuple[StageItemSnapshot, ...],
        ctx: RuntimeContext,
    ) -> float:
        """Return calibrated initial urgency u0 for an incoming SENSORY_ONSET envelope."""
        ...


class IdentityCalibrator:
    """Default v1 pass-through calibrator preserving raw envelope.u0."""

    def calibrate_onset_urgency(
        self,
        envelope: SignalEnvelope,
        current_stage: tuple[StageItemSnapshot, ...],
        ctx: RuntimeContext,
    ) -> float:
        return envelope.u0
