"""Long-term drive subsystem (weeks to months scale background tensions)."""
from __future__ import annotations

from m_agent.contracts.clock import RuntimeContext
from m_agent.contracts.signals import BroadcastPacket, SignalEnvelope, SignalKind
from m_agent.subsystems.base import BaseSubsystem
from m_agent.subsystems.resolution import (
    ClosureJudge,
    KeywordRelevanceScorer,
    RelevanceScorer,
    RuleClosureJudge,
)

_CLOSURE_EVIDENCE_KINDS = frozenset({SignalKind.SENSORY_ONSET, SignalKind.VOLITION})


class DriveSubsystem(BaseSubsystem):
    """Holds long-horizon unclosed concerns that stay off-stage until U(t) crosses Theta(t)."""

    def __init__(
        self,
        name: str = "drive",
        *,
        scorer: RelevanceScorer | None = None,
        judge: ClosureJudge | None = None,
    ) -> None:
        super().__init__(name)
        self._scorer: RelevanceScorer = scorer if scorer is not None else KeywordRelevanceScorer()
        self._judge: ClosureJudge = judge if judge is not None else RuleClosureJudge()

    def add(
        self,
        text: str,
        *,
        kappa: float = 0.22,
        p0: float = 0.85,
        tau_p_ms: float = 30_000.0,
        tau_kappa_ms: float = 30 * 86_400_000.0,
        tau_r_ms: float = 5.5 * 3_600_000.0,
        last_fired_offset_ms: int = 0,
    ) -> SignalEnvelope:
        now = self.ctx.now_ms()
        last_fired = now - max(0, int(last_fired_offset_ms))
        return self.emit(
            SignalKind.LONG_TERM_DRIVE,
            {"text": str(text)},
            p0=p0,
            u0=0.0,
            tau_p_ms=tau_p_ms,
            tau_r_ms=tau_r_ms,
            kappa=kappa,
            tau_kappa_ms=tau_kappa_ms,
            stage_onset_ms=None,
            onset_ms=now,
            fired_count=0,
            last_fired_ms=last_fired,
        )

    def close(self, signal_id: str) -> bool:
        env = self._store.get(signal_id)
        if env is None:
            return False
        if env.kappa == 0.0:
            return True
        env.kappa = 0.0
        self.ctx.notify_signal_changed()
        return True

    def on_broadcast(self, packet: BroadcastPacket, ctx: RuntimeContext) -> None:
        focus = packet.focus
        if focus.kind not in _CLOSURE_EVIDENCE_KINDS:
            return
        if focus.payload.get("tool"):
            return
        focus_text = str(focus.payload.get("text", "")).strip()
        if not focus_text:
            return

        now = ctx.now_ms()
        candidates = [
            (env.signal_id, str(env.payload.get("text", "")).strip())
            for env in self._store.list_live(now)
            if env.kappa > 0.0
        ]
        if not candidates:
            return

        async def _check_closure() -> None:
            changed = False
            for sid, concern_text in candidates:
                if not concern_text:
                    continue
                env = self._store.get(sid)
                if env is None or env.kappa <= 0.0:
                    continue
                rel = await self._scorer.score(concern_text, focus_text)
                if rel < self._scorer.threshold:
                    continue
                resolved = await self._judge.is_resolved(concern_text, focus_text, focus.kind)
                if not resolved:
                    continue
                env = self._store.get(sid)
                if env is not None and env.kappa > 0.0:
                    env.kappa = 0.0
                    changed = True
            if changed:
                ctx.notify_signal_changed()

        ctx.spawn(_check_closure())
