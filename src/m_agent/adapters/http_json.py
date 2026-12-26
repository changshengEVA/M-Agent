"""Minimal stdlib JSON HTTP POST helper (no redirects, bounded reads, safe errors)."""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from m_agent.adapters.config import Endpoint

_ROUTE_RE = re.compile(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*")


class ModelAPIError(RuntimeError):
    """Sanitized error raised on HTTP/transport/JSON failures (never includes provider bodies)."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ModelAPIError("API redirects are disabled")


def _json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _invalid_constant(value: str) -> Any:
    raise ValueError("non-finite JSON number")


def _post_json_sync(
    endpoint: Endpoint,
    route: str,
    payload: dict[str, Any],
    *,
    max_response_bytes: int = 8 * 1024 * 1024,
) -> dict[str, Any]:
    if not isinstance(route, str) or not _ROUTE_RE.fullmatch(route) or len(route) > 128:
        raise ValueError("A bounded relative API route is required")
    try:
        data = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        request = Request(
            endpoint.base_url.rstrip("/") + "/" + route,
            data=data,
            headers={
                "Authorization": "Bearer " + endpoint.api_key,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with build_opener(_NoRedirect()).open(request, timeout=endpoint.timeout) as response:
            body = response.read(max_response_bytes + 1)
        if len(body) > max_response_bytes:
            raise ModelAPIError("API response exceeded byte limit")
        result = json.loads(
            body,
            object_pairs_hook=_json_object,
            parse_constant=_invalid_constant,
        )
        if not isinstance(result, dict):
            raise ModelAPIError("API response must be a JSON object")
        return result
    except HTTPError as exc:
        exc.close()
        raise ModelAPIError(f"API HTTP {exc.code}") from None
    except (URLError, TimeoutError, OSError):
        raise ModelAPIError("API transport failed or timed out") from None
    except (ValueError, UnicodeError, RecursionError):
        raise ModelAPIError("API returned invalid JSON") from None
    except ModelAPIError:
        raise
    except Exception:
        raise ModelAPIError("API request failed") from None


async def post_json(
    endpoint: Endpoint,
    route: str,
    payload: dict[str, Any],
    *,
    max_response_bytes: int = 8 * 1024 * 1024,
) -> dict[str, Any]:
    """Perform a bounded JSON POST inside a worker thread."""
    return await asyncio.to_thread(
        _post_json_sync,
        endpoint,
        route,
        payload,
        max_response_bytes=max_response_bytes,
    )
