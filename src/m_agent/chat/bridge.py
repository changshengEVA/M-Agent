"""Thread-safe trace projection and JS API bridge for the standalone desktop chat window."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
import re
from typing import Any, TypeVar
import webbrowser

from m_agent.core.trace import TraceRecord
from m_agent.lab.session import LabSession
from m_agent.profiles import ProfileManager, validate_env_name

T = TypeVar("T")

_LEADING_THOUGHT_RE = re.compile(r"^（默念）\s*")
_LEADING_ECHO_RE = re.compile(r"^（记忆回声）\s*")


def project_trace_for_chat(rec: TraceRecord) -> dict[str, Any] | None:
    """Project a single TraceRecord into a minimal desktop chat item or None."""
    ev_type = rec.event_type
    data = rec.data if isinstance(rec.data, dict) else {}

    if ev_type == "SIGNAL_EMITTED":
        kind = str(data.get("kind", ""))
        payload = data.get("payload") if isinstance(data.get("payload"), dict) else {}
        text = str(payload.get("text", "")).strip()
        if not text:
            return None

        if kind == "sensory_onset":
            channel = str(payload.get("channel", ""))
            if channel == "dialog":
                return {"seq": rec.seq, "t": rec.timestamp_ms, "role": "user", "text": text}
            if channel == "tool":
                return {"seq": rec.seq, "t": rec.timestamp_ms, "role": "inner", "tag": "返回", "text": text}
            tag = "环境" if channel == "env" else "事件"
            return {"seq": rec.seq, "t": rec.timestamp_ms, "role": "inner", "tag": tag, "text": text}

        if kind == "thought":
            clean = _LEADING_THOUGHT_RE.sub("", text).strip()
            if not clean:
                return None
            return {"seq": rec.seq, "t": rec.timestamp_ms, "role": "inner", "tag": "默念", "text": clean}

        if kind == "memory_echo":
            clean = _LEADING_ECHO_RE.sub("", text).strip()
            if not clean:
                return None
            return {"seq": rec.seq, "t": rec.timestamp_ms, "role": "inner", "tag": "回声", "text": clean}

        return None

    if ev_type == "ACTION_OUTPUT":
        text = str(data.get("text", "")).strip()
        tool_name = str(data.get("tool") or "").strip()
        if tool_name:
            return {
                "seq": rec.seq,
                "t": rec.timestamp_ms,
                "role": "inner",
                "tag": f"工具·{tool_name}",
                "text": text,
            }
        if not text:
            return None
        return {"seq": rec.seq, "t": rec.timestamp_ms, "role": "agent", "text": text}

    if ev_type == "STREAM_INTERRUPTED":
        prefix_len = int(data.get("prefix_len", 0))
        return {
            "seq": rec.seq,
            "t": rec.timestamp_ms,
            "role": "inner",
            "tag": "打断",
            "text": f"保留 {prefix_len} 字续写",
        }

    if ev_type == "SUBSYSTEM_ERROR":
        source = str(data.get("source", "?"))
        error = str(data.get("error", ""))
        return {
            "seq": rec.seq,
            "t": rec.timestamp_ms,
            "role": "error",
            "text": f"{source}: {error}",
        }

    return None


def _backend_meta(session: LabSession) -> tuple[str, bool]:
    snap = session.state_snapshot()
    label = str(snap.get("backend_label", ""))
    cfg_pub = snap.get("config") if isinstance(snap.get("config"), dict) else {}
    llm_info = cfg_pub.get("llm") if isinstance(cfg_pub.get("llm"), dict) else None
    is_llm = label.startswith("LLM") and llm_info is not None and bool(llm_info.get("model"))
    if is_llm:
        return str(llm_info["model"]), True
    return "template", False


class DesktopChatBridge:
    """Thread-safe JS API bridge marshaling calls onto the asyncio runtime loop."""

    def __init__(
        self,
        session: LabSession,
        loop: asyncio.AbstractEventLoop,
        *,
        lab_url: str | None = None,
        profile_manager: ProfileManager | None = None,
    ) -> None:
        self._session = session
        self._loop = loop
        self._lab_url = lab_url
        self._profile_manager = profile_manager

    def _call_on_loop(self, fn: Callable[[], T], timeout: float = 10.0) -> T:
        async def _runner() -> T:
            return fn()

        fut = asyncio.run_coroutine_threadsafe(_runner(), self._loop)
        return fut.result(timeout=timeout)

    def get_init(self) -> dict[str, Any]:
        def _read() -> dict[str, Any]:
            snap = self._session.state_snapshot()
            backend_name, is_llm = _backend_meta(self._session)
            return {
                "session_id": str(snap.get("session_id", "")),
                "profile_name": snap.get("profile_name"),
                "profiles_enabled": self._profile_manager is not None,
                "backend_name": backend_name,
                "is_llm": is_llm,
                "lab_url": self._lab_url,
                "now_ms": int(snap.get("now_ms", 0)),
            }

        return self._call_on_loop(_read)

    def poll_events(self, after_seq: int = 0, session_id: str = "") -> dict[str, Any]:
        target_seq = max(0, int(after_seq))
        client_sid = str(session_id or "")

        def _poll() -> dict[str, Any]:
            snap = self._session.state_snapshot()
            cur_sid = str(snap.get("session_id", ""))
            is_reset = bool(client_sid and client_sid != cur_sid)
            cursor = 0 if is_reset else target_seq

            records = list(self._session.trace.records)
            last_seq = records[-1].seq if records else 0
            events: list[dict[str, Any]] = []
            for rec in records:
                if rec.seq <= cursor:
                    continue
                item = project_trace_for_chat(rec)
                if item is not None:
                    events.append(item)

            backend_name, is_llm = _backend_meta(self._session)
            return {
                "reset": is_reset,
                "session_id": cur_sid,
                "profile_name": snap.get("profile_name"),
                "profiles_enabled": self._profile_manager is not None,
                "now_ms": int(snap.get("now_ms", 0)),
                "backend_name": backend_name,
                "is_llm": is_llm,
                "events": events,
                "last_seq": last_seq,
            }

        return self._call_on_loop(_poll)

    def send_message(self, text: str) -> dict[str, Any]:
        clean = str(text or "").strip()
        if not clean:
            return {"ok": False}

        def _send() -> dict[str, Any]:
            return self._session.handle_command({"cmd": "dialog", "text": clean})

        return self._call_on_loop(_send)

    def reset_session(self) -> dict[str, Any]:
        def _reset() -> dict[str, Any]:
            return self._session.reset()

        return self._call_on_loop(_reset)

    def list_profiles(self) -> dict[str, Any]:
        if self._profile_manager is None:
            return {"ok": False, "error": "未启用多档管理"}
        pm = self._profile_manager

        def _list() -> dict[str, Any]:
            snap = self._session.state_snapshot()
            cur = str(snap.get("profile_name") or "")
            active = pm.get_active_env()
            items = [e.to_dict() for e in pm.list_envs()]
            return {"ok": True, "current": cur, "active": active, "profiles": items}

        return self._call_on_loop(_list)

    def switch_profile(self, name: str, set_active: bool = True) -> dict[str, Any]:
        if self._profile_manager is None:
            return {"ok": False, "error": "未启用多档管理"}
        pm = self._profile_manager

        def _switch() -> dict[str, Any]:
            try:
                clean = validate_env_name(name)
                if not pm.env_exists(clean):
                    raise FileNotFoundError(f"存档环境 '{clean}' 不存在")
                info = pm.set_active_env(clean) if set_active else pm.get_env_info(clean)
                self._session.switch_data_dir(info.path, profile_name=info.name)
                return {"ok": True, "profile": info.to_dict()}
            except (ValueError, FileNotFoundError) as exc:
                return {"ok": False, "error": str(exc)}

        return self._call_on_loop(_switch)

    def create_profile(self, name: str, clone_from: str = "", set_active: bool = True) -> dict[str, Any]:
        if self._profile_manager is None:
            return {"ok": False, "error": "未启用多档管理"}
        pm = self._profile_manager

        def _create() -> dict[str, Any]:
            try:
                src = str(clone_from or "").strip() or None
                info = pm.create_env(name, clone_from=src)
                if set_active:
                    info = pm.set_active_env(info.name)
                self._session.switch_data_dir(info.path, profile_name=info.name)
                return {"ok": True, "profile": info.to_dict()}
            except (ValueError, FileExistsError, FileNotFoundError) as exc:
                return {"ok": False, "error": str(exc)}

        return self._call_on_loop(_create)

    def remove_profile(self, name: str) -> dict[str, Any]:
        if self._profile_manager is None:
            return {"ok": False, "error": "未启用多档管理"}
        pm = self._profile_manager

        def _remove() -> dict[str, Any]:
            try:
                clean = validate_env_name(name)
                cur = str(self._session.state_snapshot().get("profile_name") or "")
                if clean == cur:
                    return {"ok": False, "error": "不能直接删除当前正在使用的档位，请先切换到其他档位"}
                removed = pm.remove_env(clean)
                if not removed:
                    return {"ok": False, "error": f"存档环境 '{clean}' 不存在"}
                return {"ok": True, "active": pm.get_active_env()}
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}

        return self._call_on_loop(_remove)

    def open_lab(self) -> dict[str, Any]:
        if not self._lab_url:
            return {"ok": False}
        opened = bool(webbrowser.open(self._lab_url))
        return {"ok": opened, "url": self._lab_url}
