"""Tests for Conda-style profile/environment ('档') storage isolation and CLI."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3

import pytest

from m_agent.__main__ import main as cli_main
from m_agent.adapters import GmailToolSuite, LabConfig
from m_agent.lab import LabSession
from m_agent.profiles import (
    DEFAULT_CHAT_ENV,
    DEFAULT_LAB_ENV,
    LEGACY_ENV,
    MAX_PERSONA_CHARS,
    PERSONA_FILENAME,
    ProfileManager,
    load_persona_from_dir,
    validate_env_name,
)


def test_validate_env_name() -> None:
    assert validate_env_name("main") == "main"
    assert validate_env_name("exp-01_test.v2") == "exp-01_test.v2"
    assert validate_env_name("日常") == "日常"
    assert validate_env_name("  work  ") == "work"

    for bad in ("", "   ", ".", "..", "../escape", "a/b", r"a\b", "bad name", "CON", "com1", "nul.txt"):
        with pytest.raises(ValueError):
            validate_env_name(bad)


def test_legacy_migration_clone_reset_remove_and_typo_protection(tmp_path: Path) -> None:
    root = tmp_path / "data"
    (root / "memory").mkdir(parents=True)
    (root / "memory" / "entries.jsonl").write_text('{"entry_id":"e1","text":"hi","embedding":[1]}\n', encoding="utf-8")
    (root / "sessions").mkdir(parents=True)
    (root / "sessions" / "old.jsonl").write_text('{"seq":1}\n', encoding="utf-8")
    (root / "tracks").mkdir(parents=True)
    (root / "tracks" / "t1.json").write_text('{"name":"t1","events":[]}', encoding="utf-8")
    (root / "gmail").mkdir(parents=True)
    (root / "gmail" / "client_secret.json").write_text('{"installed":{"client_id":"c","client_secret":"s"}}', encoding="utf-8")
    (root / "gmail" / "token.json").write_text('{"access_token":"tok"}', encoding="utf-8")

    conn = sqlite3.connect(root / "memory" / "archive.sqlite")
    conn.execute(
        "CREATE TABLE archive_entries (seq INTEGER PRIMARY KEY, archive_id TEXT, created_ms INTEGER, kind TEXT, summary TEXT, detail TEXT, meta_json TEXT)"
    )
    conn.execute(
        "INSERT INTO archive_entries VALUES (1, 'arc:1', 1000, 'episode', 's', 'd', '{}')"
    )
    conn.commit()
    conn.close()

    pm = ProfileManager(root)
    envs = pm.list_envs()
    names = [e.name for e in envs]
    assert DEFAULT_CHAT_ENV in names
    assert LEGACY_ENV in names
    assert pm.get_active_env() == DEFAULT_CHAT_ENV

    # Shared Gmail credentials remain untouched at root.
    assert (root / "gmail" / "client_secret.json").is_file()
    assert (root / "gmail" / "token.json").is_file()

    # Legacy data migrated intact into envs/legacy.
    leg_info = pm.get_env_info(LEGACY_ENV)
    assert leg_info.memory_count == 1
    assert leg_info.archive_count == 1
    assert leg_info.session_count == 1
    assert (leg_info.path / "tracks" / "t1.json").is_file()

    # Main env starts completely clean.
    main_info = pm.get_env_info(DEFAULT_CHAT_ENV)
    assert main_info.active is True
    assert main_info.memory_count == 0
    assert main_info.archive_count == 0
    assert main_info.session_count == 0

    # Lab defaults to isolated "lab" sandbox env.
    lab_info = pm.resolve_for_lab()
    assert lab_info.name == DEFAULT_LAB_ENV
    assert lab_info.memory_count == 0

    # Unknown env name raises FileNotFoundError (typo protection).
    with pytest.raises(FileNotFoundError):
        pm.resolve_for_chat("does_not_exist")
    with pytest.raises(FileNotFoundError):
        pm.resolve_for_lab("does_not_exist")

    # Clone copies memory/ and tracks/ but NOT sessions/.
    cloned = pm.create_env("exp1", clone_from=LEGACY_ENV)
    assert cloned.cloned_from == LEGACY_ENV
    assert cloned.memory_count == 1
    assert cloned.archive_count == 1
    assert cloned.session_count == 0
    assert (cloned.path / "tracks" / "t1.json").is_file()

    # Activate -> reset -> remove active env falls back to main.
    pm.set_active_env("exp1")
    assert pm.get_active_env() == "exp1"
    reset_info = pm.reset_env("exp1")
    assert reset_info.memory_count == 0
    assert reset_info.archive_count == 0
    assert (reset_info.path / "tracks" / "t1.json").is_file()

    assert pm.remove_env("exp1") is True
    assert pm.get_active_env() == DEFAULT_CHAT_ENV
    assert pm.remove_env("exp1") is False


def test_gmail_tool_suite_shares_root_and_allows_local_override(tmp_path: Path) -> None:
    root = tmp_path / "data"
    shared_gmail = root / "gmail"
    shared_gmail.mkdir(parents=True)
    shared_secret = {
        "installed": {
            "client_id": "shared-cid",
            "client_secret": "shared-sec",
        }
    }
    (shared_gmail / "client_secret.json").write_text(json.dumps(shared_secret), encoding="utf-8")

    env_a = root / "envs" / "a"
    env_a.mkdir(parents=True)
    suite_a = GmailToolSuite(LabConfig(), data_dir=env_a, shared_gmail_dir=shared_gmail)
    assert suite_a._resolve_token_path() == shared_gmail / "token.json"
    client_a = suite_a._get_client()
    assert client_a._oauth._config.client_id == "shared-cid"

    env_b = root / "envs" / "b"
    (env_b / "gmail").mkdir(parents=True)
    local_secret = {
        "installed": {
            "client_id": "local-cid",
            "client_secret": "local-sec",
        }
    }
    (env_b / "gmail" / "client_secret.json").write_text(json.dumps(local_secret), encoding="utf-8")
    suite_b = GmailToolSuite(LabConfig(), data_dir=env_b, shared_gmail_dir=shared_gmail)
    assert suite_b._resolve_token_path() == env_b / "gmail" / "token.json"
    client_b = suite_b._get_client()
    assert client_b._oauth._config.client_id == "local-cid"


def test_env_cli_lifecycle(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = str(tmp_path / "data")
    assert cli_main(["env", "create", "work", "--data-root", root, "--desc", "工作档"]) == 0
    assert cli_main(["env", "create", "exp1", "--clone", "work", "--activate", "--data-root", root]) == 0
    assert cli_main(["env", "list", "--data-root", root]) == 0
    out_list = capsys.readouterr().out
    assert "* exp1" in out_list
    assert "work" in out_list
    assert "main" in out_list

    assert cli_main(["env", "info", "work", "--data-root", root]) == 0
    assert "工作档" in capsys.readouterr().out

    assert cli_main(["env", "activate", "work", "--data-root", root]) == 0
    assert cli_main(["env", "reset", "exp1", "--data-root", root]) == 0
    assert cli_main(["env", "remove", "exp1", "--data-root", root]) == 0
    assert cli_main(["env", "activate", "nonexistent", "--data-root", root]) == 1


def test_persona_lifecycle_clone_reset_fallback_session_and_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import asyncio

    root = tmp_path / "data"
    pm = ProfileManager(root)
    pm.ensure_default_envs()

    # Global fallback persona.md applies when env has no local persona.md.
    (root / PERSONA_FILENAME).write_text("全局默认温和语气", encoding="utf-8")
    assert pm.get_persona("main", include_global_fallback=False) == ""
    assert pm.get_persona("main", include_global_fallback=True) == "全局默认温和语气"
    assert pm.get_env_info("main").has_persona is False

    # Set local persona -> overrides global fallback; clone copies it; reset preserves it.
    pm.set_persona("main", "温和克制，像熟人聊天。")
    assert pm.get_env_info("main").has_persona is True
    assert pm.get_persona("main", include_global_fallback=True) == "温和克制，像熟人聊天。"

    # Empty local persona.md intentionally overrides global fallback to empty.
    pm.create_env("blank_override")
    pm.persona_path("blank_override").write_text("   \n", encoding="utf-8")
    assert load_persona_from_dir(pm.env_dir("blank_override"), fallback_root=root) == ""

    pm.create_env("alt", clone_from="main")
    assert pm.get_persona("alt") == "温和克制，像熟人聊天。"
    pm.reset_env("alt")
    assert pm.get_persona("alt") == "温和克制，像熟人聊天。"

    # Oversized persona is rejected.
    with pytest.raises(ValueError):
        pm.set_persona("main", "字" * (MAX_PERSONA_CHARS + 1))

    # Session auto-loads persona, hot-updates via set_persona, and reloads on switch_data_dir.
    async def _check_session() -> None:
        session = await LabSession.create(
            LabConfig(),
            backend="template",
            memory="keyword",
            data_dir=pm.env_dir("main"),
            profile_name="main",
            fallback_persona_root=root,
        )
        try:
            assert session.consciousness.persona == "温和克制，像熟人聊天。"
            assert session.state_snapshot()["has_persona"] is True

            res = session.handle_command({"cmd": "set_persona", "text": "简洁直接，不废话。"})
            assert res == {"ok": True, "has_persona": True, "length": len("简洁直接，不废话。")}
            assert session.consciousness.persona == "简洁直接，不废话。"
            assert pm.get_persona("main") == "简洁直接，不废话。"

            session.switch_data_dir(pm.env_dir("alt"), profile_name="alt")
            assert session.consciousness.persona == "温和克制，像熟人聊天。"
        finally:
            session.close()

    asyncio.run(_check_session())

    # CLI env persona --set / --file / view / --clear
    root_str = str(root)
    assert cli_main(["env", "persona", "alt", "--set", "CLI写入人格", "--data-root", root_str]) == 0
    assert pm.get_persona("alt") == "CLI写入人格"

    assert cli_main(["env", "persona", "alt", "--data-root", root_str]) == 0
    assert "CLI写入人格" in capsys.readouterr().out

    src_md = tmp_path / "role.md"
    src_md.write_text("# 角色\n理性且有耐心。\n", encoding="utf-8")
    assert cli_main(["env", "persona", "alt", "--file", str(src_md), "--data-root", root_str]) == 0
    assert "理性且有耐心。" in pm.get_persona("alt")

    assert cli_main(["env", "persona", "alt", "--set", "a", "--clear", "--data-root", root_str]) == 2
    assert cli_main(["env", "persona", "alt", "--clear", "--data-root", root_str]) == 0
    assert pm.get_env_info("alt").has_persona is False
