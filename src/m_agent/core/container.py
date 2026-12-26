"""UnconsciousContainer: main event-driven zero-polling runtime loop."""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Coroutine, Sequence
from typing import Any

from m_agent.contracts.clock import CancelHandle
from m_agent.contracts.signals import BroadcastPacket, SignalEnvelope, SignalKind
from m_agent.contracts.subsystem import IdentityCalibrator, PreValveCalibrator, Subsystem
from m_agent.core.dynamics import ValveParams, find_next_crossing
from m_agent.core.trace import TraceLog, envelope_state_dict
from m_agent.core.valve import CompetitionValve, StageSampler

_MAX_EVAL_ITERATIONS = 64


class _ContainerContext:
    """RuntimeContext adapter bound to a specific UnconsciousContainer."""

    def __init__(self, container: UnconsciousContainer, clock: Any) -> None:
        self._container = container
        self._clock = clock

    def now_ms(self) -> int:
        return self._clock.now_ms()

    def schedule_at(self, target_ms: int, callback: Callable[[], None]) -> CancelHandle:
        return self._clock.schedule_at(target_ms, callback)

    def notify_signal_changed(self) -> None:
        self._container.request_evaluate()

    def spawn(self, coro: Coroutine[Any, Any, Any]) -> CancelHandle:
        return self._clock.spawn(coro)

    def sleep(self, ms: int) -> Awaitable[None]:
        return self._clock.sleep(ms)


class UnconsciousContainer:
    """Decentralized unconscious container hosting peer async subsystems."""

    def __init__(
        self,
        clock: Any,
        subsystems: Sequence[Subsystem],
        params: ValveParams = ValveParams(),
        calibrator: PreValveCalibrator | None = None,
        trace: TraceLog | None = None,
    ) -> None:
        self._clock = clock
        self._subsystems: list[Subsystem] = list(subsystems)
        self._params: ValveParams = params
        self._calibrator: PreValveCalibrator = calibrator or IdentityCalibrator()
        self.trace: TraceLog = trace if trace is not None else TraceLog()
        self._ctx = _ContainerContext(self, clock)

        self._broadcast_id: int = 0
        self._evaluating: bool = False
        self._pending: bool = False
        self._wake_handle: CancelHandle | None = None
        self._next_wake_ms: int | None = None
        self._is_idle: bool = False
        self._shadow: dict[str, dict[str, Any]] = {}

        if hasattr(self._clock, "set_task_error_handler"):
            self._clock.set_task_error_handler(self._on_task_error)

        for sub in self._subsystems:
            if hasattr(sub, "bind"):
                sub.bind(self._ctx)
            if hasattr(sub, "trace") and getattr(sub, "trace") is None:
                setattr(sub, "trace", self.trace)

    @property
    def ctx(self) -> _ContainerContext:
        return self._ctx

    @property
    def params(self) -> ValveParams:
        return self._params

    @property
    def next_wake_ms(self) -> int | None:
        return self._next_wake_ms

    @property
    def broadcast_count(self) -> int:
        return self._broadcast_id

    @property
    def subsystems(self) -> tuple[Subsystem, ...]:
        return tuple(self._subsystems)

    def _on_task_error(self, exc: BaseException) -> None:
        self.trace.record(
            "SUBSYSTEM_ERROR",
            self._clock.now_ms(),
            {"source": "async_task", "error": f"{type(exc).__name__}: {exc}"},
        )

    def set_params(self, params: ValveParams) -> None:
        self._params = params
        self.trace.record(
            "PARAMS_CHANGED",
            self._clock.now_ms(),
            {
                "u_floor": float(params.u_floor),
                "beta": float(params.beta),
                "theta_max": float(params.theta_max),
                "p_min": float(params.p_min),
            },
        )
        self.request_evaluate()

    def request_evaluate(self) -> None:
        if self._evaluating:
            self._pending = True
            return
        self.evaluate()

    def _collect(self, now_ms: int) -> list[tuple[str, SignalEnvelope]]:
        collected: list[tuple[str, SignalEnvelope]] = []
        for sub in self._subsystems:
            try:
                envs = sub.observe_envelopes(now_ms)
            except Exception as exc:
                self.trace.record(
                    "SUBSYSTEM_ERROR",
                    now_ms,
                    {"source": sub.name, "phase": "observe", "error": f"{type(exc).__name__}: {exc}"},
                )
                continue
            for env in envs:
                collected.append((sub.name, env))
        return collected

    def _sync_trace(self, collected: list[tuple[str, SignalEnvelope]], now_ms: int) -> None:
        seen: set[str] = set()
        new_sensory: list[SignalEnvelope] = []
        for _, env in collected:
            sid = env.signal_id
            seen.add(sid)
            if sid not in self._shadow and env.kind == SignalKind.SENSORY_ONSET:
                new_sensory.append(env)

        if new_sensory:
            current_stage = StageSampler.sample(collected, now_ms, self._params)
            for env in new_sensory:
                calibrated = self._calibrator.calibrate_onset_urgency(env, current_stage, self._ctx)
                env.u0 = max(0.0, min(1.0, float(calibrated)))

        for _, env in collected:
            sid = env.signal_id
            state = envelope_state_dict(env)
            prev = self._shadow.get(sid)
            if prev is None:
                self._shadow[sid] = state
                self.trace.record("SIGNAL_EMITTED", now_ms, state)
            elif state != prev:
                prev_kappa = prev.get("kappa", 0.0)
                self._shadow[sid] = state
                self.trace.record("ENVELOPE_UPDATED", now_ms, state)
                if prev_kappa > 0.0 and env.kappa <= 0.0:
                    self.trace.record(
                        "KAPPA_CLOSED",
                        now_ms,
                        {
                            "signal_id": sid,
                            "source": env.source,
                            "kind": env.kind.value if hasattr(env.kind, "value") else str(env.kind),
                            "payload": env.payload,
                        },
                    )

        removed_ids = [sid for sid in self._shadow if sid not in seen]
        for sid in removed_ids:
            old = self._shadow.pop(sid)
            self.trace.record(
                "SIGNAL_REMOVED",
                now_ms,
                {"signal_id": sid, "source": old.get("source"), "kind": old.get("kind")},
            )

    def _on_wake(self) -> None:
        self._wake_handle = None
        self._next_wake_ms = None
        self.evaluate()

    def _reschedule(self, collected: list[tuple[str, SignalEnvelope]], now_ms: int) -> None:
        if self._wake_handle is not None:
            self._wake_handle.cancel()
            self._wake_handle = None
            self._next_wake_ms = None

        envs = [env for _, env in collected]
        t_cross = find_next_crossing(envs, now_ms, self._params)
        if t_cross is None:
            if not self._is_idle:
                self._is_idle = True
                self.trace.record("IDLE_SLEEP", now_ms, {"pending_signals": len(envs)})
            return

        self._is_idle = False
        self._next_wake_ms = t_cross
        self._wake_handle = self._clock.schedule_at(t_cross, self._on_wake)

    def evaluate(self) -> None:
        if self._evaluating:
            self._pending = True
            return

        self._evaluating = True
        try:
            collected: list[tuple[str, SignalEnvelope]] = []
            now_ms = self._clock.now_ms()
            iterations = 0
            while True:
                iterations += 1
                if iterations > _MAX_EVAL_ITERATIONS:
                    self.trace.record(
                        "NOTE",
                        now_ms,
                        {"message": f"evaluate iteration guard reached ({_MAX_EVAL_ITERATIONS})"},
                    )
                    break

                self._pending = False
                now_ms = self._clock.now_ms()
                collected = self._collect(now_ms)
                self._sync_trace(collected, now_ms)

                decision = CompetitionValve.select(collected, now_ms, self._params)
                if not decision.fired or decision.winner_env is None:
                    if not self._pending:
                        break
                    continue

                # Atomic ignition transaction order:
                # 1. Activate winner on stage AFTER valve decision (zero self-suppression).
                winner = decision.winner_env
                winner.stage_onset_ms = now_ms

                # 2. Freeze Stage & Focus snapshot (winner is now on stage).
                stage = StageSampler.sample(collected, now_ms, self._params)
                focus = next(
                    (item for item in stage if item.signal_id == winner.signal_id),
                    stage[0],
                )
                self._broadcast_id += 1
                packet = BroadcastPacket(
                    broadcast_id=self._broadcast_id,
                    timestamp_ms=now_ms,
                    threshold_theta=decision.threshold_theta,
                    focus=focus,
                    focus_urgency_u=decision.winner_u,
                    stage=stage,
                )

                # 3. Container-level discharge BEFORE fan-out.
                winner.fired_count += 1
                winner.last_fired_ms = now_ms

                # 4. Audit log (IGNITION_BROADCAST + ENVELOPE_UPDATED for discharged envelope).
                self.trace.record(
                    "IGNITION_BROADCAST",
                    now_ms,
                    {
                        "broadcast_id": packet.broadcast_id,
                        "focus_id": focus.signal_id,
                        "focus_source": focus.source,
                        "focus_kind": focus.kind.value if hasattr(focus.kind, "value") else str(focus.kind),
                        "u": float(decision.winner_u),
                        "theta": float(decision.threshold_theta),
                        "stage_p_sum": float(decision.stage_p_sum),
                        "stage_ids": [item.signal_id for item in stage],
                        "candidates_digest": decision.candidates_digest,
                        "focus_text": str(focus.payload.get("text", "")),
                    },
                )
                discharged_state = envelope_state_dict(winner)
                self._shadow[winner.signal_id] = discharged_state
                self.trace.record("ENVELOPE_UPDATED", now_ms, discharged_state)

                # 4. Non-blocking fan-out in registration order.
                for sub in self._subsystems:
                    try:
                        if getattr(sub, "is_streaming", False) and hasattr(sub, "on_interrupt_broadcast"):
                            sub.on_interrupt_broadcast(packet, self._ctx)  # type: ignore[attr-defined]
                        else:
                            sub.on_broadcast(packet, self._ctx)
                    except Exception as exc:
                        self.trace.record(
                            "SUBSYSTEM_ERROR",
                            now_ms,
                            {"source": sub.name, "phase": "on_broadcast", "error": f"{type(exc).__name__}: {exc}"},
                        )

                # Re-loop so any synchronous emissions / discharges settle at same now_ms.

            # 5. Final collect/trace sync & reschedule single earliest crossing wake.
            now_ms = self._clock.now_ms()
            collected = self._collect(now_ms)
            self._sync_trace(collected, now_ms)
            self._reschedule(collected, now_ms)
        finally:
            self._evaluating = False
