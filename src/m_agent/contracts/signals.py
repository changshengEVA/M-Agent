"""Signal dynamics envelopes and immutable broadcast snapshot contracts."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping


class SignalKind(str, Enum):
    """Canonical signal categories emitted by baseline and extension subsystems."""

    SENSORY_ONSET = "sensory_onset"
    MEMORY_ECHO = "memory_echo"
    EFFERENCE_COPY = "efference_copy"
    THOUGHT = "thought"
    VOLITION = "volition"
    EPISODIC_INTENTION = "episodic_intention"
    LONG_TERM_DRIVE = "long_term_drive"
    CUSTOM = "custom"


@dataclass
class SignalEnvelope:
    """Mutable signal envelope owned by a subsystem and read by the container sampler.

    Payload convention: a JSON-serializable Mapping containing at least ``"text": str``.
    """

    signal_id: str
    source: str
    kind: SignalKind
    onset_ms: int
    p0: float
    u0: float
    tau_p_ms: float
    tau_r_ms: float = 1000.0
    kappa: float = 0.0
    tau_kappa_ms: float | None = None
    stage_onset_ms: int | None = None
    payload: Any = None
    fired_count: int = 0
    last_fired_ms: int | None = None


@dataclass(frozen=True)
class StageItemSnapshot:
    """Frozen read-only projection of a signal on the broadcast stage."""

    signal_id: str
    source: str
    kind: SignalKind
    onset_ms: int
    presence_p: float
    is_unclosed: bool
    payload: Mapping[str, Any]


@dataclass(frozen=True)
class BroadcastPacket:
    """Immutable payload delivered over the single global broadcast bus (INV-1)."""

    broadcast_id: int
    timestamp_ms: int
    threshold_theta: float
    focus: StageItemSnapshot
    focus_urgency_u: float
    stage: tuple[StageItemSnapshot, ...]
