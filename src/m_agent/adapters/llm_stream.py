"""OpenAI-compatible SSE streaming backend implementing ConsciousnessBackend."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterable
import json
import threading
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener

from m_agent.adapters.config import Endpoint
from m_agent.adapters.http_json import ModelAPIError, _NoRedirect
from m_agent.subsystems.consciousness.context_pruner import GenerationRequest


def parse_sse_line(raw_line: str) -> tuple[str | None, bool]:
    """Parse a single SSE line into ``(delta_text, is_done)``."""
    line = raw_line.strip()
    if not line or line.startswith(":") or not line.startswith("data:"):
        return None, False
    payload = line[5:].strip()
    if not payload:
        return None, False
    if payload == "[DONE]":
        return None, True
    try:
        obj = json.loads(payload)
    except ValueError:
        return None, False
    if not isinstance(obj, dict):
        return None, False
    choices = obj.get("choices")
    if not isinstance(choices, list) or not choices:
        return None, False
    delta = choices[0].get("delta") if isinstance(choices[0], dict) else None
    if not isinstance(delta, dict):
        return None, False
    content = delta.get("content")
    if isinstance(content, str) and content:
        return content, False
    return None, False


def parse_sse_lines(lines: Iterable[str]) -> list[str]:
    """Pure helper parsing an iterable of SSE lines until ``[DONE]``."""
    chunks: list[str] = []
    for raw in lines:
        text, done = parse_sse_line(raw)
        if text is not None:
            chunks.append(text)
        if done:
            break
    return chunks


class OpenAIStreamBackend:
    """Streaming chat/completions adapter driven on a background reader thread."""

    def __init__(
        self,
        endpoint: Endpoint,
        *,
        temperature: float = 0.7,
        max_tokens: int = 400,
    ) -> None:
        self.endpoint = endpoint
        self.temperature = float(temperature)
        self.max_tokens = int(max_tokens)

    def _build_body(self, request: GenerationRequest) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.endpoint.model,
            "messages": request.messages,
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            "stream": True,
        }
        if (urlsplit(self.endpoint.base_url).hostname or "").lower() == "api.deepseek.com":
            body["thinking"] = {"type": "disabled"}
        return body

    async def stream(self, request: GenerationRequest) -> AsyncIterator[str]:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[object] = asyncio.Queue()
        stop_flag = threading.Event()
        resp_holder: list[Any] = []
        sentinel = object()
        body_bytes = json.dumps(
            self._build_body(request),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")

        def _put(item: object) -> None:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, item)
            except RuntimeError:
                pass

        def _reader() -> None:
            resp = None
            try:
                req = Request(
                    self.endpoint.base_url.rstrip("/") + "/chat/completions",
                    data=body_bytes,
                    headers={
                        "Authorization": "Bearer " + self.endpoint.api_key,
                        "Content-Type": "application/json",
                        "Accept": "text/event-stream",
                    },
                    method="POST",
                )
                resp = build_opener(_NoRedirect()).open(req, timeout=self.endpoint.timeout)
                resp_holder.append(resp)
                while not stop_flag.is_set():
                    raw = resp.readline()
                    if not raw:
                        break
                    line = raw.decode("utf-8", errors="replace")
                    delta, done = parse_sse_line(line)
                    if delta is not None:
                        _put(delta)
                    if done:
                        break
            except HTTPError as exc:
                exc.close()
                if not stop_flag.is_set():
                    _put(ModelAPIError(f"API HTTP {exc.code}"))
            except (URLError, TimeoutError, OSError):
                if not stop_flag.is_set():
                    _put(ModelAPIError("API streaming transport failed or timed out"))
            except Exception:
                if not stop_flag.is_set():
                    _put(ModelAPIError("API streaming request failed"))
            finally:
                if resp is not None:
                    try:
                        resp.close()
                    except Exception:
                        pass
                _put(sentinel)

        worker = threading.Thread(target=_reader, name="m-agent-llm-sse", daemon=True)
        worker.start()

        try:
            while True:
                item = await queue.get()
                if item is sentinel:
                    break
                if isinstance(item, BaseException):
                    raise item
                yield str(item)
        finally:
            stop_flag.set()
            if resp_holder:
                try:
                    resp_holder[0].close()
                except Exception:
                    pass
