"""Tool-side archival memory store backed by stdlib SQLite FTS5 + sim-day Markdown logs."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sqlite3
from typing import Any, Protocol

_DAY_MS = 24 * 3_600_000
_HOUR_MS = 3_600_000
_MIN_MS = 60_000

_ASCII_WORD_RE = re.compile(r"[a-z0-9_]+")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_MAX_QUERY_TOKENS = 32


def _format_sim_time(ms: int) -> tuple[int, str]:
    """Format monotonic simulation milliseconds into (1-based day, 'Day N HH:MM:SS')."""
    total = max(0, int(ms))
    day = (total // _DAY_MS) + 1
    rem = total % _DAY_MS
    hh = rem // _HOUR_MS
    mm = (rem % _HOUR_MS) // _MIN_MS
    ss = (rem % _MIN_MS) // 1000
    return day, f"Day {day} {hh:02d}:{mm:02d}:{ss:02d}"


def _fts_tokens(text: str) -> list[str]:
    """Extract lowercase ASCII words plus CJK unigrams and bigrams for FTS5 indexing."""
    s = str(text or "").lower()
    tokens: list[str] = []
    for m in _ASCII_WORD_RE.finditer(s):
        tokens.append(m.group(0))
    for m in _CJK_RUN_RE.finditer(s):
        run = m.group(0)
        for ch in run:
            tokens.append(ch)
        for i in range(len(run) - 1):
            tokens.append(run[i : i + 2])
    return tokens


def _unique_query_tokens(query: str) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for tok in _fts_tokens(query):
        if tok in seen:
            continue
        seen.add(tok)
        out.append(tok)
        if len(out) >= _MAX_QUERY_TOKENS:
            break
    return out


def _fts_match_expr(tokens: Sequence[str]) -> str:
    escaped = ['"' + tok.replace('"', '""') + '"' for tok in tokens if tok]
    return " OR ".join(escaped)


@dataclass(frozen=True)
class ArchiveHit:
    """Single result returned from tool-side archival strong recall."""

    archive_id: str
    kind: str
    summary: str
    detail: str
    created_ms: int
    score: float


class ArchiveStore(Protocol):
    """Protocol for tool-side persistent archival memory (independent of broadcast bus)."""

    async def record_episode(
        self,
        summary: str,
        lines: Sequence[str],
        *,
        created_ms: int,
        meta: dict[str, Any] | None = None,
    ) -> str: ...

    async def write_memo(
        self,
        text: str,
        *,
        created_ms: int,
        meta: dict[str, Any] | None = None,
    ) -> str: ...

    async def search_archive(self, query: str, *, k: int = 3) -> list[ArchiveHit]: ...

    def close(self) -> None: ...


class InMemoryArchiveStore:
    """Pure in-memory archive store using token Jaccard + substring bonus (VirtualClock-safe)."""

    def __init__(self) -> None:
        self._seq: int = 0
        self._entries: list[tuple[str, int, str, str, str, set[str], dict[str, Any]]] = []

    async def record_episode(
        self,
        summary: str,
        lines: Sequence[str],
        *,
        created_ms: int,
        meta: dict[str, Any] | None = None,
    ) -> str:
        self._seq += 1
        aid = f"arc:{self._seq}"
        clean_sum = str(summary).strip()
        detail = "\n".join(str(ln).strip() for ln in lines if str(ln).strip())
        toks = set(_fts_tokens(clean_sum + "\n" + detail))
        self._entries.append((aid, int(created_ms), "episode", clean_sum, detail, toks, dict(meta or {})))
        return aid

    async def write_memo(
        self,
        text: str,
        *,
        created_ms: int,
        meta: dict[str, Any] | None = None,
    ) -> str:
        self._seq += 1
        aid = f"arc:{self._seq}"
        clean = str(text).strip()
        toks = set(_fts_tokens(clean))
        self._entries.append((aid, int(created_ms), "memo", clean, clean, toks, dict(meta or {})))
        return aid

    async def search_archive(self, query: str, *, k: int = 3) -> list[ArchiveHit]:
        clean_q = str(query or "").strip()
        q_toks = set(_unique_query_tokens(clean_q))
        if not q_toks:
            return []
        q_low = clean_q.lower()
        hits: list[ArchiveHit] = []
        for aid, created_ms, kind, summary, detail, e_toks, _meta in self._entries:
            if not e_toks:
                continue
            inter = len(q_toks & e_toks)
            if inter == 0:
                continue
            union = len(q_toks | e_toks)
            score = inter / union if union > 0 else 0.0
            if q_low in summary.lower() or q_low in detail.lower():
                score += 0.5
            hits.append(
                ArchiveHit(
                    archive_id=aid,
                    kind=kind,
                    summary=summary,
                    detail=detail,
                    created_ms=created_ms,
                    score=score,
                )
            )
        hits.sort(key=lambda h: (-h.score, -h.created_ms, h.archive_id))
        return hits[: max(1, int(k))]

    def close(self) -> None:
        return None


class SqliteMarkdownArchiveStore:
    """Zero-dependency archival store using SQLite FTS5 + sim-day Markdown append logs."""

    def __init__(
        self,
        db_path: str | Path,
        markdown_dir: str | Path | None = None,
    ) -> None:
        self._db_path = Path(db_path)
        self._markdown_dir = Path(markdown_dir) if markdown_dir is not None else None
        self._has_fts5: bool = False
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self._db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS archive_entries (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    archive_id TEXT UNIQUE NOT NULL,
                    created_ms INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    detail TEXT NOT NULL,
                    meta_json TEXT NOT NULL
                )
                """
            )
            try:
                conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS archive_fts
                    USING fts5(archive_id UNINDEXED, tokens)
                    """
                )
                self._has_fts5 = True
            except sqlite3.OperationalError:
                self._has_fts5 = False
            conn.commit()
        finally:
            conn.close()

    def _append_markdown(
        self,
        archive_id: str,
        created_ms: int,
        kind: str,
        summary: str,
        detail: str,
    ) -> None:
        if self._markdown_dir is None:
            return
        self._markdown_dir.mkdir(parents=True, exist_ok=True)
        day, stamp = _format_sim_time(created_ms)
        md_path = self._markdown_dir / f"sim-day-{day:03d}.md"
        is_new = not md_path.exists()
        with md_path.open("a", encoding="utf-8") as fh:
            if is_new:
                fh.write(f"# M-Agent Archive · Day {day}\n\n")
            fh.write(f"## [{archive_id}] {stamp} · {kind}\n\n")
            fh.write(f"**摘要**：{summary}\n\n")
            if detail and detail != summary:
                for line in detail.splitlines():
                    fh.write(f"- {line}\n")
                fh.write("\n")

    def _insert_entry(
        self,
        kind: str,
        summary: str,
        detail: str,
        created_ms: int,
        meta: dict[str, Any] | None,
    ) -> str:
        clean_sum = str(summary).strip()
        clean_det = str(detail).strip()
        meta_json = json.dumps(dict(meta or {}), ensure_ascii=False, allow_nan=False)
        tokens_str = " ".join(_fts_tokens(clean_sum + "\n" + clean_det))

        conn = self._connect()
        try:
            cur = conn.execute(
                """
                INSERT INTO archive_entries (archive_id, created_ms, kind, summary, detail, meta_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                ("arc:pending", int(created_ms), kind, clean_sum, clean_det, meta_json),
            )
            seq = int(cur.lastrowid)
            aid = f"arc:{seq}"
            conn.execute(
                "UPDATE archive_entries SET archive_id = ? WHERE seq = ?",
                (aid, seq),
            )
            if self._has_fts5 and tokens_str:
                conn.execute(
                    "INSERT INTO archive_fts (archive_id, tokens) VALUES (?, ?)",
                    (aid, tokens_str),
                )
            conn.commit()
        finally:
            conn.close()

        self._append_markdown(aid, int(created_ms), kind, clean_sum, clean_det)
        return aid

    async def record_episode(
        self,
        summary: str,
        lines: Sequence[str],
        *,
        created_ms: int,
        meta: dict[str, Any] | None = None,
    ) -> str:
        detail = "\n".join(str(ln).strip() for ln in lines if str(ln).strip())
        return self._insert_entry("episode", summary, detail, created_ms, meta)

    async def write_memo(
        self,
        text: str,
        *,
        created_ms: int,
        meta: dict[str, Any] | None = None,
    ) -> str:
        clean = str(text).strip()
        return self._insert_entry("memo", clean, clean, created_ms, meta)

    def _fallback_search(
        self,
        conn: sqlite3.Connection,
        clean_q: str,
        q_toks: Sequence[str],
        limit: int,
    ) -> list[ArchiveHit]:
        q_set = set(q_toks)
        q_low = clean_q.lower()
        rows = conn.execute(
            "SELECT archive_id, created_ms, kind, summary, detail FROM archive_entries"
        ).fetchall()
        hits: list[ArchiveHit] = []
        for row in rows:
            summary = str(row["summary"])
            detail = str(row["detail"])
            e_set = set(_fts_tokens(summary + "\n" + detail))
            if not e_set:
                continue
            inter = len(q_set & e_set)
            if inter == 0:
                continue
            score = inter / len(q_set | e_set)
            if q_low in summary.lower() or q_low in detail.lower():
                score += 0.5
            hits.append(
                ArchiveHit(
                    archive_id=str(row["archive_id"]),
                    kind=str(row["kind"]),
                    summary=summary,
                    detail=detail,
                    created_ms=int(row["created_ms"]),
                    score=score,
                )
            )
        hits.sort(key=lambda h: (-h.score, -h.created_ms, h.archive_id))
        return hits[:limit]

    async def search_archive(self, query: str, *, k: int = 3) -> list[ArchiveHit]:
        clean_q = str(query or "").strip()
        q_toks = _unique_query_tokens(clean_q)
        if not q_toks:
            return []
        limit = max(1, int(k))

        conn = self._connect()
        try:
            if not self._has_fts5:
                return self._fallback_search(conn, clean_q, q_toks, limit)
            match_expr = _fts_match_expr(q_toks)
            if not match_expr:
                return []
            try:
                rows = conn.execute(
                    """
                    SELECT e.archive_id, e.created_ms, e.kind, e.summary, e.detail,
                           bm25(archive_fts) AS rank
                    FROM archive_fts f
                    JOIN archive_entries e ON e.archive_id = f.archive_id
                    WHERE archive_fts MATCH ?
                    ORDER BY rank ASC, e.created_ms DESC
                    LIMIT ?
                    """,
                    (match_expr, limit),
                ).fetchall()
            except sqlite3.OperationalError:
                return self._fallback_search(conn, clean_q, q_toks, limit)

            q_low = clean_q.lower()
            hits: list[ArchiveHit] = []
            for row in rows:
                summary = str(row["summary"])
                detail = str(row["detail"])
                # FTS5 bm25() returns smaller/more-negative values for better matches.
                rank = float(row["rank"]) if row["rank"] is not None else 0.0
                score = max(0.0, -rank)
                if q_low in summary.lower() or q_low in detail.lower():
                    score += 0.5
                hits.append(
                    ArchiveHit(
                        archive_id=str(row["archive_id"]),
                        kind=str(row["kind"]),
                        summary=summary,
                        detail=detail,
                        created_ms=int(row["created_ms"]),
                        score=score,
                    )
                )
            hits.sort(key=lambda h: (-h.score, -h.created_ms, h.archive_id))
            return hits[:limit]
        finally:
            conn.close()

    def close(self) -> None:
        return None
