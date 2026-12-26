"""Streaming sensory subsystem converting external changes into SENSORY_ONSET envelopes.

Note: In v1, reafference prediction/cancellation for the agent's own speech output is NOT
wired here; ActionSubsystem maintains an EFFERENCE_COPY carrying spoken text, and full
reafference calibration belongs to v2 world_sync.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from m_agent.contracts.signals import SignalEnvelope, SignalKind
from m_agent.subsystems.base import BaseSubsystem

_CHANNEL_DEFAULTS: dict[str, tuple[float, float]] = {
    "dialog": (0.85, 6000.0),
    "env": (0.62, 5000.0),
    "work": (0.80, 6000.0),
    "tool": (0.80, 6000.0),
    "other": (0.70, 6000.0),
}


class SensorySubsystem(BaseSubsystem):
    """Ingests external stimuli and emits transient SENSORY_ONSET envelopes."""

    def __init__(self, name: str = "sensory") -> None:
        super().__init__(name)

    def ingest(
        self,
        text: str,
        channel: str = "dialog",
        *,
        u0: float | None = None,
        p0: float = 0.9,
        tau_p_ms: float | None = None,
        extra_payload: Mapping[str, Any] | None = None,
    ) -> SignalEnvelope:
        default_u0, default_tau_p = _CHANNEL_DEFAULTS.get(channel, _CHANNEL_DEFAULTS["other"])
        payload: dict[str, Any] = dict(extra_payload) if extra_payload else {}
        payload["text"] = str(text)
        payload["channel"] = str(channel)
        return self.emit(
            SignalKind.SENSORY_ONSET,
            payload,
            p0=p0,
            u0=default_u0 if u0 is None else u0,
            tau_p_ms=default_tau_p if tau_p_ms is None else tau_p_ms,
            tau_r_ms=1000.0,
            kappa=0.0,
        )
