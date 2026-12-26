"""Pluggable consciousness generation backends (deterministic template & test recorders)."""
from __future__ import annotations

from collections.abc import AsyncIterator
import re
from typing import Protocol

from m_agent.contracts.signals import SignalKind
from m_agent.subsystems.consciousness.context_pruner import GenerationRequest

_LEADING_ECHO_RE = re.compile(r"^（记忆回声）")
_LEADING_THOUGHT_RE = re.compile(r"^（默念）")


def _truncate(text: str, limit: int) -> str:
    s = text.strip()
    return s if len(s) <= limit else s[:limit] + "…"


class ConsciousnessBackend(Protocol):
    """Streaming backend protocol consumed by ConsciousnessSubsystem."""

    def stream(self, request: GenerationRequest) -> AsyncIterator[str]: ...


class TemplateBackend:
    """Deterministic placeholder backend (NO LLM call; emits simple tag templates)."""

    def __init__(self, pace_ms: int = 600, own_source: str = "consciousness") -> None:
        self._pace_ms = max(0, int(pace_ms))
        self._own_source = own_source

    async def stream(self, request: GenerationRequest) -> AsyncIterator[str]:
        focus = request.focus
        text = str(focus.payload.get("text", "")).strip()

        if focus.kind == SignalKind.SENSORY_ONSET:
            snippet = _truncate(text, 16)
            is_question = ("？" in text) or ("?" in text)
            open_attr = ' open="1"' if is_question else ""
            yield f"<thought{open_attr}>（默念）注意到『{snippet}』</thought>"
            if str(focus.payload.get("channel", "")) == "dialog":
                if self._pace_ms > 0:
                    await request.sleep(self._pace_ms)
                yield f"<volition>（回应）收到：『{snippet}』</volition>"
        elif focus.kind == SignalKind.MEMORY_ECHO:
            core = _LEADING_ECHO_RE.sub("", text).strip()
            yield f"<thought>（默念）想起来了：关于『{_truncate(core, 14)}』</thought>"
        elif focus.kind in (SignalKind.EPISODIC_INTENTION, SignalKind.LONG_TERM_DRIVE):
            yield f"<thought>（默念）又想起：『{_truncate(text, 16)}』</thought>"
        elif focus.source == self._own_source:
            core = _LEADING_THOUGHT_RE.sub("", text).strip()
            yield f"<thought>（默念）接上刚才：关于『{_truncate(core, 14)}』，想明白了</thought>"


class RecordingBackend:
    """Test double that records incoming GenerationRequests and replays canned chunks."""

    def __init__(self, chunks: list[str] | None = None, pace_ms: int = 0) -> None:
        self.requests: list[GenerationRequest] = []
        self._chunks = list(chunks) if chunks is not None else ["<thought>（默念）收到</thought>"]
        self._pace_ms = max(0, int(pace_ms))

    async def stream(self, request: GenerationRequest) -> AsyncIterator[str]:
        self.requests.append(request)
        for i, chunk in enumerate(self._chunks):
            if i > 0 and self._pace_ms > 0:
                await request.sleep(self._pace_ms)
            yield chunk
