"""External event track validation, library storage, scheduling, and ambient generator (INV-4)."""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
import json
import math
from pathlib import Path
import random
import re
from typing import Any

from m_agent.contracts.clock import CancelHandle

DAY_MS = 24 * 3_600_000
HOUR_MS = 3_600_000
MAX_TRACK_AT_MS = 7 * DAY_MS
MAX_TRACK_EVENTS = 5000
TRACKS_DIR = Path(__file__).resolve().parent / "tracks"

ALLOWED_EVENT_TYPES = frozenset({"dialog", "env", "work_error", "intention", "drive", "memory", "close"})
TRACK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
REF_NAME_RE = re.compile(r"^[A-Za-z0-9_\-\u4e00-\u9fff]{1,32}$")

ENV_EVENTS: tuple[str, ...] = (
    "窗外传来汽车喇叭声",
    "手机震动了一下",
    "楼道里有人关门",
    "空调出风口发出轻微风声",
    "远处传来一阵犬吠",
    "桌上的水杯壁滑落一颗水珠",
    "窗外风吹动了树叶",
    "电脑风扇短暂加速旋转",
)


def _hour_of_day(ms: int) -> float:
    rem = ((ms % DAY_MS) + DAY_MS) % DAY_MS
    return rem / HOUR_MS


def validate_track_id(track_id: str) -> str:
    clean = str(track_id or "").strip()
    if not TRACK_ID_RE.fullmatch(clean):
        raise ValueError("轨道 ID 仅允许 1–64 位字母、数字、下划线或连字符")
    return clean


def validate_track(track: Any) -> tuple[dict[str, Any], list[str]]:
    """Validate and normalize a track JSON object.

    Returns ``(normalized_track, errors)``. Events are stably sorted by ``at``.
    """
    errors: list[str] = []
    if not isinstance(track, dict):
        return {"name": "未命名轨道", "description": "", "events": []}, ["轨道必须是 JSON 对象"]

    raw_name = track.get("name")
    if raw_name is None or (isinstance(raw_name, str) and not raw_name.strip()):
        name = "未命名轨道"
    elif isinstance(raw_name, str):
        name = raw_name.strip()
        if len(name) > 80:
            errors.append("轨道名称不能超过 80 个字符")
    else:
        name = "未命名轨道"
        errors.append("轨道名称必须是字符串")

    raw_desc = track.get("description", "")
    if raw_desc is None:
        description = ""
    elif isinstance(raw_desc, str):
        description = raw_desc.strip()
        if len(description) > 500:
            errors.append("轨道描述不能超过 500 个字符")
    else:
        description = ""
        errors.append("轨道描述必须是字符串")

    raw_events = track.get("events")
    if not isinstance(raw_events, list):
        errors.append("events 必须是列表")
        return {"name": name, "description": description, "events": []}, errors

    if len(raw_events) > MAX_TRACK_EVENTS:
        errors.append(f"events 数量不能超过 {MAX_TRACK_EVENTS} 条（当前 {len(raw_events)} 条）")

    norm_events: list[tuple[int, int, dict[str, Any]]] = []
    for idx, raw in enumerate(raw_events[:MAX_TRACK_EVENTS]):
        label = f"事件 #{idx + 1}"
        if not isinstance(raw, dict):
            errors.append(f"{label} 必须是对象")
            continue

        at_val = raw.get("at")
        if isinstance(at_val, bool) or not isinstance(at_val, int):
            errors.append(f"{label} 的 at 必须是整数毫秒")
            at_ms = 0
        elif at_val < 0 or at_val > MAX_TRACK_AT_MS:
            errors.append(f"{label} 的 at 必须在 0 ~ {MAX_TRACK_AT_MS} ms 之间")
            at_ms = max(0, min(MAX_TRACK_AT_MS, at_val))
        else:
            at_ms = at_val

        ev_type = raw.get("type")
        if not isinstance(ev_type, str) or ev_type.strip() not in ALLOWED_EVENT_TYPES:
            errors.append(f"{label} 的 type 无效：{ev_type!r}")
            continue
        ev_type = ev_type.strip()

        ev_out: dict[str, Any] = {"at": at_ms, "type": ev_type}

        if ev_type != "close":
            raw_text = raw.get("text")
            if not isinstance(raw_text, str) or not raw_text.strip():
                errors.append(f"{label}（{ev_type}）缺少非空 text")
                ev_out["text"] = ""
            else:
                text = raw_text.strip()
                if len(text) > 500:
                    errors.append(f"{label} 的 text 不能超过 500 个字符")
                ev_out["text"] = text
        else:
            target_ref = str(raw.get("target_ref") or "").strip()
            signal_id = str(raw.get("signal_id") or "").strip()
            if not target_ref and not signal_id:
                errors.append(f"{label}（close）必须指定 target_ref 或 signal_id 之一")
            if target_ref:
                if not REF_NAME_RE.fullmatch(target_ref):
                    errors.append(f"{label} 的 target_ref 格式无效：{target_ref}")
                ev_out["target_ref"] = target_ref
            if signal_id:
                ev_out["signal_id"] = signal_id

        if ev_type == "intention":
            cue = raw.get("cue")
            if cue is not None and str(cue).strip():
                ev_out["cue"] = str(cue).strip()
            ref = raw.get("ref")
            if ref is not None and str(ref).strip():
                ref_s = str(ref).strip()
                if not REF_NAME_RE.fullmatch(ref_s):
                    errors.append(f"{label} 的 ref 格式无效：{ref_s}")
                else:
                    ev_out["ref"] = ref_s

        if ev_type == "drive":
            off = raw.get("last_fired_offset_ms")
            if off is not None:
                if isinstance(off, bool) or not isinstance(off, int) or off < 0:
                    errors.append(f"{label} 的 last_fired_offset_ms 必须为 >= 0 的整数")
                else:
                    ev_out["last_fired_offset_ms"] = off
            ref = raw.get("ref")
            if ref is not None and str(ref).strip():
                ref_s = str(ref).strip()
                if not REF_NAME_RE.fullmatch(ref_s):
                    errors.append(f"{label} 的 ref 格式无效：{ref_s}")
                else:
                    ev_out["ref"] = ref_s

        note = raw.get("note")
        if note is not None and str(note).strip():
            ev_out["note"] = str(note).strip()[:300]

        norm_events.append((at_ms, idx, ev_out))

    norm_events.sort(key=lambda item: (item[0], item[1]))
    normalized: dict[str, Any] = {
        "name": name,
        "description": description,
        "events": [item[2] for item in norm_events],
    }

    raw_settings = track.get("settings")
    if raw_settings is not None:
        if not isinstance(raw_settings, dict):
            errors.append("settings 必须是对象")
        else:
            settings_out: dict[str, Any] = {}
            if "env_random" in raw_settings and raw_settings["env_random"] is not None:
                if not isinstance(raw_settings["env_random"], bool):
                    errors.append("settings.env_random 必须是布尔值")
                else:
                    settings_out["env_random"] = raw_settings["env_random"]
            if "params" in raw_settings and raw_settings["params"] is not None:
                p_raw = raw_settings["params"]
                if not isinstance(p_raw, dict):
                    errors.append("settings.params 必须是对象")
                else:
                    p_out: dict[str, float] = {}
                    for key, lo, hi in (("u_floor", 0.01, 0.60), ("beta", 0.0, 1.0)):
                        if key in p_raw and p_raw[key] is not None:
                            val = p_raw[key]
                            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
                                errors.append(f"settings.params.{key} 必须是有限数字")
                            elif not lo <= float(val) <= hi:
                                errors.append(f"settings.params.{key} 必须在 {lo} ~ {hi} 之间")
                            else:
                                p_out[key] = float(val)
                    if p_out:
                        settings_out["params"] = p_out
            if settings_out:
                normalized["settings"] = settings_out

    return normalized, errors


def _track_summary(track_id: str, data: dict[str, Any]) -> dict[str, Any]:
    events = data.get("events")
    return {
        "id": track_id,
        "name": str(data.get("name", track_id)),
        "description": str(data.get("description", "")),
        "event_count": len(events) if isinstance(events, list) else 0,
    }


def list_builtin_tracks() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not TRACKS_DIR.is_dir():
        return out
    for p in sorted(TRACKS_DIR.glob("*.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        out.append(_track_summary(p.stem, data))
    return out


def load_builtin_track(name: str) -> dict[str, Any]:
    clean = validate_track_id(name)
    path = TRACKS_DIR / f"{clean}.json"
    if not path.is_file():
        raise FileNotFoundError(f"Unknown built-in track: {name}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("events"), list):
        raise ValueError("Invalid track JSON format")
    return data


def list_user_tracks(tracks_dir: str | Path) -> list[dict[str, Any]]:
    d = Path(tracks_dir)
    out: list[dict[str, Any]] = []
    if not d.is_dir():
        return out
    for p in sorted(d.glob("*.json")):
        if not TRACK_ID_RE.fullmatch(p.stem):
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        out.append(_track_summary(p.stem, data))
    return out


def load_user_track(tracks_dir: str | Path, track_id: str) -> dict[str, Any]:
    clean = validate_track_id(track_id)
    path = Path(tracks_dir) / f"{clean}.json"
    if not path.is_file():
        raise FileNotFoundError(f"Unknown user track: {track_id}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Invalid track JSON format")
    return data


def save_user_track(tracks_dir: str | Path, track_id: str | None, track: dict[str, Any]) -> str:
    clean_id = (
        validate_track_id(track_id)
        if track_id is not None and str(track_id).strip()
        else f"track-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    )
    normalized, errors = validate_track(track)
    if errors:
        raise ValueError("; ".join(errors))
    d = Path(tracks_dir)
    d.mkdir(parents=True, exist_ok=True)
    target = d / f"{clean_id}.json"
    target.write_text(json.dumps(normalized, ensure_ascii=False, indent=2), encoding="utf-8")
    return clean_id


def delete_user_track(tracks_dir: str | Path, track_id: str) -> bool:
    clean = validate_track_id(track_id)
    path = Path(tracks_dir) / f"{clean}.json"
    if not path.is_file():
        return False
    path.unlink()
    return True


def schedule_track(
    track: dict[str, Any],
    clock: Any,
    dispatch: Callable[[dict[str, Any]], None],
) -> list[CancelHandle]:
    """Schedule all track events via clock.schedule_at relative to current sim time."""
    if not isinstance(track, dict) or not isinstance(track.get("events"), list):
        raise ValueError("Track must be an object with an 'events' list")
    base = clock.now_ms()
    handles: list[CancelHandle] = []
    for raw in track["events"]:
        if not isinstance(raw, dict):
            continue
        at_offset = int(raw.get("at", 0))
        ev_copy = dict(raw)
        target = base + max(0, at_offset)
        if at_offset <= 0:
            dispatch(ev_copy)
        else:
            handles.append(clock.schedule_at(target, lambda ev=ev_copy: dispatch(ev)))
    return handles


class RandomEnvTrack:
    """Ambient sensory event generator active between 07:00 and 23:00 sim time."""

    def __init__(
        self,
        clock: Any,
        emit_env: Callable[[str], None],
        *,
        enabled: bool = True,
        seed: int | None = None,
    ) -> None:
        self._clock = clock
        self._emit_env = emit_env
        self._enabled = bool(enabled)
        self._rng = random.Random(seed)
        self._handle: CancelHandle | None = None
        if self._enabled:
            self._schedule_next()

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        self.cancel()
        if self._enabled:
            self._schedule_next()

    def cancel(self) -> None:
        if self._handle is not None:
            self._handle.cancel()
            self._handle = None

    def _next_fire_ms(self, from_ms: int) -> int:
        hr = _hour_of_day(from_ms)
        gap_ms = int((15.0 + self._rng.random() * 30.0) * 1000.0)
        if 7.0 <= hr < 23.0:
            fire_at = from_ms + gap_ms
            f_hr = _hour_of_day(fire_at)
            if f_hr >= 23.0 or f_hr < 7.0:
                day_start = (fire_at // DAY_MS) * DAY_MS
                next_morning = day_start + DAY_MS + 7 * HOUR_MS if f_hr >= 23.0 else day_start + 7 * HOUR_MS
                fire_at = next_morning + gap_ms
            return fire_at
        day_start = (from_ms // DAY_MS) * DAY_MS
        next_morning = day_start + DAY_MS + 7 * HOUR_MS if hr >= 23.0 else day_start + 7 * HOUR_MS
        return next_morning + gap_ms

    def _schedule_next(self) -> None:
        self.cancel()
        if not self._enabled:
            return
        fire_at = self._next_fire_ms(self._clock.now_ms())
        self._handle = self._clock.schedule_at(fire_at, self._on_fire)

    def _on_fire(self) -> None:
        self._handle = None
        if not self._enabled:
            return
        text = self._rng.choice(ENV_EVENTS)
        self._emit_env(text)
        self._schedule_next()
