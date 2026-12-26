"""Tests for track validation, user track library CRUD, ref/close, and settings."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from m_agent.adapters import LabConfig
from m_agent.lab import (
    LabSession,
    delete_user_track,
    list_builtin_tracks,
    list_user_tracks,
    load_builtin_track,
    load_user_track,
    save_user_track,
    validate_track,
)


def test_builtin_tracks_valid_and_have_event_count() -> None:
    builtins = list_builtin_tracks()
    assert len(builtins) >= 2
    for item in builtins:
        assert "event_count" in item and item["event_count"] > 0
        raw = load_builtin_track(item["id"])
        norm, errors = validate_track(raw)
        assert errors == [], f"Built-in track {item['id']} failed validation: {errors}"
        assert len(norm["events"]) == item["event_count"]


def test_validate_track_rejects_invalid_inputs() -> None:
    _, errs_bad_type = validate_track({"name": "bad", "events": [{"at": 0, "type": "unknown", "text": "hi"}]})
    assert any("type" in e for e in errs_bad_type)

    _, errs_neg_at = validate_track({"name": "bad", "events": [{"at": -10, "type": "dialog", "text": "hi"}]})
    assert any("at" in e for e in errs_neg_at)

    _, errs_close = validate_track({"name": "bad", "events": [{"at": 0, "type": "close"}]})
    assert any("target_ref" in e or "signal_id" in e for e in errs_close)

    _, errs_long = validate_track({"name": "bad", "events": [{"at": 0, "type": "dialog", "text": "x" * 501}]})
    assert any("500" in e for e in errs_long)


def test_user_track_library_crud_and_bad_id(tmp_path: Path) -> None:
    tracks_dir = tmp_path / "tracks"
    track = {
        "name": "测试轨道",
        "description": "验证增删改查",
        "events": [
            {"at": 2000, "type": "dialog", "text": "第二条"},
            {"at": 0, "type": "dialog", "text": "第一条"},
        ],
    }
    saved_id = save_user_track(tracks_dir, "my-test_01", track)
    assert saved_id == "my-test_01"

    listed = list_user_tracks(tracks_dir)
    assert len(listed) == 1
    assert listed[0]["id"] == "my-test_01"
    assert listed[0]["event_count"] == 2

    loaded = load_user_track(tracks_dir, "my-test_01")
    # validate_track stably sorts events by `at`.
    assert [ev["text"] for ev in loaded["events"]] == ["第一条", "第二条"]

    assert delete_user_track(tracks_dir, "my-test_01") is True
    assert list_user_tracks(tracks_dir) == []
    assert delete_user_track(tracks_dir, "my-test_01") is False

    # Illegal IDs (path traversal / invalid chars) must raise.
    with pytest.raises(ValueError):
        save_user_track(tracks_dir, "../escape", track)
    with pytest.raises(ValueError):
        load_user_track(tracks_dir, "bad/id")
    with pytest.raises(ValueError):
        delete_user_track(tracks_dir, "bad id")


def test_session_load_track_refs_and_settings(tmp_path: Path) -> None:
    async def _run() -> None:
        session = await LabSession.create(
            LabConfig(),
            backend="template",
            memory="keyword",
            data_dir=tmp_path,
        )
        try:
            res = session.handle_command(
                {
                    "cmd": "load_track",
                    "track": {
                        "name": "引用与条件测试",
                        "settings": {
                            "env_random": False,
                            "params": {"beta": 0.15},
                        },
                        "events": [
                            {"at": 0, "type": "intention", "text": "临时任务", "ref": "t1"},
                            {"at": 0, "type": "close", "target_ref": "t1"},
                        ],
                    },
                }
            )
            assert res["ok"] is True
            assert "loaded_at_ms" in res
            assert res["duration_ms"] == 0

            sid = session._track_refs["t1"]
            env = session.intention.get(sid)
            assert env is not None and env.kappa == 0.0
            assert session.env_track.enabled is False
            assert session.container.params.beta == pytest.approx(0.15)
        finally:
            session.close()

    asyncio.run(_run())

