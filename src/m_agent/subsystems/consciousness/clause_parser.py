"""Clause parser extracting <thought> and <volition> tags from streaming LLM text."""
from __future__ import annotations

from dataclasses import dataclass
import re

_TAG_OPEN_RE = re.compile(r"<(thought|volition)([^>]*)>", re.IGNORECASE)
_ATTR_RE = re.compile(r'(\w+)\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s>]+))')
_SENTENCE_END_RE = re.compile(r"[^。！？!?\n]*[。！？!?\n]")


def _parse_attrs(raw: str) -> tuple[bool, str | None]:
    is_open = False
    tool: str | None = None
    for m in _ATTR_RE.finditer(raw):
        key = m.group(1).lower()
        val = (m.group(2) if m.group(2) is not None else (m.group(3) if m.group(3) is not None else m.group(4) or "")).strip()
        if key == "open":
            is_open = val.lower() in {"1", "true", "yes"}
        elif key == "tool" and val:
            tool = val.strip().lower()
    return is_open, tool


@dataclass(frozen=True)
class Clause:
    """Single parsed semantic clause emitted by the consciousness stream."""

    kind: str  # "thought" | "volition"
    text: str
    is_open: bool = False
    tool: str | None = None


class ClauseParser:
    """Incremental parser for <thought>/<volition> XML-like tags with plain-text fallback."""

    def __init__(self) -> None:
        self._buf: str = ""
        self._in_tag: str | None = None
        self._attrs: tuple[bool, str | None] = (False, None)
        self._body: list[str] = []

    def feed(self, chunk: str) -> list[Clause]:
        if not chunk:
            return []
        self._buf += chunk
        return self._drain(flush=False)

    def flush(self) -> list[Clause]:
        return self._drain(flush=True)

    def _drain(self, *, flush: bool) -> list[Clause]:
        out: list[Clause] = []

        while self._buf:
            if self._in_tag is not None:
                close_token = f"</{self._in_tag}>"
                lower_buf = self._buf.lower()
                idx = lower_buf.find(close_token)
                if idx == -1:
                    if flush:
                        self._body.append(self._buf)
                        self._buf = ""
                        text = "".join(self._body).strip()
                        if text or (self._in_tag == "volition" and self._attrs[1]):
                            is_open, tool = self._attrs
                            out.append(Clause(self._in_tag, text, is_open, tool))
                        self._reset_tag()
                    break
                self._body.append(self._buf[:idx])
                self._buf = self._buf[idx + len(close_token) :]
                text = "".join(self._body).strip()
                if text or (self._in_tag == "volition" and self._attrs[1]):
                    is_open, tool = self._attrs
                    out.append(Clause(self._in_tag, text, is_open, tool))
                self._reset_tag()
                continue

            m = _TAG_OPEN_RE.search(self._buf)
            if m is None:
                # Hold back possible partial tag prefix unless flushing.
                lt = self._buf.rfind("<")
                if not flush and lt != -1:
                    plain = self._buf[:lt]
                    self._buf = self._buf[lt:]
                    out.extend(self._extract_plain(plain, flush=False))
                    break
                plain = self._buf
                if flush:
                    self._buf = ""
                    out.extend(self._extract_plain(plain, flush=True))
                else:
                    consumed = 0
                    for sm in _SENTENCE_END_RE.finditer(plain):
                        seg = sm.group(0).strip()
                        if seg:
                            out.append(Clause("thought", seg))
                        consumed = sm.end()
                    self._buf = plain[consumed:]
                break

            before = self._buf[: m.start()]
            if before:
                out.extend(self._extract_plain(before, flush=True))
            raw_attrs = m.group(2).rstrip()
            self_closing = raw_attrs.endswith("/")
            attr_text = raw_attrs[:-1] if self_closing else raw_attrs
            attrs = _parse_attrs(attr_text)
            tag = m.group(1).lower()
            self._buf = self._buf[m.end() :]
            if self_closing:
                if tag == "volition" and attrs[1]:
                    out.append(Clause("volition", "", attrs[0], attrs[1]))
                continue
            self._in_tag = tag
            self._attrs = attrs
            self._body = []

        return out

    def _extract_plain(self, text: str, *, flush: bool) -> list[Clause]:
        out: list[Clause] = []
        if not text:
            return out
        if flush:
            s = text.strip()
            if s:
                out.append(Clause("thought", s))
            return out
        for sm in _SENTENCE_END_RE.finditer(text):
            seg = sm.group(0).strip()
            if seg:
                out.append(Clause("thought", seg))
        return out

    def _reset_tag(self) -> None:
        self._in_tag = None
        self._attrs = (False, None)
        self._body = []
