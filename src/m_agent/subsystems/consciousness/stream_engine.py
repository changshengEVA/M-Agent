"""ConsciousnessSubsystem: IDLE/STREAMING state machine with inline interrupt splicing."""
from __future__ import annotations

from typing import Any

from m_agent.contracts.clock import CancelHandle, RuntimeContext
from m_agent.contracts.signals import BroadcastPacket, SignalEnvelope, SignalKind
from m_agent.core.dynamics import P_MIN
from m_agent.subsystems.base import BaseSubsystem
from m_agent.subsystems.consciousness.backends import ConsciousnessBackend
from m_agent.subsystems.consciousness.clause_parser import Clause, ClauseParser
from m_agent.subsystems.consciousness.context_pruner import ContextPruner


class ConsciousnessSubsystem(BaseSubsystem):
    """In-stage streaming autoregressive consciousness module."""

    def __init__(
        self,
        backend: ConsciousnessBackend,
        *,
        max_clauses_per_generation: int = 6,
        p_min: float = P_MIN,
        name: str = "consciousness",
        persona: str | None = None,
    ) -> None:
        super().__init__(name, p_min=p_min)
        self._backend = backend
        # Engineering length bound to prevent runaway single generations (not a theory rule).
        self._max_clauses = max(1, int(max_clauses_per_generation))
        self._pruner = ContextPruner(p_min=p_min, own_source=name, persona=persona)
        self._is_streaming: bool = False
        self._task_handle: CancelHandle | None = None
        self._active_agen: Any = None
        self._raw_prefix: str = ""
        self._gen_seq: int = 0
        self._active_gen_id: int = 0
        self._in_flight_open_env: SignalEnvelope | None = None
        self.trace: Any = None

    @property
    def is_streaming(self) -> bool:
        return self._is_streaming

    @property
    def persona(self) -> str:
        return self._pruner.persona

    def set_persona(self, persona: str | None) -> None:
        self._pruner.set_persona(persona)

    def _should_respond(self, packet: BroadcastPacket) -> tuple[bool, SignalEnvelope | None]:
        focus = packet.focus
        if focus.source != self._name:
            return True, None
        # Own signal: ignore closed thoughts/volitions; respond only to open-question rebound.
        env = self._store.get(focus.signal_id)
        if env is not None and env.kappa > 0.0 and env.fired_count >= 2:
            return True, env
        return False, None

    def on_broadcast(self, packet: BroadcastPacket, ctx: RuntimeContext) -> None:
        respond, rebound_env = self._should_respond(packet)
        if not respond:
            return
        self._start_generation(
            packet,
            ctx,
            interrupted_prefix=None,
            rebound_env=rebound_env,
        )

    def on_interrupt_broadcast(self, packet: BroadcastPacket, ctx: RuntimeContext) -> None:
        respond, rebound_env = self._should_respond(packet)
        if not respond:
            return

        prefix = self._raw_prefix
        old_agen = self._active_agen
        in_flight_open = self._in_flight_open_env
        if self._task_handle is not None:
            self._task_handle.cancel()
            self._task_handle = None
        self._active_agen = None
        self._is_streaming = False
        self._in_flight_open_env = None

        if old_agen is not None:
            async def _close_old() -> None:
                try:
                    await old_agen.aclose()
                except Exception:
                    pass

            ctx.spawn(_close_old())

        if self.trace is not None:
            self.trace.record(
                "STREAM_INTERRUPTED",
                ctx.now_ms(),
                {
                    "focus_id": packet.focus.signal_id,
                    "focus_text": str(packet.focus.payload.get("text", "")),
                    "prefix_len": len(prefix),
                    "prefix": prefix,
                },
            )

        # Only hand off an open env from the interrupted stream if we are catching a rebound
        # or splicing directly onto that same in-flight generation; never clear unrelated open envs.
        carry_env = rebound_env if rebound_env is not None else in_flight_open
        self._start_generation(
            packet,
            ctx,
            interrupted_prefix=prefix or None,
            rebound_env=carry_env,
        )

    def _emit_clause(
        self,
        clause: Clause,
        *,
        reply_to: str,
        gen_id: int,
        ctx: RuntimeContext,
    ) -> SignalEnvelope:
        payload: dict[str, Any] = {
            "text": clause.text,
            "open": bool(clause.is_open),
            "reply_to": reply_to,
            "gen_id": gen_id,
        }
        if clause.kind == "volition":
            if clause.tool:
                payload["tool"] = clause.tool
            return self.emit(
                SignalKind.VOLITION,
                payload,
                p0=0.80,
                u0=0.82,
                tau_p_ms=20_000.0,
                tau_r_ms=3_000.0,
                kappa=0.0,
            )
        return self.emit(
            SignalKind.THOUGHT,
            payload,
            p0=0.80,
            u0=0.45,
            tau_p_ms=30_000.0,
            tau_r_ms=3_000.0,
            kappa=0.50 if clause.is_open else 0.0,
        )

    def _start_generation(
        self,
        packet: BroadcastPacket,
        ctx: RuntimeContext,
        *,
        interrupted_prefix: str | None,
        rebound_env: SignalEnvelope | None = None,
    ) -> None:
        self._gen_seq += 1
        gen_id = self._gen_seq
        self._active_gen_id = gen_id
        self._raw_prefix = ""
        self._is_streaming = True
        self._in_flight_open_env = None

        own_live = self._store.list_live(ctx.now_ms())
        request = self._pruner.build(
            own_live,
            packet,
            ctx.now_ms(),
            sleep=ctx.sleep,
            interrupted_prefix=interrupted_prefix,
        )
        parser = ClauseParser()
        reply_to = packet.focus.signal_id

        async def _run() -> None:
            emitted = 0
            got_generator_exit = False
            baton_env: SignalEnvelope | None = rebound_env
            agen = self._backend.stream(request)
            self._active_agen = agen

            def _handle_clause(clause: Clause) -> None:
                nonlocal baton_env, emitted
                # Deferred baton-pass: close previous open env only when the next clause arrives.
                if baton_env is not None and baton_env.kappa > 0.0:
                    baton_env.kappa = 0.0
                    ctx.notify_signal_changed()
                new_env = self._emit_clause(clause, reply_to=reply_to, gen_id=gen_id, ctx=ctx)
                if clause.kind != "volition" and clause.is_open:
                    baton_env = new_env
                    if self._active_gen_id == gen_id:
                        self._in_flight_open_env = new_env
                else:
                    baton_env = None
                    if self._active_gen_id == gen_id:
                        self._in_flight_open_env = None
                emitted += 1

            try:
                async for chunk in agen:
                    if self._active_gen_id != gen_id:
                        break
                    if not chunk:
                        continue
                    self._raw_prefix += chunk
                    for clause in parser.feed(chunk):
                        if emitted >= self._max_clauses:
                            break
                        _handle_clause(clause)
                    if emitted >= self._max_clauses:
                        break

                if self._active_gen_id == gen_id and emitted < self._max_clauses:
                    for clause in parser.flush():
                        if emitted >= self._max_clauses:
                            break
                        _handle_clause(clause)
            except GeneratorExit:
                got_generator_exit = True
                raise
            finally:
                if not got_generator_exit:
                    try:
                        await agen.aclose()
                    except Exception:
                        pass
                if self._active_gen_id == gen_id:
                    self._active_agen = None
                    self._task_handle = None
                    self._is_streaming = False
                    self._in_flight_open_env = None

        self._task_handle = ctx.spawn(_run())
