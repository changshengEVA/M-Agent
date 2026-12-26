"""Two-stage local autonomous relevance scoring and closure judgment for subsystems."""
from __future__ import annotations

import math
import re
from typing import Any, Protocol
from urllib.parse import urlsplit

from m_agent.adapters.config import Endpoint
from m_agent.adapters.http_json import post_json
from m_agent.contracts.signals import SignalKind

_LEADING_TAG_RE = re.compile(r"^[（(][^）)]{1,12}[）)]\s*")
_NON_WORD_RE = re.compile(r"[\s，。！？、；：:\"'“”‘’（）()\[\]{}<>『』,.!?;\\/\-—…·]+")
_STOP_CHARS = frozenset("的了呢吗吧啊呀哦嗯着过是在有和与把被就也都还很太更这那我你他她它们")

_UNRESOLVED_MARKERS = (
    "还没",
    "尚未",
    "没着落",
    "未完成",
    "没搞定",
    "没回音",
    "不知道",
    "怎么",
    "？",
    "?",
)

_RESOLVED_MARKERS = (
    "搞定",
    "完成",
    "做完",
    "办妥",
    "解决了",
    "已解决",
    "着落了",
    "有着落",
    "拿到offer",
    "拿到了offer",
    "批下来",
    "定下来",
    "已经发",
    "已发",
    "对比完",
    "对比好",
    "处理完",
    "不用了",
    "取消",
)


def _clean_text(text: str) -> str:
    s = _LEADING_TAG_RE.sub("", str(text or "").strip())
    s = _NON_WORD_RE.sub("", s).lower()
    return "".join(ch for ch in s if ch not in _STOP_CHARS)


def _bigrams(clean: str) -> set[str]:
    if not clean:
        return set()
    if len(clean) == 1:
        return {clean}
    return {clean[i : i + 2] for i in range(len(clean) - 1)}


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


def keyword_relevance(concern_text: str, candidate_text: str) -> float:
    """Asymmetric recall-oriented lexical relevance between a concern and broadcast evidence."""
    cc = _clean_text(concern_text)
    cx = _clean_text(candidate_text)
    if not cc or not cx:
        return 0.0
    bc = _bigrams(cc)
    bx = _bigrams(cx)
    uc = set(cc)
    ux = set(cx)
    b_hit = len(bc & bx) / max(1, len(bc))
    u_hit = len(uc & ux) / max(1, len(uc))
    return 0.6 * b_hit + 0.4 * u_hit


class RelevanceScorer(Protocol):
    """Stage-1 local relevance gate filtering unrelated broadcasts cheaply."""

    threshold: float

    async def score(self, concern_text: str, candidate_text: str) -> float: ...


class KeywordRelevanceScorer:
    """Deterministic zero-I/O lexical scorer (safe under VirtualClock)."""

    def __init__(self, threshold: float = 0.30) -> None:
        self.threshold = float(threshold)

    async def score(self, concern_text: str, candidate_text: str) -> float:
        return keyword_relevance(concern_text, candidate_text)


class EmbeddingRelevanceScorer:
    """Async embedding cosine scorer with query cache and lexical fallback on API errors."""

    def __init__(self, client: Any, threshold: float = 0.48) -> None:
        self._client = client
        self.threshold = float(threshold)
        self._cache: dict[str, list[float]] = {}

    async def _embed(self, text: str) -> list[float]:
        clean = str(text or "").strip()
        cached = self._cache.get(clean)
        if cached is not None:
            return cached
        vectors = await self._client.embed([clean])
        vec = [float(v) for v in vectors[0]]
        if len(self._cache) > 256:
            self._cache.pop(next(iter(self._cache)))
        self._cache[clean] = vec
        return vec

    async def score(self, concern_text: str, candidate_text: str) -> float:
        lex = keyword_relevance(concern_text, candidate_text)
        try:
            v1 = await self._embed(concern_text)
            v2 = await self._embed(candidate_text)
            cos = _cosine(v1, v2)
            return max(lex, cos)
        except Exception:
            return lex


class ClosureJudge(Protocol):
    """Stage-2 confirmation gate deciding whether broadcast evidence resolves a concern."""

    async def is_resolved(
        self,
        concern_text: str,
        evidence_text: str,
        evidence_kind: SignalKind,
    ) -> bool: ...


class RuleClosureJudge:
    """Deterministic zero-I/O closure judge (safe under VirtualClock)."""

    async def is_resolved(
        self,
        concern_text: str,
        evidence_text: str,
        evidence_kind: SignalKind,
    ) -> bool:
        del concern_text, evidence_kind
        norm = str(evidence_text or "").strip().lower().replace(" ", "")
        if not norm:
            return False
        if any(marker in norm for marker in _UNRESOLVED_MARKERS):
            return False
        return any(marker in norm for marker in _RESOLVED_MARKERS)


class LLMClosureJudge:
    """Lightweight async YES/NO LLM judge with RuleClosureJudge fallback on failure."""

    def __init__(
        self,
        endpoint: Endpoint,
        *,
        fallback: ClosureJudge | None = None,
    ) -> None:
        self._endpoint = endpoint
        self._fallback = fallback if fallback is not None else RuleClosureJudge()

    async def is_resolved(
        self,
        concern_text: str,
        evidence_text: str,
        evidence_kind: SignalKind,
    ) -> bool:
        system_msg = (
            "你是一个严格的二元判定器。判断下面的【广播证据】是否明确表明【未竟事项】"
            "已经达成、办妥、解决或明确取消。"
            "仅提及该事项、表达焦虑、计划去做或部分讨论，必须回答 NO。"
            "只输出一个英文单词：YES 或 NO。"
        )
        user_msg = (
            f"【未竟事项】：{concern_text}\n"
            f"【证据类型】：{evidence_kind.value}\n"
            f"【广播证据】：{evidence_text}"
        )
        body: dict[str, Any] = {
            "model": self._endpoint.model,
            "messages": [
                {"role": "system", "content": system_msg},
                {"role": "user", "content": user_msg},
            ],
            "temperature": 0.0,
            "max_tokens": 16,
        }
        if (urlsplit(self._endpoint.base_url).hostname or "").lower() == "api.deepseek.com":
            body["thinking"] = {"type": "disabled"}

        try:
            resp = await post_json(self._endpoint, "chat/completions", body)
            choices = resp.get("choices")
            if not isinstance(choices, list) or not choices:
                return await self._fallback.is_resolved(concern_text, evidence_text, evidence_kind)
            msg = choices[0].get("message") if isinstance(choices[0], dict) else None
            content = str(msg.get("content", "")).strip() if isinstance(msg, dict) else ""
            if not content:
                return await self._fallback.is_resolved(concern_text, evidence_text, evidence_kind)
            first = re.split(r"[\s.,!?;:，。！？；：]+", content.upper(), maxsplit=1)[0]
            return first == "YES"
        except Exception:
            return await self._fallback.is_resolved(concern_text, evidence_text, evidence_kind)
