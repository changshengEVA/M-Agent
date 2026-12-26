"""Conda-style profile/environment ('档') storage manager for M-Agent."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
from typing import Any

DEFAULT_CHAT_ENV = "main"
DEFAULT_LAB_ENV = "lab"
LEGACY_ENV = "legacy"
PERSONA_FILENAME = "persona.md"
MAX_PERSONA_CHARS = 8000

_ENV_NAME_RE = re.compile(r"^[A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff._-]{0,47}$")
_WIN_RESERVED = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)
_LEGACY_SUBDIRS = ("memory", "sessions", "tracks")
_ENV_SUBDIRS = ("memory", "sessions", "tracks")
_CLONE_SUBDIRS = ("memory", "tracks")


def validate_env_name(name: str) -> str:
    """Validate a profile/environment name (supports ASCII & CJK, blocks traversal/reserved)."""
    clean = str(name or "").strip()
    if not clean or clean in {".", ".."}:
        raise ValueError(f"非法的存档环境名：{name!r}")
    if not _ENV_NAME_RE.fullmatch(clean):
        raise ValueError(
            f"非法的存档环境名：{clean!r}（仅允许中英文、数字、点、下划线、连字符，长度 1–48）"
        )
    stem = clean.split(".", 1)[0].lower()
    if stem in _WIN_RESERVED:
        raise ValueError(f"存档环境名不能使用系统保留名：{clean!r}")
    return clean


def _dir_has_content(path: Path) -> bool:
    if not path.is_dir():
        return False
    return any(path.iterdir())


def _move_tree_best_effort(src: Path, dst: Path) -> None:
    """Recursively move files from src into dst, falling back to copy on Windows file locks."""
    if not src.is_dir():
        return
    dst.mkdir(parents=True, exist_ok=True)
    for root, dirs, files in os.walk(src, topdown=False):
        root_path = Path(root)
        rel = root_path.relative_to(src)
        target_root = dst / rel
        target_root.mkdir(parents=True, exist_ok=True)
        for fname in files:
            src_file = root_path / fname
            dst_file = target_root / fname
            if dst_file.exists():
                continue
            try:
                os.replace(src_file, dst_file)
            except OSError:
                try:
                    shutil.copy2(src_file, dst_file)
                    try:
                        src_file.unlink()
                    except OSError:
                        pass
                except OSError:
                    pass
        for dname in dirs:
            try:
                (root_path / dname).rmdir()
            except OSError:
                pass
    try:
        src.rmdir()
    except OSError:
        pass


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _count_memories(env_path: Path) -> int:
    entries = env_path / "memory" / "entries.jsonl"
    if not entries.is_file():
        return 0
    try:
        with entries.open("r", encoding="utf-8") as fh:
            return sum(1 for ln in fh if ln.strip())
    except OSError:
        return 0


def _count_archives(env_path: Path) -> int:
    db_path = env_path / "memory" / "archive.sqlite"
    if not db_path.is_file():
        return 0
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(str(db_path))
        row = conn.execute("SELECT COUNT(*) FROM archive_entries").fetchone()
        return int(row[0]) if row else 0
    except sqlite3.Error:
        return 0
    finally:
        if conn is not None:
            conn.close()


def _count_sessions(env_path: Path) -> int:
    sdir = env_path / "sessions"
    if not sdir.is_dir():
        return 0
    try:
        return sum(1 for p in sdir.glob("*.jsonl") if p.is_file())
    except OSError:
        return 0


def load_persona_from_dir(data_dir: str | Path, *, fallback_root: str | Path | None = None) -> str:
    """Load optional persona.md from data_dir, falling back to fallback_root/persona.md."""
    local_path = Path(data_dir) / PERSONA_FILENAME
    if local_path.is_file():
        try:
            return local_path.read_text(encoding="utf-8-sig").strip()[:MAX_PERSONA_CHARS]
        except OSError:
            return ""
    if fallback_root is not None:
        fb_path = Path(fallback_root) / PERSONA_FILENAME
        if fb_path.is_file():
            try:
                return fb_path.read_text(encoding="utf-8-sig").strip()[:MAX_PERSONA_CHARS]
            except OSError:
                return ""
    return ""


def _has_persona_file(env_path: Path) -> bool:
    p = env_path / PERSONA_FILENAME
    if not p.is_file():
        return False
    try:
        return bool(p.read_text(encoding="utf-8-sig").strip())
    except OSError:
        return False


@dataclass(frozen=True)
class EnvInfo:
    """Metadata and storage counts for a single M-Agent profile/environment ('档')."""

    name: str
    path: Path
    active: bool
    description: str
    created_at: str
    cloned_from: str | None
    memory_count: int
    archive_count: int
    session_count: int
    has_persona: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "path": str(self.path),
            "active": self.active,
            "description": self.description,
            "created_at": self.created_at,
            "cloned_from": self.cloned_from,
            "memory_count": self.memory_count,
            "archive_count": self.archive_count,
            "session_count": self.session_count,
            "has_persona": self.has_persona,
        }


class ProfileManager:
    """Manages isolated M-Agent save environments under <root_dir>/envs/<name>."""

    def __init__(self, root_dir: str | Path = "data") -> None:
        self.root_dir = Path(root_dir)
        self.envs_dir = self.root_dir / "envs"
        self.active_file = self.root_dir / "active_env.txt"
        self.shared_gmail_dir = self.root_dir / "gmail"

    def env_dir(self, name: str) -> Path:
        return self.envs_dir / validate_env_name(name)

    def env_exists(self, name: str) -> bool:
        target = self.env_dir(name)
        return (target / "env.json").is_file() or target.is_dir()

    def _read_active_raw(self) -> str:
        if not self.active_file.is_file():
            return ""
        try:
            return self.active_file.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def migrate_legacy_root_if_needed(self) -> bool:
        """Non-destructively move legacy root memory/sessions/tracks into envs/legacy."""
        legacy_sources = [self.root_dir / sub for sub in _LEGACY_SUBDIRS]
        if not any(_dir_has_content(p) for p in legacy_sources):
            return False

        legacy_dir = self.envs_dir / LEGACY_ENV
        legacy_dir.mkdir(parents=True, exist_ok=True)
        for sub in _LEGACY_SUBDIRS:
            src = self.root_dir / sub
            if _dir_has_content(src):
                _move_tree_best_effort(src, legacy_dir / sub)
            (legacy_dir / sub).mkdir(parents=True, exist_ok=True)

        meta_path = legacy_dir / "env.json"
        if not meta_path.is_file():
            _write_json_atomic(
                meta_path,
                {
                    "name": LEGACY_ENV,
                    "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "description": "旧版根目录自动迁移存档",
                    "cloned_from": None,
                },
            )
        return True

    def ensure_default_envs(self) -> None:
        self.migrate_legacy_root_if_needed()
        self.create_env(DEFAULT_CHAT_ENV, description="默认日常对话存档", exist_ok=True)
        cur = self._read_active_raw()
        valid_cur = False
        if cur:
            try:
                clean = validate_env_name(cur)
                valid_cur = self.env_exists(clean)
            except ValueError:
                valid_cur = False
        if not valid_cur:
            _write_text_atomic(self.active_file, f"{DEFAULT_CHAT_ENV}\n")

    def get_active_env(self) -> str:
        self.ensure_default_envs()
        cur = self._read_active_raw()
        try:
            clean = validate_env_name(cur)
            if self.env_exists(clean):
                return clean
        except ValueError:
            pass
        return DEFAULT_CHAT_ENV

    def set_active_env(self, name: str) -> EnvInfo:
        clean = validate_env_name(name)
        self.ensure_default_envs()
        if not self.env_exists(clean):
            raise FileNotFoundError(f"存档环境 '{clean}' 不存在，请先执行 env create {clean}")
        _write_text_atomic(self.active_file, f"{clean}\n")
        return self.get_env_info(clean)

    def create_env(
        self,
        name: str,
        *,
        clone_from: str | None = None,
        description: str = "",
        exist_ok: bool = False,
    ) -> EnvInfo:
        clean = validate_env_name(name)
        target = self.env_dir(clean)
        if target.exists():
            if not exist_ok:
                raise FileExistsError(f"存档环境 '{clean}' 已存在")
            for sub in _ENV_SUBDIRS:
                (target / sub).mkdir(parents=True, exist_ok=True)
            meta_path = target / "env.json"
            if not meta_path.is_file():
                _write_json_atomic(
                    meta_path,
                    {
                        "name": clean,
                        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                        "description": description,
                        "cloned_from": None,
                    },
                )
            return self.get_env_info(clean)

        clean_src: str | None = None
        if clone_from is not None and str(clone_from).strip():
            clean_src = validate_env_name(clone_from)
            if not self.env_exists(clean_src):
                raise FileNotFoundError(f"源存档环境 '{clean_src}' 不存在")
            src_dir = self.env_dir(clean_src)
            target.mkdir(parents=True, exist_ok=True)
            for sub in _CLONE_SUBDIRS:
                src_sub = src_dir / sub
                if src_sub.is_dir():
                    shutil.copytree(src_sub, target / sub, dirs_exist_ok=True)
            src_persona = src_dir / PERSONA_FILENAME
            if src_persona.is_file():
                shutil.copy2(src_persona, target / PERSONA_FILENAME)

        for sub in _ENV_SUBDIRS:
            (target / sub).mkdir(parents=True, exist_ok=True)

        _write_json_atomic(
            target / "env.json",
            {
                "name": clean,
                "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "description": description or (f"克隆自 {clean_src}" if clean_src else ""),
                "cloned_from": clean_src,
            },
        )
        return self.get_env_info(clean)

    def remove_env(self, name: str) -> bool:
        clean = validate_env_name(name)
        target = self.env_dir(clean)
        if not target.exists():
            return False
        assert target.resolve().parent == self.envs_dir.resolve()
        shutil.rmtree(target)
        self.ensure_default_envs()
        return True

    def reset_env(self, name: str) -> EnvInfo:
        clean = validate_env_name(name)
        if not self.env_exists(clean):
            raise FileNotFoundError(f"存档环境 '{clean}' 不存在")
        target = self.env_dir(clean)
        for sub in ("memory", "sessions"):
            sub_path = target / sub
            if sub_path.exists():
                shutil.rmtree(sub_path)
            sub_path.mkdir(parents=True, exist_ok=True)
        return self.get_env_info(clean)

    def persona_path(self, name: str) -> Path:
        return self.env_dir(name) / PERSONA_FILENAME

    def get_persona(self, name: str, *, include_global_fallback: bool = False) -> str:
        clean = validate_env_name(name)
        if not self.env_exists(clean):
            raise FileNotFoundError(f"存档环境 '{clean}' 不存在")
        return load_persona_from_dir(
            self.env_dir(clean),
            fallback_root=self.root_dir if include_global_fallback else None,
        )

    def set_persona(self, name: str, text: str) -> Path:
        clean = validate_env_name(name)
        if not self.env_exists(clean):
            raise FileNotFoundError(f"存档环境 '{clean}' 不存在")
        clean_text = str(text or "").strip()
        if len(clean_text) > MAX_PERSONA_CHARS:
            raise ValueError(f"人格提示词不能超过 {MAX_PERSONA_CHARS} 字（当前 {len(clean_text)} 字）")
        target = self.persona_path(clean)
        if not clean_text:
            if target.is_file():
                target.unlink()
            return target
        _write_text_atomic(target, f"{clean_text}\n")
        return target

    def clear_persona(self, name: str) -> bool:
        clean = validate_env_name(name)
        if not self.env_exists(clean):
            raise FileNotFoundError(f"存档环境 '{clean}' 不存在")
        target = self.persona_path(clean)
        if not target.is_file():
            return False
        target.unlink()
        return True

    def get_env_info(self, name: str, *, _active_name: str | None = None) -> EnvInfo:
        clean = validate_env_name(name)
        target = self.env_dir(clean)
        if not target.exists():
            raise FileNotFoundError(f"存档环境 '{clean}' 不存在")
        active_name = _active_name if _active_name is not None else (self._read_active_raw() or DEFAULT_CHAT_ENV)
        description = ""
        created_at = ""
        cloned_from: str | None = None
        meta_path = target / "env.json"
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(meta, dict):
                    description = str(meta.get("description") or "")
                    created_at = str(meta.get("created_at") or "")
                    raw_cf = meta.get("cloned_from")
                    cloned_from = str(raw_cf).strip() or None if raw_cf else None
            except (OSError, ValueError):
                pass
        return EnvInfo(
            name=clean,
            path=target,
            active=(clean == active_name),
            description=description,
            created_at=created_at,
            cloned_from=cloned_from,
            memory_count=_count_memories(target),
            archive_count=_count_archives(target),
            session_count=_count_sessions(target),
            has_persona=_has_persona_file(target),
        )

    def list_envs(self) -> list[EnvInfo]:
        self.ensure_default_envs()
        active = self.get_active_env()
        items: list[EnvInfo] = []
        if self.envs_dir.is_dir():
            for child in sorted(self.envs_dir.iterdir(), key=lambda p: p.name.lower()):
                if not child.is_dir():
                    continue
                try:
                    validate_env_name(child.name)
                except ValueError:
                    continue
                items.append(self.get_env_info(child.name, _active_name=active))

        def _sort_key(info: EnvInfo) -> tuple[int, str]:
            rank = 0 if info.name == DEFAULT_CHAT_ENV else (1 if info.name == DEFAULT_LAB_ENV else 2)
            return (rank, info.name.lower())

        items.sort(key=_sort_key)
        return items

    def resolve_for_chat(self, env_name: str | None = None) -> EnvInfo:
        self.ensure_default_envs()
        target_name = (
            validate_env_name(env_name)
            if (env_name is not None and str(env_name).strip())
            else self.get_active_env()
        )
        if target_name == DEFAULT_CHAT_ENV and not self.env_exists(target_name):
            return self.create_env(DEFAULT_CHAT_ENV, description="默认日常对话存档", exist_ok=True)
        if not self.env_exists(target_name):
            raise FileNotFoundError(
                f"存档环境 '{target_name}' 不存在，请先创建：python scripts/lab.py env create {target_name}"
            )
        return self.get_env_info(target_name)

    def resolve_for_lab(self, env_name: str | None = None) -> EnvInfo:
        self.ensure_default_envs()
        target_name = (
            validate_env_name(env_name)
            if (env_name is not None and str(env_name).strip())
            else DEFAULT_LAB_ENV
        )
        if target_name == DEFAULT_LAB_ENV and not self.env_exists(target_name):
            return self.create_env(DEFAULT_LAB_ENV, description="实验台默认沙盒存档", exist_ok=True)
        if not self.env_exists(target_name):
            raise FileNotFoundError(
                f"存档环境 '{target_name}' 不存在，请先创建：python scripts/lab.py env create {target_name}"
            )
        return self.get_env_info(target_name)
