"""Action subsystem claiming only VOLITION broadcasts (speech or async tool execution)."""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
import inspect
from typing import Any

from m_agent.contracts.clock import RuntimeContext
from m_agent.contracts.signals import BroadcastPacket, SignalKind
from m_agent.subsystems.base import BaseSubsystem

ToolHandler = Callable[[str, dict[str, Any]], Awaitable[str | None] | str | None]
ToolResultSink = Callable[[str, str, dict[str, Any]], None]


class ActionSubsystem(BaseSubsystem):
    """Executes overt VOLITION speech intents and async registered tools with efference copies."""

    def __init__(
        self,
        sink: Callable[[str, dict[str, Any]], None] | None = None,
        *,
        tool_result_sink: ToolResultSink | None = None,
        tools: Mapping[str, ToolHandler] | None = None,
        name: str = "action",
    ) -> None:
        super().__init__(name)
        self._sink = sink
        self._tool_result_sink = tool_result_sink
        self._tools: dict[str, ToolHandler] = {
            k.strip().lower(): v for k, v in (tools or {}).items() if str(k).strip()
        }
        self.outputs: list[tuple[int, str, dict[str, Any]]] = []
        self.tool_calls: list[tuple[int, str, str, dict[str, Any]]] = []

    def set_sink(self, sink: Callable[[str, dict[str, Any]], None] | None) -> None:
        self._sink = sink

    def set_tool_result_sink(self, sink: ToolResultSink | None) -> None:
        self._tool_result_sink = sink

    def register_tool(self, name: str, handler: ToolHandler) -> None:
        clean = str(name).strip().lower()
        if not clean:
            raise ValueError("Tool name must be non-empty")
        self._tools[clean] = handler

    def on_broadcast(self, packet: BroadcastPacket, ctx: RuntimeContext) -> None:
        focus = packet.focus
        if focus.kind != SignalKind.VOLITION:
            return

        text = str(focus.payload.get("text", "")).strip()
        meta: dict[str, Any] = {"focus_id": focus.signal_id, "broadcast_id": packet.broadcast_id}
        tool_name = str(focus.payload.get("tool") or "").strip().lower()

        if tool_name:
            self.tool_calls.append((packet.timestamp_ms, tool_name, text, meta))
            if self._sink is not None:
                self._sink(text, {**meta, "tool": tool_name})

            copy_text = (
                f"（动作副本）正在调用工具[{tool_name}]：{text}"
                if text
                else f"（动作副本）正在调用工具[{tool_name}]"
            )
            payload: dict[str, Any] = {
                "text": copy_text,
                "tool": tool_name,
                "tool_input": text,
                "focus_id": focus.signal_id,
            }

            copy_env = self.emit(
                SignalKind.EFFERENCE_COPY,
                payload,
                p0=0.85,
                u0=0.04,
                tau_p_ms=30_000.0,
                tau_r_ms=1000.0,
                kappa=0.0,
                stage_onset_ms=ctx.now_ms(),
            )

            handler = self._tools.get(tool_name)

            async def _run_tool() -> None:
                out_text = ""
                try:
                    if handler is None:
                        out_text = f"未注册的工具：{tool_name}"
                    else:
                        try:
                            res = handler(text, dict(meta))
                            if inspect.isawaitable(res):
                                res = await res
                            out_text = "" if res is None else str(res).strip()
                        except Exception as exc:
                            out_text = f"工具[{tool_name}]执行异常：{type(exc).__name__}: {exc}"
                finally:
                    removed = self._store.remove(copy_env.signal_id)
                    if out_text and self._tool_result_sink is not None:
                        self._tool_result_sink(tool_name, out_text, dict(meta))
                    if removed is not None:
                        ctx.notify_signal_changed()

            ctx.spawn(_run_tool())
            return

        self.outputs.append((packet.timestamp_ms, text, meta))
        if self._sink is not None:
            self._sink(text, meta)

        payload = {
            "text": f"（动作副本）正在说出：{text}",
            "spoken_text": text,
            "focus_id": focus.signal_id,
        }

        self.emit(
            SignalKind.EFFERENCE_COPY,
            payload,
            p0=0.85,
            u0=0.04,
            tau_p_ms=6000.0,
            tau_r_ms=1000.0,
            kappa=0.0,
            stage_onset_ms=ctx.now_ms(),
        )
