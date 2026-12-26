"""Asynchronous memory subsystem with episode buffering, near-dup merge, decay, and refractory."""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
from typing import Any, Protocol

from m_agent.contracts.clock import CancelHandle, RuntimeContext
from m_agent.contracts.signals import BroadcastPacket, SignalKind
from m_agent.subsystems.archive import ArchiveStore
from m_agent.subsystems.base import BaseSubsystem

_LEADING_TAG_RE = re.compile(r"^[（(][^）)]{1,12}[）)]\s*")
_TOOL_WRAP_RE = re.compile(r"^（工具返回\s*·\s*[^）]+）\s*")
_NON_WORD_RE = re.compile(r"[\s，。！？、；：:\"'“”‘’（）()\[\]{}<>『』,.!?;\\/\-—…·]+")

_ENCODE_KINDS = frozenset({
    SignalKind.SENSORY_ONSET,
    SignalKind.THOUGHT,
    SignalKind.VOLITION,
    SignalKind.MEMORY_ECHO,
})
_RETRIEVE_KINDS = frozenset({
    SignalKind.SENSORY_ONSET,
    SignalKind.THOUGHT,
    SignalKind.VOLITION,
    SignalKind.MEMORY_ECHO,
    SignalKind.EPISODIC_INTENTION,
    SignalKind.LONG_TERM_DRIVE,
})

DEFAULT_STABILITY_MS = 24 * 3_600_000
SEEDED_STABILITY_MS = 7 * 24 * 3_600_000
MAX_STABILITY_MS = 30 * 24 * 3_600_000
RETENTION_FLOOR = 0.05
_REINFORCE_FACTOR = 1.35
_KEYWORD_MERGE_THRESHOLD = 0.85
_EMBEDDING_MERGE_THRESHOLD = 0.88


def _normalize_text(text: str) -> str:
    s = _LEADING_TAG_RE.sub("", text.strip())
    s = _NON_WORD_RE.sub("", s).lower()
    return s


def _char_bigrams(text: str) -> set[str]:
    norm = _normalize_text(text)
    if not norm:
        return set()
    if len(norm) == 1:
        return {norm}
    return {norm[i : i + 2] for i in range(len(norm) - 1)}


def _bigram_jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if inter == 0:
        return 0.0
    union = len(a | b)
    return inter / union if union > 0 else 0.0


def _cosine(a: list[float], b: list[float]) -> float:
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    denom = math.sqrt(na) * math.sqrt(nb)
    if denom <= 0.0 or not math.isfinite(denom):
        return 0.0
    return dot / denom


def _init_entry_meta(meta: dict[str, Any] | None) -> dict[str, Any]:
    m = dict(meta or {})
    created = m.get("created_ms")
    if "last_active_ms" not in m and isinstance(created, (int, float)):
        m["last_active_ms"] = int(created)
    if "stability_ms" not in m:
        m["stability_ms"] = float(SEEDED_STABILITY_MS if m.get("seeded", False) else DEFAULT_STABILITY_MS)
    if "reinforce_count" not in m:
        m["reinforce_count"] = 1
    return m


def _retention(meta: dict[str, Any], now_ms: int | None) -> float:
    if now_ms is None:
        return 1.0
    last_raw = meta.get("last_active_ms", meta.get("created_ms", now_ms))
    last_ms = float(last_raw) if isinstance(last_raw, (int, float)) else float(now_ms)
    stab_default = SEEDED_STABILITY_MS if meta.get("seeded", False) else DEFAULT_STABILITY_MS
    stab_raw = meta.get("stability_ms", stab_default)
    stab = float(stab_raw) if isinstance(stab_raw, (int, float)) else float(stab_default)
    if stab <= 0.0:
        return 0.0
    dt = max(0.0, float(now_ms) - last_ms)
    return math.exp(-dt / stab)


def _reinforce_meta(existing: dict[str, Any], incoming: dict[str, Any] | None = None, *, now_ms: int | None = None) -> None:
    inc = incoming or {}
    if now_ms is not None:
        existing["last_active_ms"] = int(now_ms)
    elif isinstance(inc.get("created_ms"), (int, float)):
        cur_last = existing.get("last_active_ms")
        inc_ms = int(inc["created_ms"])
        existing["last_active_ms"] = max(int(cur_last), inc_ms) if isinstance(cur_last, (int, float)) else inc_ms

    stab_default = SEEDED_STABILITY_MS if existing.get("seeded", False) else DEFAULT_STABILITY_MS
    cur_stab = float(existing.get("stability_ms", stab_default))
    existing["stability_ms"] = float(min(MAX_STABILITY_MS, max(1.0, cur_stab) * _REINFORCE_FACTOR))
    existing["reinforce_count"] = int(existing.get("reinforce_count", 1)) + 1

    if inc.get("seeded"):
        existing["seeded"] = True
    if inc.get("archive_id") and not existing.get("archive_id"):
        existing["archive_id"] = inc["archive_id"]
    if inc.get("source_signal_ids"):
        merged_ids = list(dict.fromkeys([*existing.get("source_signal_ids", ()), *inc["source_signal_ids"]]))
        existing["source_signal_ids"] = merged_ids[-16:]


@dataclass(frozen=True)
class _EpisodeEvent:
    timestamp_ms: int
    signal_id: str
    kind: SignalKind
    text: str
    urgency_u: float
    is_unclosed: bool


@dataclass(frozen=True)
class MemoryHit:
    """Single retrieved memory entry with similarity score."""

    entry_id: str
    text: str
    score: float
    meta: dict[str, Any]


class MemoryStore(Protocol):
    """Storage backend protocol for asynchronous memory retrieval."""

    default_threshold: float

    async def add(self, text: str, meta: dict[str, Any] | None = None) -> str: ...

    async def search(self, text: str, k: int = 5) -> list[MemoryHit]: ...


class KeywordMemoryStore:
    """Deterministic char-bigram Jaccard store (zero real I/O, VirtualClock-safe)."""

    default_threshold: float = 0.25

    def __init__(self, *, merge_threshold: float = _KEYWORD_MERGE_THRESHOLD) -> None:
        self._seq: int = 0
        self._merge_threshold = float(merge_threshold)
        self._entries: list[tuple[str, str, set[str], dict[str, Any]]] = []

    def known_texts(self) -> set[str]:
        return {text for _, text, _, _ in self._entries}

    def touch(self, entry_id: str, now_ms: int) -> None:
        for _eid, _text, _grams, meta in self._entries:
            if _eid == entry_id:
                _reinforce_meta(meta, now_ms=now_ms)
                return

    async def add(self, text: str, meta: dict[str, Any] | None = None) -> str:
        clean = str(text).strip()
        norm = _normalize_text(clean)
        grams = _char_bigrams(clean)
        m = _init_entry_meta(meta)

        best_idx = -1
        best_sim = -1.0
        for idx, (_eid, entry_text, e_grams, _emeta) in enumerate(self._entries):
            if norm and _normalize_text(entry_text) == norm:
                best_idx = idx
                best_sim = 1.0
                break
            sim = _bigram_jaccard(grams, e_grams)
            if sim > best_sim:
                best_sim = sim
                best_idx = idx

        if best_idx >= 0 and best_sim >= self._merge_threshold:
            eid, _etext, _egrams, emeta = self._entries[best_idx]
            _reinforce_meta(emeta, m)
            return eid

        self._seq += 1
        eid = f"mem:{self._seq}"
        self._entries.append((eid, clean, grams, m))
        return eid

    async def search(self, text: str, k: int = 5, *, now_ms: int | None = None) -> list[MemoryHit]:
        if now_ms is not None and self._entries:
            self._entries = [
                row
                for row in self._entries
                if row[3].get("seeded", False) or _retention(row[3], now_ms) >= RETENTION_FLOOR
            ]
        q_grams = _char_bigrams(text)
        if not q_grams:
            return []
        hits: list[MemoryHit] = []
        for eid, entry_text, e_grams, meta in self._entries:
            score = _bigram_jaccard(q_grams, e_grams)
            if score <= 0.0:
                continue
            hits.append(MemoryHit(entry_id=eid, text=entry_text, score=score, meta=dict(meta)))
        hits.sort(key=lambda h: (-h.score, h.entry_id))
        return hits[: max(1, int(k))]


class EmbeddingMemoryStore:
    """Vector memory store backed by an EmbeddingClient with JSONL persistence."""

    default_threshold: float = 0.55

    def __init__(
        self,
        client: Any,
        path: str | Path = "data/memory/entries.jsonl",
        *,
        merge_threshold: float = _EMBEDDING_MERGE_THRESHOLD,
    ) -> None:
        self._client = client
        self._path = Path(path)
        self._merge_threshold = float(merge_threshold)
        self._seq: int = 0
        self._entries: list[tuple[str, str, list[float], dict[str, Any]]] = []
        self._query_cache: dict[str, list[float]] = {}
        self._load()

    def known_texts(self) -> set[str]:
        return {text for _, text, _, _ in self._entries}

    def touch(self, entry_id: str, now_ms: int) -> None:
        for eid, _text, _vec, meta in self._entries:
            if eid == entry_id:
                _reinforce_meta(meta, now_ms=now_ms)
                self._rewrite_disk()
                return

    @staticmethod
    def _public_meta(meta: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in meta.items() if not str(k).startswith("_")}

    def _load(self) -> None:
        if not self._path.is_file():
            return
        with self._path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                eid = str(row.get("entry_id", ""))
                text = str(row.get("text", ""))
                vec = row.get("embedding")
                raw_meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
                if eid and text and isinstance(vec, list):
                    loaded_meta = _init_entry_meta(raw_meta)
                    loaded_meta["_preloaded"] = True
                    self._entries.append((eid, text, [float(v) for v in vec], loaded_meta))
                    m = re.search(r"(\d+)$", eid)
                    if m:
                        self._seq = max(self._seq, int(m.group(1)))

    def _append_disk(self, eid: str, text: str, vec: list[float], meta: dict[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {"entry_id": eid, "text": text, "embedding": vec, "meta": self._public_meta(meta)},
                    ensure_ascii=False,
                    allow_nan=False,
                )
                + "\n"
            )

    def _rewrite_disk(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self._path.with_suffix(self._path.suffix + ".tmp")
        with tmp_path.open("w", encoding="utf-8") as fh:
            for eid, text, vec, meta in self._entries:
                fh.write(
                    json.dumps(
                        {"entry_id": eid, "text": text, "embedding": vec, "meta": self._public_meta(meta)},
                        ensure_ascii=False,
                        allow_nan=False,
                    )
                    + "\n"
                )
        os.replace(tmp_path, self._path)

    async def _embed_one(self, text: str) -> list[float]:
        cached = self._query_cache.get(text)
        if cached is not None:
            return cached
        vectors = await self._client.embed([text])
        vec = [float(v) for v in vectors[0]]
        if len(self._query_cache) > 256:
            self._query_cache.pop(next(iter(self._query_cache)))
        self._query_cache[text] = vec
        return vec

    async def add(self, text: str, meta: dict[str, Any] | None = None) -> str:
        clean = str(text).strip()
        vec = await self._embed_one(clean)
        m = _init_entry_meta(meta)

        best_idx = -1
        best_sim = -1.0
        for idx, (_eid, _etext, e_vec, _emeta) in enumerate(self._entries):
            if len(e_vec) != len(vec):
                continue
            sim = _cosine(vec, e_vec)
            if sim > best_sim:
                best_sim = sim
                best_idx = idx

        if best_idx >= 0 and best_sim >= self._merge_threshold:
            eid, _etext, _evec, emeta = self._entries[best_idx]
            _reinforce_meta(emeta, m)
            self._rewrite_disk()
            return eid

        self._seq += 1
        eid = f"emb:{self._seq}"
        self._entries.append((eid, clean, vec, m))
        self._append_disk(eid, clean, vec, m)
        return eid

    async def search(self, text: str, k: int = 5, *, now_ms: int | None = None) -> list[MemoryHit]:
        if now_ms is not None and self._entries:
            before = len(self._entries)
            self._entries = [
                row
                for row in self._entries
                if row[3].get("seeded", False) or _retention(row[3], now_ms) >= RETENTION_FLOOR
            ]
            if len(self._entries) != before:
                self._rewrite_disk()
        if not self._entries:
            return []
        clean = str(text).strip()
        if not clean:
            return []
        q_vec = await self._embed_one(clean)
        hits: list[MemoryHit] = []
        for eid, entry_text, e_vec, meta in self._entries:
            if len(e_vec) != len(q_vec):
                continue
            score = _cosine(q_vec, e_vec)
            hits.append(MemoryHit(entry_id=eid, text=entry_text, score=score, meta=dict(meta)))
        hits.sort(key=lambda h: (-h.score, h.entry_id))
        return hits[: max(1, int(k))]


def _synthesize_gist(items: list[_EpisodeEvent], limit: int = 240) -> str:
    unique: list[str] = []
    seen: set[str] = set()
    for ev in items:
        s = ev.text.strip()
        if not s or s in seen:
            continue
        seen.add(s)
        unique.append(s)
    if not unique:
        return ""
    gist = unique[0] if len(unique) == 1 else " | ".join(unique)
    if len(gist) > limit:
        return gist[: limit - 1] + "…"
    return gist


def _extract_episode_impressions(
    items: list[_EpisodeEvent],
    *,
    max_items: int = 20,
    limit: int = 240,
) -> list[str]:
    """Preserve per-line impressions for multi-line perceptions while keeping single-line episodes as one gist."""
    if not any("\n" in ev.text for ev in items):
        gist = _synthesize_gist(items, limit=limit)
        return [gist] if gist else []

    out: list[str] = []
    seen: set[str] = set()
    single_line_events: list[_EpisodeEvent] = []

    def _add(text: str) -> None:
        clean = text.strip()
        if not clean:
            return
        if len(clean) > limit:
            clean = clean[: limit - 1] + "…"
        if clean not in seen and len(out) < max_items:
            seen.add(clean)
            out.append(clean)

    for ev in items:
        if "\n" in ev.text:
            for idx, raw_line in enumerate(ev.text.splitlines()):
                line = raw_line.strip()
                if idx == 0:
                    line = _TOOL_WRAP_RE.sub("", line).strip()
                if len(line) < 6:
                    continue
                _add(line)
        else:
            single_line_events.append(ev)

    if single_line_events and len(out) < max_items:
        _add(_synthesize_gist(single_line_events, limit=limit))

    return out


class MemorySubsystem(BaseSubsystem):
    """Autonomous memory encoder (episode-buffered & gated) and async associative retriever."""

    def __init__(
        self,
        store: MemoryStore,
        *,
        archive: ArchiveStore | None = None,
        refractory_ms: int = 30 * 60_000,
        recent_exclusion_ms: int = 60_000,
        min_latency_ms: int = 800,
        episode_gap_ms: int = 15_000,
        episode_max_ms: int = 45_000,
        min_encode_urgency: float = 0.75,
        threshold: float | None = None,
        name: str = "memory",
    ) -> None:
        super().__init__(name)
        self.store = store
        self.archive = archive
        self.refractory_ms = int(refractory_ms)
        self.recent_exclusion_ms = int(recent_exclusion_ms)
        self.min_latency_ms = int(min_latency_ms)
        self.episode_gap_ms = max(0, int(episode_gap_ms))
        self.episode_max_ms = max(1, int(episode_max_ms))
        self.min_encode_urgency = float(min_encode_urgency)
        self.threshold = float(store.default_threshold if threshold is None else threshold)

        known_fn = getattr(store, "known_texts", None)
        self._encoded_texts: set[str] = set(known_fn()) if callable(known_fn) else set()
        self._last_recalled_ms: dict[str, int] = {}
        self._episode_items: list[_EpisodeEvent] = []
        self._episode_start_ms: int | None = None
        self._flush_handle: CancelHandle | None = None

    def add_memory(self, text: str, meta: dict[str, Any] | None = None) -> None:
        clean = str(text).strip()
        if not clean:
            return
        now = self.ctx.now_ms()
        entry_meta = {"created_ms": now, "seeded": True, **(meta or {})}
        self._encoded_texts.add(clean)

        async def _store() -> None:
            await self.store.add(clean, entry_meta)

        self.ctx.spawn(_store())

    async def _search_store(self, query: str, *, k: int = 5, now_ms: int | None = None) -> list[MemoryHit]:
        try:
            return await self.store.search(query, k=k, now_ms=now_ms)  # type: ignore[call-arg]
        except TypeError:
            return await self.store.search(query, k=k)

    def _is_eligible(self, hit: MemoryHit, focus_id: str, now_ms: int) -> bool:
        if hit.score < self.threshold:
            return False
        if hit.meta.get("source_signal_id") == focus_id:
            return False
        src_ids = hit.meta.get("source_signal_ids")
        if isinstance(src_ids, (list, tuple, set)) and focus_id in src_ids:
            return False
        if not hit.meta.get("seeded", False) and not hit.meta.get("_preloaded", False):
            created_ms = hit.meta.get("created_ms")
            if isinstance(created_ms, (int, float)) and 0 <= (now_ms - created_ms) < self.recent_exclusion_ms:
                return False
        last_rec = self._last_recalled_ms.get(hit.entry_id)
        if last_rec is not None and 0 <= (now_ms - last_rec) < self.refractory_ms:
            return False
        norm_txt = _normalize_text(hit.text)
        if norm_txt:
            last_txt = self._last_recalled_ms.get(f"text:{norm_txt}")
            if last_txt is not None and 0 <= (now_ms - last_txt) < self.refractory_ms:
                return False
        return True

    def _cancel_flush_timer(self) -> None:
        if self._flush_handle is not None:
            self._flush_handle.cancel()
            self._flush_handle = None

    def _on_episode_timer(self) -> None:
        self._flush_handle = None
        self._flush_episode()

    def _flush_episode(self) -> None:
        self._cancel_flush_timer()
        if not self._episode_items:
            self._episode_start_ms = None
            return
        items = self._episode_items
        self._episode_items = []
        self._episode_start_ms = None

        engaged = any(
            ev.kind == SignalKind.VOLITION
            or ev.is_unclosed
            or ev.kind == SignalKind.MEMORY_ECHO
            for ev in items
        )
        if not engaged:
            return

        content_items = [ev for ev in items if ev.kind != SignalKind.MEMORY_ECHO]
        if not content_items:
            return

        gist = _synthesize_gist(content_items)
        impressions = _extract_episode_impressions(content_items)
        if not gist or not impressions:
            return
        end_ms = content_items[-1].timestamp_ms
        lines = [f"[{ev.kind.value}] {ev.text}" for ev in content_items]
        enc_meta: dict[str, Any] = {
            "created_ms": end_ms,
            "source_signal_id": content_items[-1].signal_id,
            "source_signal_ids": [ev.signal_id for ev in content_items],
            "kind": content_items[-1].kind.value,
        }
        merge_thr = float(getattr(self.store, "_merge_threshold", _KEYWORD_MERGE_THRESHOLD))

        async def _consolidate() -> None:
            is_near_dup = False
            if len(impressions) == 1:
                existing = await self._search_store(gist, k=1, now_ms=end_ms)
                if existing and existing[0].score >= merge_thr:
                    is_near_dup = True

            if self.archive is not None and not is_near_dup and gist not in self._encoded_texts:
                arc_id = await self.archive.record_episode(
                    gist,
                    lines,
                    created_ms=end_ms,
                    meta={"source_signal_ids": enc_meta["source_signal_ids"]},
                )
                enc_meta["archive_id"] = arc_id

            self._encoded_texts.add(gist)
            for imp in impressions:
                self._encoded_texts.add(imp)
                await self.store.add(imp, dict(enc_meta))

        self.ctx.spawn(_consolidate())

    def on_broadcast(self, packet: BroadcastPacket, ctx: RuntimeContext) -> None:
        focus = packet.focus
        text = str(focus.payload.get("text", "")).strip()
        if not text:
            return

        tool_name = str(focus.payload.get("tool") or "").strip().lower()

        # (a) Episode-buffered & endogenously gated encoding (skip outbound tool commands only;
        # returned tool perceptions are ordinary sensory experiences on the stage).
        if focus.kind in _ENCODE_KINDS and not tool_name:
            ev = _EpisodeEvent(
                timestamp_ms=packet.timestamp_ms,
                signal_id=focus.signal_id,
                kind=focus.kind,
                text=text,
                urgency_u=float(packet.focus_urgency_u),
                is_unclosed=bool(focus.is_unclosed),
            )
            if self._episode_start_ms is None:
                self._episode_start_ms = packet.timestamp_ms
            self._episode_items.append(ev)

            if self.episode_gap_ms <= 0:
                self._flush_episode()
            else:
                self._cancel_flush_timer()
                target_ms = min(
                    self._episode_start_ms + self.episode_max_ms,
                    packet.timestamp_ms + self.episode_gap_ms,
                )
                if target_ms <= packet.timestamp_ms:
                    self._flush_episode()
                else:
                    self._flush_handle = ctx.schedule_at(target_ms, self._on_episode_timer)

        # (b) Asynchronous associative retrieval combining Focus + on-stage Stage context,
        # with endogenous ArchiveStore deep recall for unclosed seeking thoughts.
        if focus.kind in _RETRIEVE_KINDS and not tool_name:
            start_ms = ctx.now_ms()
            focus_id = focus.signal_id
            focus_query = str(focus.payload.get("raw_text", text)).strip()
            stage_snippets: list[str] = []
            for item in packet.stage:
                if item.signal_id == focus_id or item.source == self._name:
                    continue
                if item.kind == SignalKind.EFFERENCE_COPY:
                    continue
                st_txt = str(item.payload.get("raw_text") or item.payload.get("text") or "").strip()
                st_txt = _LEADING_TAG_RE.sub("", st_txt).strip()
                if st_txt and st_txt != focus_query:
                    stage_snippets.append(st_txt)
                if len(stage_snippets) >= 2:
                    break
            context_query = f"{focus_query} {' '.join(stage_snippets)}".strip() if stage_snippets else ""
            is_deep_recall_thought = (
                focus.kind == SignalKind.THOUGHT and bool(focus.is_unclosed) and self.archive is not None
            )

            async def _retrieve() -> None:
                merged: dict[str, MemoryHit] = {}
                for h in await self._search_store(focus_query, k=5, now_ms=start_ms):
                    merged[h.entry_id] = h
                if context_query:
                    for h in await self._search_store(context_query, k=5, now_ms=start_ms):
                        adj_score = 0.88 * h.score
                        prev = merged.get(h.entry_id)
                        if prev is None or adj_score > prev.score:
                            merged[h.entry_id] = MemoryHit(
                                entry_id=h.entry_id,
                                text=h.text,
                                score=adj_score,
                                meta=h.meta,
                            )

                hits = sorted(merged.values(), key=lambda h: (-h.score, h.entry_id))
                now = ctx.now_ms()
                chosen: MemoryHit | None = None
                for hit in hits:
                    if self._is_eligible(hit, focus_id, now):
                        chosen = hit
                        break

                # Deep archival fallback on unclosed seeking thoughts.
                chosen_archive: tuple[str, str, str] | None = None  # (rec_key, archive_id, body_text)
                if chosen is None and is_deep_recall_thought and self.archive is not None:
                    arc_hits = await self.archive.search_archive(focus_query, k=3)
                    arc_now = ctx.now_ms()
                    for ah in arc_hits:
                        rec_key = f"archive:{ah.archive_id}"
                        last_rec = self._last_recalled_ms.get(rec_key)
                        if last_rec is not None and 0 <= (arc_now - last_rec) < self.refractory_ms:
                            continue
                        body = ah.detail if ah.detail and ah.detail != ah.summary else ah.summary
                        body = body.strip()
                        if not body:
                            continue
                        norm_body = _normalize_text(body)
                        if norm_body:
                            last_txt = self._last_recalled_ms.get(f"text:{norm_body}")
                            if last_txt is not None and 0 <= (arc_now - last_txt) < self.refractory_ms:
                                continue
                        chosen_archive = (rec_key, ah.archive_id, body)
                        break

                if chosen is None and chosen_archive is None:
                    return

                elapsed = ctx.now_ms() - start_ms
                if elapsed < self.min_latency_ms:
                    await ctx.sleep(self.min_latency_ms - elapsed)

                emit_now = ctx.now_ms()
                if chosen is not None:
                    if not self._is_eligible(chosen, focus_id, emit_now):
                        return
                    self._last_recalled_ms[chosen.entry_id] = emit_now
                    norm_chosen = _normalize_text(chosen.text)
                    if norm_chosen:
                        self._last_recalled_ms[f"text:{norm_chosen}"] = emit_now
                    touch_fn = getattr(self.store, "touch", None)
                    if callable(touch_fn):
                        touch_fn(chosen.entry_id, emit_now)

                    denom = max(1e-6, 1.0 - self.threshold)
                    norm = max(0.0, min(1.0, (chosen.score - self.threshold) / denom))
                    u0 = 0.30 + 0.55 * norm
                    echo_payload: dict[str, Any] = {
                        "text": f"（记忆回声）{chosen.text}",
                        "raw_text": chosen.text,
                        "entry_id": chosen.entry_id,
                        "score": round(chosen.score, 4),
                        "reply_to": focus_id,
                    }
                    if chosen.meta.get("archive_id"):
                        echo_payload["archive_id"] = chosen.meta["archive_id"]
                    self.emit(
                        SignalKind.MEMORY_ECHO,
                        echo_payload,
                        p0=0.70,
                        u0=u0,
                        tau_p_ms=20_000.0,
                        tau_r_ms=1000.0,
                        kappa=0.0,
                    )
                    return

                assert chosen_archive is not None
                rec_key, arc_id, body_text = chosen_archive
                last_rec = self._last_recalled_ms.get(rec_key)
                if last_rec is not None and 0 <= (emit_now - last_rec) < self.refractory_ms:
                    return
                norm_body = _normalize_text(body_text)
                if norm_body:
                    last_txt = self._last_recalled_ms.get(f"text:{norm_body}")
                    if last_txt is not None and 0 <= (emit_now - last_txt) < self.refractory_ms:
                        return
                self._last_recalled_ms[rec_key] = emit_now
                if norm_body:
                    self._last_recalled_ms[f"text:{norm_body}"] = emit_now

                # Reinforce the recalled archive entry back into the active memory store.
                await self.store.add(
                    body_text,
                    {
                        "created_ms": emit_now,
                        "last_active_ms": emit_now,
                        "archive_id": arc_id,
                        "source_signal_id": focus_id,
                        "source_signal_ids": [focus_id],
                    },
                )
                echo_payload = {
                    "text": f"（记忆回声）{body_text}",
                    "raw_text": body_text,
                    "archive_id": arc_id,
                    "deep_recall": True,
                    "reply_to": focus_id,
                }
                self.emit(
                    SignalKind.MEMORY_ECHO,
                    echo_payload,
                    p0=0.70,
                    u0=0.68,
                    tau_p_ms=20_000.0,
                    tau_r_ms=1000.0,
                    kappa=0.0,
                )

            ctx.spawn(_retrieve())
