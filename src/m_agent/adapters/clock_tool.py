"""Zero-dependency stdlib clock tool adapter for M-Agent.

Kept under m_agent.adapters (outside core/ and subsystems/) so INV-2's static
rule prohibiting naked wall-clock reads inside core/subsystems remains intact.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone, tzinfo
import re
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_WEEKDAYS_ZH = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")
_LOCAL_ALIASES = frozenset(
    {
        "",
        "now",
        "local",
        "time",
        "date",
        "datetime",
        "today",
        "current",
        "clock",
        "weekday",
        "day",
        "timestamp",
        "unix",
    }
)
_UTC_ALIASES = frozenset({"utc", "gmt", "z"})
_OFFSET_RE = re.compile(r"^(?:utc|gmt)?\s*([+-])\s*(\d{1,2})(?::?(\d{2}))?$", re.IGNORECASE)
_IANA_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_+-]*(?:/[A-Za-z0-9_+-]+)*$")


def _format_utc_offset(dt: datetime) -> str:
    offset = dt.utcoffset()
    if offset is None:
        return "UTC+00:00"
    total_minutes = round(offset.total_seconds() / 60)
    sign = "+" if total_minutes >= 0 else "-"
    abs_minutes = abs(total_minutes)
    hh, mm = divmod(abs_minutes, 60)
    return f"UTC{sign}{hh:02d}:{mm:02d}"


def resolve_timezone(arg: str) -> tuple[tzinfo | None, str | None, str | None]:
    """Resolve optional timezone argument into (tzinfo, label, warning)."""
    raw = str(arg or "").strip()
    low = raw.lower()
    if low in _LOCAL_ALIASES:
        return None, None, None
    if low in _UTC_ALIASES:
        return timezone.utc, "UTC", None

    m = _OFFSET_RE.fullmatch(raw)
    if m is not None:
        sign = 1 if m.group(1) == "+" else -1
        hh = int(m.group(2))
        mm = int(m.group(3) or "0")
        if 0 <= hh <= 14 and 0 <= mm <= 59 and not (hh == 14 and mm > 0):
            label = f"UTC{'+' if sign >= 0 else '-'}{hh:02d}:{mm:02d}"
            return timezone(timedelta(minutes=sign * (hh * 60 + mm)), name=label), label, None
        return None, None, f"未识别时区偏移“{raw}”，已返回本地时间"

    if _IANA_RE.fullmatch(raw):
        try:
            zi = ZoneInfo(raw)
            return zi, raw, None
        except (ZoneInfoNotFoundError, KeyError, ValueError):
            return None, None, f"未识别时区“{raw}”，已返回本地时间"

    return None, None, None


def format_clock_reading(base_dt: datetime, arg: str = "") -> str:
    """Format a timezone-aware reading of base_dt according to optional arg."""
    dt = base_dt if base_dt.tzinfo is not None else base_dt.astimezone()
    target_tz, tz_label, warning = resolve_timezone(arg)
    if target_tz is not None:
        dt = dt.astimezone(target_tz)

    stamp = dt.strftime("%Y-%m-%d %H:%M:%S")
    weekday = _WEEKDAYS_ZH[dt.weekday()]
    utc_off = _format_utc_offset(dt)
    zone_str = f"{utc_off} [{tz_label}]" if (tz_label and tz_label != utc_off) else utc_off
    out = f"当前时间：{stamp}（{weekday}，{zone_str}）"
    if warning:
        out = f"{out}（{warning}）"
    return out


class ClockTool:
    """Async tool returning current local or requested-timezone wall-clock reading."""

    def __init__(
        self,
        *,
        now_fn: Callable[[], datetime] | None = None,
        sleep: Callable[[int], Awaitable[None]] | None = None,
        latency_ms: int = 80,
    ) -> None:
        self._now_fn: Callable[[], datetime] = now_fn if now_fn is not None else (lambda: datetime.now().astimezone())
        self._sleep = sleep
        self._latency_ms = max(0, int(latency_ms))

    async def read(self, arg: str = "", _meta: dict[str, Any] | None = None) -> str:
        if self._sleep is not None and self._latency_ms > 0:
            await self._sleep(self._latency_ms)
        return format_clock_reading(self._now_fn(), arg)
