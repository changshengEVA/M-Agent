"""Tests for UnconsciousContainer atomic ignition semantics and clock guarantees."""
from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from m_agent.contracts import BroadcastPacket, RuntimeContext, SignalKind
from m_agent.core import UnconsciousContainer, VirtualClock
from m_agent.subsystems import BaseSubsystem


class _Probe(BaseSubsystem):
    def __init__(self, name: str = "probe") -> None:
        super().__init__(name)
        self.packets: list[BroadcastPacket] = []
        self.seen_fired_count_in_cb: list[int] = []
        self.on_broadcast_hook = None

    def on_broadcast(self, packet: BroadcastPacket, ctx: RuntimeContext) -> None:
        self.packets.append(packet)
        env = self.get(packet.focus.signal_id)
        if env is not None:
            self.seen_fired_count_in_cb.append(env.fired_count)
        if self.on_broadcast_hook is not None:
            self.on_broadcast_hook(packet, ctx)


def test_packet_frozen_stage_sorted_excludes_offstage_and_discharges_before_fanout() -> None:
    clock = VirtualClock(0)
    probe = _Probe()
    container = UnconsciousContainer(clock, [probe])

    # One companion on-stage trace (like an efference copy), one off-stage rejected signal, one winner.
    on_stage_low = probe.emit(
        SignalKind.EFFERENCE_COPY,
        {"text": "low"},
        p0=0.40,
        u0=0.05,
        tau_p_ms=10_000,
        stage_onset_ms=0,
        notify=False,
    )
    offstage_weak = probe.emit(
        SignalKind.CUSTOM,
        {"text": "offstage"},
        p0=0.95,
        u0=0.05,
        tau_p_ms=10_000,
        notify=False,
    )
    high = probe.emit(
        SignalKind.CUSTOM,
        {"text": "high"},
        p0=0.90,
        u0=0.80,
        tau_p_ms=10_000,
        notify=False,
    )
    container.evaluate()

    assert len(probe.packets) == 1
    pkt = probe.packets[0]
    assert pkt.focus.signal_id == high.signal_id
    # Winner is placed on stage; off-stage weak signal must NOT hitchhike into stage!
    assert [item.signal_id for item in pkt.stage] == [high.signal_id, on_stage_low.signal_id]
    assert offstage_weak.signal_id not in [item.signal_id for item in pkt.stage]
    # Zero self-suppression: theta before ignition only counts on_stage_low (0.12 + 0.20 * 0.40 = 0.20).
    assert pkt.threshold_theta == pytest.approx(0.20)
    assert probe.seen_fired_count_in_cb == [1]

    with pytest.raises(FrozenInstanceError):
        pkt.broadcast_id = 999  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        pkt.focus.presence_p = 0.0  # type: ignore[misc]
    with pytest.raises(TypeError):
        pkt.stage[0].payload["text"] = "hacked"  # type: ignore[index]


def test_reentrant_notify_does_not_recurse_and_single_wake_handle() -> None:
    clock = VirtualClock(0)
    probe = _Probe()
    depths: list[int] = []
    call_depth = {"n": 0}
    triggered = {"done": False}

    def hook(pkt: BroadcastPacket, ctx: RuntimeContext) -> None:
        call_depth["n"] += 1
        depths.append(call_depth["n"])
        try:
            if not triggered["done"]:
                triggered["done"] = True
                # Emit a second high-u0 signal synchronously inside on_broadcast.
                probe.emit(SignalKind.CUSTOM, {"text": "chained"}, p0=0.9, u0=0.95, tau_p_ms=10_000, kappa=0.0)
        finally:
            call_depth["n"] -= 1

    probe.on_broadcast_hook = hook
    container = UnconsciousContainer(clock, [probe])
    probe.emit(SignalKind.CUSTOM, {"text": "first"}, p0=0.9, u0=0.85, tau_p_ms=10_000, kappa=0.5, tau_r_ms=3_000)

    assert len(probe.packets) >= 2
    assert max(depths) == 1  # No recursive re-entry into on_broadcast.
    # Container registers at most one pending wake handle.
    assert clock.pending_count() <= 1
    assert container.next_wake_ms is not None or clock.pending_count() == 0
