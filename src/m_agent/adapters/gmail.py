"""Zero-dependency Gmail readonly OAuth 2.0 (Loopback + PKCE) and REST v1 adapter."""
from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
from email.utils import parsedate_to_datetime
import hashlib
import html
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import secrets
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener
import webbrowser

from m_agent.adapters.config import GmailConfig, LabConfig, load_gmail_client_json

GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
GMAIL_API_BASE = "https://gmail.googleapis.com/gmail/v1/users/me"
_MAX_RESPONSE_BYTES = 8 * 1024 * 1024
_MAX_SUMMARY_LIMIT = 20
_MAX_THREAD_MESSAGES = 10
_GMAIL_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_INT_RE = re.compile(r"\b(\d{1,3})\b")
_BLOCK_TAGS = frozenset({"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre"})
_SKIP_TAGS = frozenset({"script", "style", "head", "noscript", "svg"})
_MULTI_NL_RE = re.compile(r"\n{3,}")
_MULTI_SP_RE = re.compile(r"[ \t\f\v]+")


class GmailError(RuntimeError):
    """Sanitized Gmail OAuth/API error (never embeds tokens or client secrets)."""

    def __init__(self, message: str, *, status_code: int | None = None, oauth_error: str | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.oauth_error = oauth_error


def _build_opener(proxy_url: str | None):
    if proxy_url:
        return build_opener(ProxyHandler({"http": proxy_url, "https": proxy_url}))
    return build_opener()


def _post_form_sync(
    url: str,
    fields: dict[str, str],
    *,
    proxy_url: str | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    data = urlencode(fields).encode("utf-8")
    req = Request(
        url,
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    opener = _build_opener(proxy_url)
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(_MAX_RESPONSE_BYTES + 1)
        if len(raw) > _MAX_RESPONSE_BYTES:
            raise GmailError("OAuth response exceeded byte limit")
        obj = json.loads(raw.decode("utf-8"))
        if not isinstance(obj, dict):
            raise GmailError("OAuth response must be a JSON object")
        return obj
    except HTTPError as exc:
        oauth_err = None
        try:
            err_body = exc.read(4096)
            parsed = json.loads(err_body.decode("utf-8", errors="replace"))
            if isinstance(parsed, dict) and isinstance(parsed.get("error"), str):
                oauth_err = parsed["error"]
        except Exception:
            pass
        finally:
            exc.close()
        detail = f" ({oauth_err})" if oauth_err else ""
        raise GmailError(f"Gmail OAuth HTTP {exc.code}{detail}", status_code=exc.code, oauth_error=oauth_err) from None
    except (URLError, TimeoutError, OSError):
        raise GmailError("Gmail OAuth network request failed or timed out") from None
    except ValueError:
        raise GmailError("Gmail OAuth returned invalid JSON") from None


def _get_json_sync(
    url: str,
    access_token: str,
    *,
    proxy_url: str | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    parsed_url = urlsplit(url)
    if parsed_url.scheme != "https" or parsed_url.hostname != "gmail.googleapis.com":
        raise ValueError("Gmail API requests must target https://gmail.googleapis.com")
    req = Request(
        url,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
        },
        method="GET",
    )
    opener = _build_opener(proxy_url)
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(_MAX_RESPONSE_BYTES + 1)
        if len(raw) > _MAX_RESPONSE_BYTES:
            raise GmailError("Gmail API response exceeded byte limit")
        obj = json.loads(raw.decode("utf-8"))
        if not isinstance(obj, dict):
            raise GmailError("Gmail API response must be a JSON object")
        return obj
    except HTTPError as exc:
        exc.close()
        raise GmailError(f"Gmail API HTTP {exc.code}", status_code=exc.code) from None
    except (URLError, TimeoutError, OSError):
        raise GmailError("Gmail API network request failed or timed out") from None
    except ValueError:
        raise GmailError("Gmail API returned invalid JSON") from None


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


class GmailOAuthManager:
    """Manages Gmail readonly OAuth2 tokens with automatic browser Loopback + PKCE auth."""

    def __init__(
        self,
        config: GmailConfig,
        token_path: str | Path,
        *,
        http_post_form: Callable[[str, dict[str, str]], dict[str, Any]] | None = None,
        open_browser: Callable[[str], Any] | None = None,
    ) -> None:
        self._config = config
        self._token_path = Path(token_path)
        self._http_post_form = http_post_form
        self._open_browser = open_browser if open_browser is not None else webbrowser.open
        self._lock = asyncio.Lock()
        self._token_data: dict[str, Any] = self._load_token()

    def _load_token(self) -> dict[str, Any]:
        if not self._token_path.is_file():
            return {}
        try:
            data = json.loads(self._token_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_token(self, resp: dict[str, Any], *, keep_refresh: str | None = None) -> str:
        access_token = str(resp.get("access_token") or "").strip()
        if not access_token:
            raise GmailError("OAuth token response missing access_token")
        expires_in = float(resp.get("expires_in", 3600))
        refresh_token = str(resp.get("refresh_token") or keep_refresh or "").strip()
        data: dict[str, Any] = {
            "access_token": access_token,
            "expires_at": time.time() + max(60.0, expires_in),
            "scope": str(resp.get("scope") or GMAIL_READONLY_SCOPE),
            "token_type": str(resp.get("token_type") or "Bearer"),
        }
        if refresh_token:
            data["refresh_token"] = refresh_token
        self._token_data = data
        _write_json_atomic(self._token_path, data)
        return access_token

    async def _post_token(self, fields: dict[str, str]) -> dict[str, Any]:
        if self._http_post_form is not None:
            return await asyncio.to_thread(self._http_post_form, self._config.token_uri, fields)
        return await asyncio.to_thread(
            _post_form_sync,
            self._config.token_uri,
            fields,
            proxy_url=self._config.proxy_url,
            timeout=30.0,
        )

    def invalidate_access_token(self) -> None:
        if self._token_data:
            self._token_data["expires_at"] = 0.0

    async def get_access_token(self) -> str:
        async with self._lock:
            if not self._token_data:
                self._token_data = self._load_token()

            token = str(self._token_data.get("access_token") or "").strip()
            expires_at = float(self._token_data.get("expires_at") or 0.0)
            if token and time.time() < expires_at - 60.0:
                return token

            refresh_token = str(self._token_data.get("refresh_token") or "").strip()
            if refresh_token:
                try:
                    refreshed = await self._post_token(
                        {
                            "client_id": self._config.client_id,
                            "client_secret": self._config.client_secret,
                            "refresh_token": refresh_token,
                            "grant_type": "refresh_token",
                        }
                    )
                    return self._save_token(refreshed, keep_refresh=refresh_token)
                except GmailError as exc:
                    if exc.status_code == 400 and exc.oauth_error == "invalid_grant":
                        self._token_data = {}
                    else:
                        raise

            return await self._interactive_auth()

    async def _interactive_auth(self) -> str:
        loop = asyncio.get_running_loop()
        code_verifier, code_challenge = _pkce_pair()
        expected_state = secrets.token_urlsafe(24)
        code_future: asyncio.Future[str] = loop.create_future()

        async def _send_http(
            writer: asyncio.StreamWriter,
            status: str,
            body_html: str = "",
        ) -> None:
            raw = body_html.encode("utf-8")
            head = (
                f"HTTP/1.1 {status}\r\n"
                "Content-Type: text/html; charset=utf-8\r\n"
                f"Content-Length: {len(raw)}\r\n"
                "Connection: close\r\n"
                "\r\n"
            ).encode("ascii")
            writer.write(head + raw)
            await writer.drain()

        async def _on_conn(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                req_line = await asyncio.wait_for(reader.readline(), timeout=10.0)
                if not req_line:
                    return
                parts = req_line.decode("latin-1").strip().split(" ")
                if len(parts) < 2:
                    await _send_http(writer, "400 Bad Request")
                    return
                # Drain remaining headers.
                while True:
                    line = await asyncio.wait_for(reader.readline(), timeout=5.0)
                    if not line or line in (b"\r\n", b"\n"):
                        break

                parsed = urlsplit(parts[1])
                if parsed.path != "/callback":
                    # Ignore browser probes such as /favicon.ico without resolving code_future.
                    await _send_http(writer, "204 No Content")
                    return

                qs = parse_qs(parsed.query)
                recv_state = (qs.get("state") or [""])[0]
                if not secrets.compare_digest(recv_state, expected_state):
                    await _send_http(writer, "400 Bad Request", "<html><body>授权校验失败（state 不匹配）。</body></html>")
                    if not code_future.done():
                        code_future.set_exception(GmailError("OAuth state mismatch"))
                    return

                err = (qs.get("error") or [""])[0]
                if err:
                    await _send_http(writer, "400 Bad Request", f"<html><body>授权未完成：{html.escape(err)}</body></html>")
                    if not code_future.done():
                        code_future.set_exception(GmailError(f"OAuth authorization denied ({err})", oauth_error=err))
                    return

                code = (qs.get("code") or [""])[0].strip()
                if not code:
                    await _send_http(writer, "400 Bad Request", "<html><body>缺少授权码。</body></html>")
                    if not code_future.done():
                        code_future.set_exception(GmailError("OAuth callback missing authorization code"))
                    return

                await _send_http(
                    writer,
                    "200 OK",
                    '<!DOCTYPE html><html lang="zh-CN"><meta charset="utf-8">'
                    "<body style=\"font-family:sans-serif;padding:24px\">"
                    "Gmail 授权已完成，可关闭此页面。</body></html>",
                )
                if not code_future.done():
                    code_future.set_result(code)
            except Exception:
                pass
            finally:
                try:
                    writer.close()
                    await writer.wait_closed()
                except Exception:
                    pass

        server = await asyncio.start_server(_on_conn, "127.0.0.1", 0)
        try:
            port = int(server.sockets[0].getsockname()[1])
            redirect_uri = f"http://127.0.0.1:{port}/callback"
            params = {
                "client_id": self._config.client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": GMAIL_READONLY_SCOPE,
                "access_type": "offline",
                "prompt": "consent",
                "state": expected_state,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
            }
            auth_url = f"{self._config.auth_uri}?{urlencode(params)}"
            await asyncio.to_thread(self._open_browser, auth_url)
            try:
                auth_code = await asyncio.wait_for(code_future, timeout=self._config.auth_timeout)
            except TimeoutError:
                raise GmailError("Gmail OAuth browser authorization timed out") from None
        finally:
            server.close()
            try:
                await asyncio.wait_for(server.wait_closed(), timeout=2.0)
            except Exception:
                pass

        exchanged = await self._post_token(
            {
                "client_id": self._config.client_id,
                "client_secret": self._config.client_secret,
                "code": auth_code,
                "code_verifier": code_verifier,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            }
        )
        return self._save_token(exchanged)


class _HTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in _SKIP_TAGS:
            self._skip_depth += 1
        elif self._skip_depth == 0 and t in _BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif self._skip_depth == 0 and t in _BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and data:
            self._parts.append(data)

    def get_text(self) -> str:
        raw = "".join(self._parts).replace("\r\n", "\n").replace("\r", "\n")
        lines = [_MULTI_SP_RE.sub(" ", ln).strip() for ln in raw.split("\n")]
        cleaned = "\n".join(lines)
        return _MULTI_NL_RE.sub("\n\n", cleaned).strip()


def _html_to_text(raw_html: str) -> str:
    parser = _HTMLTextExtractor()
    parser.feed(raw_html)
    parser.close()
    return parser.get_text()


def _decode_b64url(data: str, charset: str = "utf-8") -> str:
    padded = data + "=" * ((-len(data)) % 4)
    raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    try:
        return raw.decode(charset, errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


def _header_map(payload: dict[str, Any] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    if not isinstance(payload, dict):
        return out
    for h in payload.get("headers") or []:
        if isinstance(h, dict) and h.get("name"):
            out[str(h["name"]).lower()] = str(h.get("value") or "").strip()
    return out


def _part_charset(part: dict[str, Any]) -> str:
    headers = _header_map(part)
    ct = headers.get("content-type", "")
    m = re.search(r'charset="?([^";\s]+)"?', ct, re.IGNORECASE)
    return m.group(1) if m else "utf-8"


def _extract_body_and_attachments(
    payload: dict[str, Any] | None,
    *,
    max_chars: int = 3000,
) -> tuple[str, list[dict[str, Any]]]:
    plain_parts: list[str] = []
    html_parts: list[str] = []
    attachments: list[dict[str, Any]] = []

    def _walk(node: dict[str, Any]) -> None:
        filename = str(node.get("filename") or "").strip()
        mime_type = str(node.get("mimeType") or "").lower()
        body = node.get("body") if isinstance(node.get("body"), dict) else {}
        data = str(body.get("data") or "")
        size = int(body.get("size") or 0)

        if filename:
            attachments.append({"filename": filename, "mimeType": mime_type or "application/octet-stream", "size": size})
        elif data:
            if mime_type == "text/plain":
                plain_parts.append(_decode_b64url(data, _part_charset(node)))
            elif mime_type == "text/html":
                html_parts.append(_decode_b64url(data, _part_charset(node)))

        for child in node.get("parts") or []:
            if isinstance(child, dict):
                _walk(child)

    if isinstance(payload, dict):
        _walk(payload)

    if plain_parts:
        text = "\n\n".join(p.strip() for p in plain_parts if p.strip()).strip()
    elif html_parts:
        text = "\n\n".join(_html_to_text(p) for p in html_parts if p.strip()).strip()
    else:
        text = ""

    if max_chars > 0 and len(text) > max_chars:
        text = f"{text[:max_chars]}…（正文共 {len(text)} 字，已截断至前 {max_chars} 字）"
    return text, attachments


def _format_date(raw_date: str) -> str:
    if not raw_date:
        return "未知时间"
    try:
        dt = parsedate_to_datetime(raw_date)
        return dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return raw_date[:24]


def _format_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.1f} MB"


class GmailClient:
    """Stateless async Gmail REST v1 readonly client."""

    def __init__(
        self,
        oauth: GmailOAuthManager,
        *,
        proxy_url: str | None = None,
        http_get_json: Callable[[str, str], dict[str, Any]] | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._oauth = oauth
        self._proxy_url = proxy_url
        self._http_get_json = http_get_json
        self._timeout = float(timeout)

    async def _get(self, path: str, params: list[tuple[str, str]] | None = None) -> dict[str, Any]:
        url = f"{GMAIL_API_BASE}/{path.lstrip('/')}"
        if params:
            url += "?" + urlencode(params)

        for attempt in range(2):
            token = await self._oauth.get_access_token()
            try:
                if self._http_get_json is not None:
                    return await asyncio.to_thread(self._http_get_json, url, token)
                return await asyncio.to_thread(
                    _get_json_sync,
                    url,
                    token,
                    proxy_url=self._proxy_url,
                    timeout=self._timeout,
                )
            except GmailError as exc:
                if exc.status_code == 401 and attempt == 0:
                    self._oauth.invalidate_access_token()
                    continue
                raise
        raise GmailError("Gmail API request failed after retry")

    async def _fetch_summaries(self, msg_ids: list[str]) -> str:
        sem = asyncio.Semaphore(6)

        async def _one(mid: str) -> dict[str, Any] | None:
            async with sem:
                try:
                    return await self._get(
                        f"messages/{quote(mid, safe='')}",
                        [
                            ("format", "metadata"),
                            ("metadataHeaders", "Subject"),
                            ("metadataHeaders", "From"),
                            ("metadataHeaders", "Date"),
                        ],
                    )
                except GmailError:
                    return None

        results = await asyncio.gather(*[_one(mid) for mid in msg_ids])
        lines: list[str] = []
        for mid, msg in zip(msg_ids, results):
            if not isinstance(msg, dict):
                continue
            headers = _header_map(msg.get("payload"))
            labels = set(msg.get("labelIds") or [])
            unread = " (未读)" if "UNREAD" in labels else ""
            date_s = _format_date(headers.get("date", ""))
            sender = headers.get("from", "未知发件人")
            subject = headers.get("subject", "(无主题)")
            snippet = html.unescape(str(msg.get("snippet") or "")).strip()
            line = f"[id={mid}]{unread} {date_s} | {sender} | {subject}"
            if snippet:
                line += f" — {snippet[:140]}"
            lines.append(line)
        if not lines:
            return "未获取到邮件摘要。"
        return "\n".join(lines)

    async def recent_summaries(self, arg: str = "") -> str:
        raw = str(arg or "").strip()
        low = raw.lower()
        unread_only = ("unread" in low) or ("未读" in raw)
        m_num = _INT_RE.search(raw)
        limit = int(m_num.group(1)) if m_num else _MAX_SUMMARY_LIMIT
        limit = max(1, min(_MAX_SUMMARY_LIMIT, limit))

        query = "newer_than:30d is:unread" if unread_only else "newer_than:30d"
        data = await self._get("messages", [("q", query), ("maxResults", str(limit))])
        msg_ids = [str(item["id"]) for item in (data.get("messages") or []) if isinstance(item, dict) and item.get("id")]
        if not msg_ids:
            return "近 30 天内没有符合条件的邮件。"
        body = await self._fetch_summaries(msg_ids[:limit])
        scope_label = "未读邮件" if unread_only else "邮件"
        return f"近 30 天最新{scope_label}（{len(msg_ids[:limit])} 封，上限 20）：\n{body}"

    async def search_messages(self, query: str) -> str:
        clean_q = str(query or "").strip()
        if not clean_q:
            return "搜索关键词为空。"
        data = await self._get("messages", [("q", clean_q), ("maxResults", str(_MAX_SUMMARY_LIMIT))])
        msg_ids = [str(item["id"]) for item in (data.get("messages") or []) if isinstance(item, dict) and item.get("id")]
        if not msg_ids:
            return f"未找到与『{clean_q}』匹配的邮件。"
        body = await self._fetch_summaries(msg_ids[:_MAX_SUMMARY_LIMIT])
        return f"搜索『{clean_q}』命中（{len(msg_ids[:_MAX_SUMMARY_LIMIT])} 封，上限 20）：\n{body}"

    async def _resolve_message_id(self, target: str) -> tuple[str | None, dict[str, Any] | None]:
        clean = str(target or "").strip()
        if clean.lower().startswith("id="):
            clean = clean[3:].strip()
        if not clean:
            return None, None

        if _GMAIL_ID_RE.fullmatch(clean):
            try:
                msg = await self._get(f"messages/{quote(clean, safe='')}", [("format", "full")])
                return str(msg.get("id") or clean), msg
            except GmailError as exc:
                if exc.status_code not in (400, 404):
                    raise

        listed = await self._get("messages", [("q", clean), ("maxResults", "1")])
        items = listed.get("messages") or []
        if not items or not isinstance(items[0], dict) or not items[0].get("id"):
            return None, None
        mid = str(items[0]["id"])
        msg = await self._get(f"messages/{quote(mid, safe='')}", [("format", "full")])
        return mid, msg

    async def read_message(self, target: str) -> str:
        clean = str(target or "").strip()
        if not clean:
            return "请提供邮件 id 或搜索关键词。"
        mid, msg = await self._resolve_message_id(clean)
        if not msg or not mid:
            return f"未找到与『{clean}』匹配的邮件。"

        headers = _header_map(msg.get("payload"))
        labels = ", ".join(str(x) for x in (msg.get("labelIds") or [])) or "无"
        body_text, attachments = _extract_body_and_attachments(msg.get("payload"), max_chars=3000)

        out = [
            f"ID: {mid}",
            f"Thread-ID: {msg.get('threadId', '')}",
            f"标签: {labels}",
            f"时间: {_format_date(headers.get('date', ''))}",
            f"发件人: {headers.get('from', '未知')}",
            f"收件人: {headers.get('to', '未知')}",
        ]
        if headers.get("cc"):
            out.append(f"抄送: {headers['cc']}")
        out.append(f"主题: {headers.get('subject', '(无主题)')}")
        if attachments:
            att_lines = [
                f"{a['filename']} ({a['mimeType']}, {_format_size(a['size'])})"
                for a in attachments
            ]
            out.append("附件: " + "; ".join(att_lines))
        out.append("")
        out.append(body_text or "(无可读正文)")
        return "\n".join(out)

    async def read_thread(self, target: str) -> str:
        clean = str(target or "").strip()
        for prefix in ("thread=", "thread_id=", "id="):
            if clean.lower().startswith(prefix):
                clean = clean[len(prefix) :].strip()
                break
        if not clean:
            return "请提供邮件串 id 或搜索关键词。"

        thread: dict[str, Any] | None = None
        if _GMAIL_ID_RE.fullmatch(clean):
            try:
                thread = await self._get(f"threads/{quote(clean, safe='')}", [("format", "full")])
            except GmailError as exc:
                if exc.status_code not in (400, 404):
                    raise
                try:
                    msg = await self._get(f"messages/{quote(clean, safe='')}", [("format", "minimal")])
                    tid = str(msg.get("threadId") or "").strip()
                    if tid:
                        thread = await self._get(f"threads/{quote(tid, safe='')}", [("format", "full")])
                except GmailError as exc2:
                    if exc2.status_code not in (400, 404):
                        raise

        if thread is None:
            _mid, msg = await self._resolve_message_id(clean)
            if not msg:
                return f"未找到与『{clean}』匹配的邮件串。"
            tid = str(msg.get("threadId") or "").strip()
            if not tid:
                return f"未找到与『{clean}』对应的 threadId。"
            thread = await self._get(f"threads/{quote(tid, safe='')}", [("format", "full")])

        messages = [m for m in (thread.get("messages") or []) if isinstance(m, dict)]
        if not messages:
            return "该邮件串为空。"

        shown = messages[-_MAX_THREAD_MESSAGES:]
        header_line = f"邮件串 [thread={thread.get('id', clean)}]（共 {len(messages)} 封，展示最新 {len(shown)} 封）："
        blocks = [header_line]
        for idx, msg in enumerate(shown, start=1):
            headers = _header_map(msg.get("payload"))
            body_text, attachments = _extract_body_and_attachments(msg.get("payload"), max_chars=1200)
            att_info = (
                f"\n附件: {', '.join(a['filename'] for a in attachments)}"
                if attachments
                else ""
            )
            blocks.append(
                f"--- #{idx} [id={msg.get('id', '')}] {_format_date(headers.get('date', ''))} "
                f"| {headers.get('from', '未知')} | {headers.get('subject', '(无主题)')}{att_info}\n"
                f"{body_text or '(无可读正文)'}"
            )
        return "\n\n".join(blocks)


class GmailToolSuite:
    """Lazy runtime wrapper resolving Gmail credentials on first tool call."""

    def __init__(
        self,
        config: LabConfig,
        data_dir: str | Path = "data",
        *,
        shared_gmail_dir: str | Path | None = None,
    ) -> None:
        self._config = config
        self._data_dir = Path(data_dir)
        self._shared_gmail_dir = Path(shared_gmail_dir) if shared_gmail_dir is not None else None
        self._client: GmailClient | None = None

    def _has_local_gmail(self) -> bool:
        local = self._data_dir / "gmail"
        return (local / "client_secret.json").is_file() or (local / "token.json").is_file()

    def _resolve_token_path(self) -> Path:
        if self._config.gmail and self._config.gmail.token_path is not None:
            return self._config.gmail.token_path
        if self._config.gmail_token_path:
            return Path(self._config.gmail_token_path)
        if self._has_local_gmail() or self._shared_gmail_dir is None:
            return self._data_dir / "gmail" / "token.json"
        return self._shared_gmail_dir / "token.json"

    def _get_client(self) -> GmailClient:
        if self._client is not None:
            return self._client

        gmail_cfg = self._config.gmail
        if gmail_cfg is None:
            candidates: list[Path] = []
            if self._config.gmail_credentials_path:
                candidates.append(Path(self._config.gmail_credentials_path))
            candidates.append(self._data_dir / "gmail" / "client_secret.json")
            if self._shared_gmail_dir is not None:
                candidates.append(self._shared_gmail_dir / "client_secret.json")
            candidates.append(Path(".secrets") / "gmail_client_secret.json")
            for cand in candidates:
                if cand.is_file():
                    cid, sec, auth_uri, token_uri = load_gmail_client_json(cand)
                    gmail_cfg = GmailConfig(
                        client_id=cid,
                        client_secret=sec,
                        auth_uri=auth_uri,
                        token_uri=token_uri,
                        proxy_url=self._config.gmail_proxy,
                        token_path=self._resolve_token_path(),
                    )
                    break

        if gmail_cfg is None:
            raise GmailError(
                "尚未配置 Gmail OAuth 凭证：请将桌面应用 client_secret.json 放入 "
                f"{self._data_dir / 'gmail' / 'client_secret.json'}，"
                "或在 .env 中设置 M_AGENT_GMAIL_CREDENTIALS / M_AGENT_GMAIL_CLIENT_ID + M_AGENT_GMAIL_CLIENT_SECRET。"
            )

        oauth = GmailOAuthManager(gmail_cfg, self._resolve_token_path())
        self._client = GmailClient(oauth, proxy_url=gmail_cfg.proxy_url)
        return self._client

    async def recent(self, arg: str, _meta: dict[str, Any]) -> str:
        return await self._get_client().recent_summaries(arg)

    async def search(self, query: str, _meta: dict[str, Any]) -> str:
        return await self._get_client().search_messages(query)

    async def read(self, target: str, _meta: dict[str, Any]) -> str:
        return await self._get_client().read_message(target)

    async def thread(self, target: str, _meta: dict[str, Any]) -> str:
        return await self._get_client().read_thread(target)
