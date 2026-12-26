"""Episodic intention subsystem (minutes to hours scale, non-DAG tension holder)."""
from __future__ import annotations

import re

from m_agent.contracts.clock import RuntimeContext
from m_agent.contracts.signals import BroadcastPacket, SignalEnvelope, SignalKind
from m_agent.subsystems.base import BaseSubsystem
from m_agent.subsystems.resolution import (
    ClosureJudge,
    KeywordRelevanceScorer,
    RelevanceScorer,
    RuleClosureJudge,
)

_CUE_SPLIT_RE = re.compile(r"[\s、,，]+")
_PROGRESS_KINDS = frozenset({SignalKind.THOUGHT, SignalKind.VOLITION, SignalKind.EFFERENCE_COPY})
_CLOSURE_KINDS = frozenset({SignalKind.SENSORY_ONSET, SignalKind.VOLITION})
_LISTEN_KINDS = _PROGRESS_KINDS | _CLOSURE_KINDS


def _split_cue_keywords(cue: str | None) -> list[str]:
    if not cue:
        return []
    return [tok for tok in _CUE_SPLIT_RE.split(cue.strip()) if tok]


class IntentionSubsystem(BaseSubsystem):
    """Maintains open short-to-medium horizon intentions with autonomous refresh, closure, and cue ignition."""

    def __init__(
        self,
        name: str = "intention",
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
        kappa: float | None = None,
        u0: float | None = None,
        p0: float = 0.85,
        tau_p_ms: float = 30_000.0,
        tau_kappa_ms: float = 2 * 3_600_000.0,
        tau_r_ms: float = 60_000.0,
        cue: str | None = None,
    ) -> SignalEnvelope:
        keywords = _split_cue_keywords(cue)
        has_cue = bool(keywords)
        eff_kappa = (0.10 if has_cue else 0.45) if kappa is None else kappa
        eff_u0 = (0.10 if has_cue else 0.50) if u0 is None else u0
        payload = {
            "text": str(text),
            "cue": cue.strip() if isinstance(cue, str) and cue.strip() else None,
            "cue_keywords": keywords,
        }
        return self.emit(
            SignalKind.EPISODIC_INTENTION,
            payload,
            p0=p0,
            u0=eff_u0,
            tau_p_ms=tau_p_ms,
            tau_r_ms=tau_r_ms,
            kappa=eff_kappa,
            tau_kappa_ms=tau_kappa_ms,
            stage_onset_ms=None,
            last_fired_ms=None,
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

    def refresh(self, signal_id: str) -> bool:
        env = self._store.get(signal_id)
        if env is None or env.kappa <= 0.0:
            return False
        now = self.ctx.now_ms()
        env.onset_ms = now
        env.last_fired_ms = now
        env.fired_count = max(1, env.fired_count)
        self.ctx.notify_signal_changed()
        return True

    def on_broadcast(self, packet: BroadcastPacket, ctx: RuntimeContext) -> None:
        focus = packet.focus
        now = ctx.now_ms()
        cue_triggered_ids: set[str] = set()
        cue_changed = False

        # 1. Cue-triggered ignition on matching external sensory onset.
        if focus.kind == SignalKind.SENSORY_ONSET:
            focus_text = str(focus.payload.get("text", ""))
            for env in self._store.list_live(now):
                if env.kappa <= 0.0:
                    continue
                keywords = env.payload.get("cue_keywords") if isinstance(env.payload, dict) else None
                if not keywords:
                    continue
                if all(str(kw) in focus_text for kw in keywords):
                    env.last_fired_ms = None
                    env.onset_ms = now
                    env.u0 = 0.80
                    env.kappa = max(env.kappa, 0.45)
                    cue_triggered_ids.add(env.signal_id)
                    cue_changed = True

        if cue_changed:
            ctx.notify_signal_changed()

        # 2. Autonomous progress refresh & closure on relevant non-self broadcasts.
        if focus.kind not in _LISTEN_KINDS or focus.source == self._name:
            return
        focus_text = str(focus.payload.get("text", "")).strip()
        if not focus_text:
            return

        candidates = [
            (env.signal_id, str(env.payload.get("text", "")).strip())
            for env in self._store.list_live(now)
            if env.kappa > 0.0 and env.signal_id not in cue_triggered_ids
        ]
        if not candidates:
            return

        is_tool_request = bool(focus.payload.get("tool"))

        async def _evaluate_progress_and_closure() -> None:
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

                if focus.kind in _CLOSURE_KINDS and not is_tool_request:
                    resolved = await self._judge.is_resolved(concern_text, focus_text, focus.kind)
                    if resolved:
                        env = self._store.get(sid)
                        if env is not None and env.kappa > 0.0:
                            env.kappa = 0.0
                            changed = True
                        continue

                if focus.kind in _PROGRESS_KINDS:
                    env = self._store.get(sid)
                    if env is not None and env.kappa > 0.0:
                        t_now = ctx.now_ms()
                        env.onset_ms = t_now
                        env.last_fired_ms = t_now
                        env.fired_count = max(1, env.fired_count)
                        changed = True

            if changed:
                ctx.notify_signal_changed()

        ctx.spawn(_evaluate_progress_and_closure())
