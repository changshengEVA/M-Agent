"""Context pruner enforcing P(t) > P_MIN visibility window alignment (INV-4 / §4.7)."""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
import math

from m_agent.contracts.signals import BroadcastPacket, SignalEnvelope, SignalKind, StageItemSnapshot
from m_agent.core.dynamics import P_MIN

_KIND_LABELS: dict[SignalKind, str] = {
    SignalKind.SENSORY_ONSET: "感官余音",
    SignalKind.MEMORY_ECHO: "记忆回声",
    SignalKind.EFFERENCE_COPY: "动作副本",
    SignalKind.THOUGHT: "内部默念",
    SignalKind.VOLITION: "外显意向",
    SignalKind.EPISODIC_INTENTION: "在途意图",
    SignalKind.LONG_TERM_DRIVE: "心底关切",
    SignalKind.CUSTOM: "其他信号",
}

SYSTEM_PROMPT = (
    "你是位于舞台内部的意识流模块（不是顶层调度器）。"
    "请仅使用 <thought>...</thought> 和 <volition>...</volition> 标签输出简短念头："
    "\n- <thought> 表示内部默念，不会触发外部动作；"
    "\n- <volition> 表示外显言行意向，不带 tool 属性时会被动作子系统说出口；"
    "\n- <volition tool=\"clock\">now</volition> 查看当前日期、星期、具体时间与时区（也可填 UTC、UTC+9、Asia/Tokyo 等时区）；"
    "\n- <volition tool=\"gmail_recent\">条数或 unread</volition> 读取近30天最多20封最新邮件摘要；"
    "\n- <volition tool=\"gmail_search\">关键词或 Gmail 查询语法</volition> 搜索最多20封邮件摘要；"
    "\n- <volition tool=\"gmail_read\">邮件id或关键词</volition> 查看具体某封邮件全文与附件信息；"
    "\n- <volition tool=\"gmail_thread\">id或关键词</volition> 查看同一邮件串往来上下文；"
    "\n- 发出带 tool 属性的 <volition tool=\"...\"> 后请结束本轮输出，等工具返回广播上台后再据实回应；"
    "\n- 只输出 <thought> 而不输出 <volition>（保持沉默）是完全合法的；"
    "\n- 若提出尚未解决的问题、悬念，或正在努力回想某件过往细节，可加属性 open=\"1\"（如 <thought open=\"1\">具体疑问或回想线索</thought>），"
    "这将保持挂念张力并在需要时自然触发深层记忆回想；"
    "\n- 回答务必简洁自然，紧贴当前焦点与在场快照，不要提及窗口之外的记忆。"
)


def build_system_prompt(persona: str | None = None) -> str:
    """Append optional character disposition after the fixed cognitive-stream protocol."""
    clean = str(persona or "").strip()
    if not clean:
        return SYSTEM_PROMPT
    return (
        f"{SYSTEM_PROMPT}\n\n"
        "【主体人格与表达底色】（仅影响你的性格视角与说话语气，仍须严格使用 <thought>/<volition> 标签，且不要编造未在场事实）：\n"
        f"{clean}"
    )


@dataclass(frozen=True)
class GenerationRequest:
    """Immutable prompt package passed to a ConsciousnessBackend."""

    messages: list[dict[str, str]]
    focus: StageItemSnapshot
    stage: tuple[StageItemSnapshot, ...]
    recent_texts: tuple[str, ...]
    interrupted_prefix: str | None
    sleep: Callable[[int], Awaitable[None]]


def _own_trace(env: SignalEnvelope, now_ms: int) -> float:
    dt = now_ms - env.onset_ms
    if dt <= 0:
        return env.p0
    if env.tau_p_ms <= 0:
        return 0.0
    return env.p0 * math.exp(-dt / env.tau_p_ms)


def _kind_label(kind: SignalKind) -> str:
    return _KIND_LABELS.get(kind, kind.value)


def _format_stage_item(item: StageItemSnapshot) -> str:
    text = str(item.payload.get("text", "")).strip()
    flag = " [未决]" if item.is_unclosed else ""
    return f"- [{_kind_label(item.kind)} | P={item.presence_p:.2f}]{flag} {text}"


class ContextPruner:
    """Builds LLM input messages strictly filtered by live presence P(t) > P_MIN."""

    def __init__(
        self,
        p_min: float = P_MIN,
        own_source: str = "consciousness",
        *,
        persona: str | None = None,
    ) -> None:
        self._p_min = float(p_min)
        self._own_source = own_source
        self._persona: str = str(persona or "").strip()

    @property
    def persona(self) -> str:
        return self._persona

    def set_persona(self, persona: str | None) -> None:
        self._persona = str(persona or "").strip()

    def build(
        self,
        own_envelopes: Sequence[SignalEnvelope],
        packet: BroadcastPacket,
        now_ms: int,
        *,
        sleep: Callable[[int], Awaitable[None]],
        interrupted_prefix: str | None = None,
    ) -> GenerationRequest:
        recent_items: list[tuple[int, str, str]] = []
        for env in own_envelopes:
            if _own_trace(env, now_ms) <= self._p_min:
                continue
            payload = env.payload if isinstance(env.payload, dict) else {}
            txt = str(payload.get("text", "")).strip()
            tool = str(payload.get("tool") or "").strip()
            if tool:
                label = f"[已调用工具 {tool}] {txt}".strip()
                recent_items.append((env.onset_ms, env.signal_id, label))
            elif txt:
                recent_items.append((env.onset_ms, env.signal_id, txt))
        recent_items.sort(key=lambda row: (row[0], row[1]))
        recent_texts = tuple(row[2] for row in recent_items)

        stage_lines = [
            _format_stage_item(item)
            for item in packet.stage
            if item.source != self._own_source and item.signal_id != packet.focus.signal_id
        ]
        focus_text = str(packet.focus.payload.get("text", "")).strip()
        focus_block = (
            f"当前焦点 [{_kind_label(packet.focus.kind)}]"
            f"（U={packet.focus_urgency_u:.2f}, Θ={packet.threshold_theta:.2f}）：\n{focus_text}"
        )

        sections: list[str] = []
        if recent_texts:
            sections.append("仍在场内的近期念头：\n" + "\n".join(f"- {t}" for t in recent_texts))
        if stage_lines:
            sections.append("舞台其它在场信号：\n" + "\n".join(stage_lines))
        sections.append(focus_block)

        messages: list[dict[str, str]] = [
            {"role": "system", "content": build_system_prompt(self._persona)},
            {"role": "user", "content": "\n\n".join(sections)},
        ]

        if interrupted_prefix:
            messages.append({"role": "assistant", "content": interrupted_prefix})
            messages.append(
                {
                    "role": "user",
                    "content": f"（新广播插入）焦点：{focus_text}，请从中断处自然续写。",
                }
            )

        return GenerationRequest(
            messages=messages,
            focus=packet.focus,
            stage=packet.stage,
            recent_texts=recent_texts,
            interrupted_prefix=interrupted_prefix,
            sleep=sleep,
        )
