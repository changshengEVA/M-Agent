"""Base envelope store and helper base class for M-Agent peer subsystems."""
from __future__ import annotations

from typing import Any

from m_agent.contracts.clock import RuntimeContext
from m_agent.contracts.signals import BroadcastPacket, SignalEnvelope, SignalKind
from m_agent.core.dynamics import P_MIN, vitality


class EnvelopeStore:
    """In-memory signal envelope storage with lazy vitality <= P_MIN pruning on observe."""

    def __init__(self, p_min: float = P_MIN) -> None:
        self._p_min = p_min
        self._items: dict[str, SignalEnvelope] = {}

    def add(self, env: SignalEnvelope) -> SignalEnvelope:
        self._items[env.signal_id] = env
        return env

    def get(self, signal_id: str) -> SignalEnvelope | None:
        return self._items.get(signal_id)

    def remove(self, signal_id: str) -> SignalEnvelope | None:
        return self._items.pop(signal_id, None)

    def all(self) -> list[SignalEnvelope]:
        return list(self._items.values())

    def list_live(self, now_ms: int) -> list[SignalEnvelope]:
        live: list[SignalEnvelope] = []
        expired: list[str] = []
        for sid, env in self._items.items():
            if vitality(env, now_ms) <= self._p_min:
                expired.append(sid)
            else:
                live.append(env)
        for sid in expired:
            del self._items[sid]
        return live


class BaseSubsystem:
    """Convenience base class implementing Subsystem protocol plumbing."""

    def __init__(self, name: str, *, p_min: float = P_MIN) -> None:
        self._name = name
        self._store = EnvelopeStore(p_min=p_min)
        self._ctx: RuntimeContext | None = None
        self._seq: int = 0

    @property
    def name(self) -> str:
        return self._name

    def bind(self, ctx: RuntimeContext) -> None:
        self._ctx = ctx

    @property
    def ctx(self) -> RuntimeContext:
        if self._ctx is None:
            raise RuntimeError(f"Subsystem '{self._name}' is not bound to a container context")
        return self._ctx

    def get(self, signal_id: str) -> SignalEnvelope | None:
        return self._store.get(signal_id)

    def _next_id(self) -> str:
        self._seq += 1
        return f"{self._name}:{self._seq}"

    def emit(
        self,
        kind: SignalKind,
        payload: dict[str, Any],
        *,
        p0: float,
        u0: float,
        tau_p_ms: float,
        tau_r_ms: float = 1000.0,
        kappa: float = 0.0,
        tau_kappa_ms: float | None = None,
        stage_onset_ms: int | None = None,
        onset_ms: int | None = None,
        fired_count: int = 0,
        last_fired_ms: int | None = None,
        notify: bool = True,
    ) -> SignalEnvelope:
        now = self.ctx.now_ms()
        env = SignalEnvelope(
            signal_id=self._next_id(),
            source=self._name,
            kind=kind,
            onset_ms=now if onset_ms is None else int(onset_ms),
            p0=max(0.0, min(1.0, float(p0))),
            u0=max(0.0, min(1.0, float(u0))),
            tau_p_ms=float(tau_p_ms),
            tau_r_ms=float(tau_r_ms),
            kappa=max(0.0, min(1.0, float(kappa))),
            tau_kappa_ms=float(tau_kappa_ms) if tau_kappa_ms is not None else None,
            stage_onset_ms=int(stage_onset_ms) if stage_onset_ms is not None else None,
            payload=dict(payload),
            fired_count=int(fired_count),
            last_fired_ms=int(last_fired_ms) if last_fired_ms is not None else None,
        )
        self._store.add(env)
        if notify:
            self.ctx.notify_signal_changed()
        return env

    def observe_envelopes(self, now_ms: int) -> list[SignalEnvelope]:
        return self._store.list_live(now_ms)

    def on_broadcast(self, packet: BroadcastPacket, ctx: RuntimeContext) -> None:
        return None
