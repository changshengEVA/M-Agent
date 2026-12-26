"""Structured immutable event trace log with optional JSONL sink."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any, TextIO

from m_agent.contracts.signals import SignalEnvelope


def envelope_state_dict(env: SignalEnvelope) -> dict[str, Any]:
    """Serialize the full mutable dynamics state of a SignalEnvelope."""
    return {
        "signal_id": env.signal_id,
        "source": env.source,
        "kind": env.kind.value if hasattr(env.kind, "value") else str(env.kind),
        "onset_ms": int(env.onset_ms),
        "p0": float(env.p0),
        "u0": float(env.u0),
        "tau_p_ms": float(env.tau_p_ms),
        "tau_r_ms": float(env.tau_r_ms),
        "kappa": float(env.kappa),
        "tau_kappa_ms": float(env.tau_kappa_ms) if env.tau_kappa_ms is not None else None,
        "stage_onset_ms": int(env.stage_onset_ms) if env.stage_onset_ms is not None else None,
        "fired_count": int(env.fired_count),
        "last_fired_ms": int(env.last_fired_ms) if env.last_fired_ms is not None else None,
        "payload": env.payload,
    }


@dataclass(frozen=True)
class TraceRecord:
    """Single immutable audit event emitted by the container or lab."""

    seq: int
    event_type: str
    timestamp_ms: int
    data: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "event_type": self.event_type,
            "timestamp_ms": self.timestamp_ms,
            "data": self.data,
        }


class TraceLog:
    """Append-only structured trace stream supporting subscribers and JSONL export."""

    def __init__(self) -> None:
        self._seq: int = 0
        self._records: list[TraceRecord] = []
        self._subscribers: list[Callable[[TraceRecord], None]] = []
        self._sink: TextIO | None = None
        self._sink_path: Path | None = None

    @property
    def records(self) -> list[TraceRecord]:
        return self._records

    @property
    def sink_path(self) -> Path | None:
        return self._sink_path

    def open_sink(self, path: str | Path) -> Path:
        self.close_sink()
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        self._sink = p.open("a", encoding="utf-8")
        self._sink_path = p
        return p

    def close_sink(self) -> None:
        if self._sink is not None:
            try:
                self._sink.close()
            finally:
                self._sink = None

    def subscribe(self, callback: Callable[[TraceRecord], None]) -> Callable[[], None]:
        self._subscribers.append(callback)

        def _unsubscribe() -> None:
            try:
                self._subscribers.remove(callback)
            except ValueError:
                pass

        return _unsubscribe

    def record(self, event_type: str, timestamp_ms: int, data: dict[str, Any]) -> TraceRecord:
        self._seq += 1
        rec = TraceRecord(
            seq=self._seq,
            event_type=event_type,
            timestamp_ms=int(timestamp_ms),
            data=data,
        )
        self._records.append(rec)
        if self._sink is not None:
            self._sink.write(json.dumps(rec.to_dict(), ensure_ascii=False, allow_nan=False) + "\n")
            self._sink.flush()
        for sub in tuple(self._subscribers):
            sub(rec)
        return rec
