"""Standalone desktop chat window for M-Agent."""
from m_agent.chat.app import (
    BackgroundChatRuntime,
    load_chat_html,
    resolve_chat_backend,
    run_desktop_chat,
)
from m_agent.chat.bridge import DesktopChatBridge, project_trace_for_chat

__all__ = [
    "BackgroundChatRuntime",
    "DesktopChatBridge",
    "load_chat_html",
    "project_trace_for_chat",
    "resolve_chat_backend",
    "run_desktop_chat",
]
