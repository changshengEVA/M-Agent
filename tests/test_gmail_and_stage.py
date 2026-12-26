"""Offline tests for Gmail OAuth2 (Loopback + PKCE), REST v1 client, and unquarantined stage perception."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from pathlib import Path
import time
from urllib.parse import parse_qs, urlsplit
from urllib.request import ProxyHandler, build_opener

from m_agent.adapters import (
    GmailClient,
    GmailConfig,
    GmailOAuthManager,
    LabConfig,
    load_gmail_client_json,
)
from m_agent.core import UnconsciousContainer, VirtualClock
from m_agent.subsystems import (
    ActionSubsystem,
    ConsciousnessSubsystem,
    DriveSubsystem,
    InMemoryArchiveStore,
    KeywordMemoryStore,
    MemorySubsystem,
    SensorySubsystem,
)


def _b64url(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).rstrip(b"=").decode("ascii")


def test_load_gmail_client_json_and_lab_config_public(tmp_path: Path, monkeypatch) -> None:
    for k in (
        "M_AGENT_GMAIL_CLIENT_ID",
        "M_AGENT_GMAIL_CLIENT_SECRET",
        "M_AGENT_GMAIL_CREDENTIALS",
        "M_AGENT_GMAIL_PROXY",
        "M_AGENT_GMAIL_TOKEN_PATH",
    ):
        monkeypatch.delenv(k, raising=False)

    creds_path = tmp_path / "client_secret.json"
    creds_path.write_text(
        json.dumps(
            {
                "installed": {
                    "client_id": "demo-client.apps.googleusercontent.com",
                    "client_secret": "GOCSPX-super-secret",
                    "auth_uri": "https://accounts.google.com/o/oauth2/v2/auth",
                    "token_uri": "https://oauth2.googleapis.com/token",
                }
            }
        ),
        encoding="utf-8",
    )
    cid, sec, auth_uri, token_uri = load_gmail_client_json(creds_path)
    assert cid.startswith("demo-client")
    assert sec == "GOCSPX-super-secret"
    assert auth_uri.startswith("https://")
    assert token_uri.startswith("https://")

    env_file = tmp_path / ".env"
    env_file.write_text(f"M_AGENT_GMAIL_CREDENTIALS={creds_path}\n", encoding="utf-8")
    cfg = LabConfig.load(env_file)
    assert cfg.gmail is not None
    pub = json.dumps(cfg.public())
    assert "super-secret" not in pub
    assert "demo-client" not in pub
    assert cfg.public()["gmail"] == {"configured": True}


def test_gmail_oauth_loopback_pkce_favicon_and_refresh(tmp_path: Path) -> None:
    token_path = tmp_path / "gmail" / "token.json"
    cfg = GmailConfig(
        client_id="cid-123",
        client_secret="sec-456",
        auth_timeout=10.0,
    )
    post_calls: list[dict[str, str]] = []
    seen_auth_urls: list[str] = []
    favicon_status: list[int] = []
    callback_status: list[int] = []

    def _fake_post(_url: str, fields: dict[str, str]) -> dict:
        post_calls.append(dict(fields))
        if fields.get("grant_type") == "authorization_code":
            return {
                "access_token": "tok-initial",
                "refresh_token": "ref-keep-me",
                "expires_in": 3600,
                "scope": "https://www.googleapis.com/auth/gmail.readonly",
            }
        if fields.get("grant_type") == "refresh_token":
            assert fields["refresh_token"] == "ref-keep-me"
            # Omit refresh_token on refresh to verify existing one is preserved.
            return {
                "access_token": "tok-refreshed",
                "expires_in": 3600,
            }
        raise AssertionError(f"Unexpected grant_type: {fields}")

    def _fake_open_browser(auth_url: str) -> bool:
        seen_auth_urls.append(auth_url)
        qs = parse_qs(urlsplit(auth_url).query)
        redirect_uri = qs["redirect_uri"][0]
        state = qs["state"][0]
        base = redirect_uri.rsplit("/callback", 1)[0]
        opener = build_opener(ProxyHandler({}))

        # First probe /favicon.ico — server must return 204 and keep waiting.
        with opener.open(f"{base}/favicon.ico", timeout=5.0) as r_fav:
            favicon_status.append(r_fav.status)
        # Then deliver valid callback.
        with opener.open(f"{redirect_uri}?code=auth-code-xyz&state={state}", timeout=5.0) as r_cb:
            callback_status.append(r_cb.status)
        return True

    async def _run() -> None:
        oauth = GmailOAuthManager(
            cfg,
            token_path,
            http_post_form=_fake_post,
            open_browser=_fake_open_browser,
        )
        t1 = await oauth.get_access_token()
        assert t1 == "tok-initial"
        assert favicon_status == [204]
        assert callback_status == [200]
        assert len(post_calls) == 1

        # Verify PKCE S256 challenge matches exchanged code_verifier.
        qs = parse_qs(urlsplit(seen_auth_urls[0]).query)
        assert qs["code_challenge_method"] == ["S256"]
        verifier = post_calls[0]["code_verifier"]
        expected_challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode("ascii")).digest()
        ).rstrip(b"=").decode("ascii")
        assert qs["code_challenge"] == [expected_challenge]

        # Cached token reuse -> zero extra HTTP calls.
        t2 = await oauth.get_access_token()
        assert t2 == "tok-initial"
        assert len(post_calls) == 1

        # Expire token -> silent refresh without reopening browser, preserving refresh_token.
        stored = json.loads(token_path.read_text(encoding="utf-8"))
        stored["expires_at"] = time.time() - 10.0
        token_path.write_text(json.dumps(stored), encoding="utf-8")
        oauth2 = GmailOAuthManager(
            cfg,
            token_path,
            http_post_form=_fake_post,
            open_browser=lambda _u: (_ for _ in ()).throw(AssertionError("should not reopen browser")),
        )
        t3 = await oauth2.get_access_token()
        assert t3 == "tok-refreshed"
        assert len(post_calls) == 2
        saved_after = json.loads(token_path.read_text(encoding="utf-8"))
        assert saved_after["refresh_token"] == "ref-keep-me"

    asyncio.run(_run())


def test_gmail_client_recent_search_read_and_thread(tmp_path: Path) -> None:
    seen_urls: list[str] = []

    sample_msgs = {
        "18f0000000000001": {
            "id": "18f0000000000001",
            "threadId": "thr0000000000001",
            "labelIds": ["INBOX", "UNREAD"],
            "snippet": "请于下周二前完成入职体检 &amp; 空腹",
            "payload": {
                "mimeType": "multipart/mixed",
                "headers": [
                    {"name": "From", "value": "HR <hr@example.com>"},
                    {"name": "To", "value": "me@example.com"},
                    {"name": "Subject", "value": "入职体检通知"},
                    {"name": "Date", "value": "Fri, 26 Dec 2026 08:30:00 +0800"},
                ],
                "parts": [
                    {
                        "mimeType": "text/html",
                        "body": {
                            "data": _b64url(
                                "<html><head><style>body{color:red}</style></head>"
                                "<body><script>alert(1)</script>"
                                "<p>你好，请于<b>下周二</b>空腹前往体检中心。</p>"
                                "<p>地址：软件园 A 座 &amp; 二楼</p></body></html>"
                            )
                        },
                    },
                    {
                        "filename": "体检指南.pdf",
                        "mimeType": "application/pdf",
                        "body": {"attachmentId": "att1", "size": 20480},
                    },
                ],
            },
        },
        "18f0000000000002": {
            "id": "18f0000000000002",
            "threadId": "thr0000000000001",
            "labelIds": ["INBOX"],
            "snippet": "好的，已收到体检通知。",
            "payload": {
                "mimeType": "text/plain",
                "headers": [
                    {"name": "From", "value": "me@example.com"},
                    {"name": "To", "value": "HR <hr@example.com>"},
                    {"name": "Subject", "value": "Re: 入职体检通知"},
                    {"name": "Date", "value": "Fri, 26 Dec 2026 09:00:00 +0800"},
                ],
                "body": {"data": _b64url("收到，我下周二准时过去。")},
            },
        },
    }

    def _fake_get(url: str, token: str) -> dict:
        assert token == "fake-tok"
        seen_urls.append(url)
        parsed = urlsplit(url)
        qs = parse_qs(parsed.query)
        if parsed.path.endswith("/messages"):
            return {"messages": [{"id": "18f0000000000001"}, {"id": "18f0000000000002"}]}
        if "/messages/" in parsed.path:
            mid = parsed.path.rsplit("/", 1)[-1]
            if mid not in sample_msgs:
                from m_agent.adapters.gmail import GmailError

                raise GmailError("not found", status_code=404)
            return sample_msgs[mid]
        if "/threads/" in parsed.path:
            return {
                "id": "thr0000000000001",
                "messages": [sample_msgs["18f0000000000001"], sample_msgs["18f0000000000002"]],
            }
        raise AssertionError(f"Unhandled URL: {url} ({qs})")

    token_path = tmp_path / "token.json"
    token_path.write_text(
        json.dumps({"access_token": "fake-tok", "expires_at": time.time() + 3600}),
        encoding="utf-8",
    )
    oauth = GmailOAuthManager(GmailConfig("cid", "sec"), token_path)
    client = GmailClient(oauth, http_get_json=_fake_get)

    async def _run() -> None:
        # recent_summaries clamps limit to 20 and includes newer_than:30d
        res_clamped = await client.recent_summaries("50")
        assert "18f0000000000001" in res_clamped
        assert "入职体检通知" in res_clamped
        qs0 = parse_qs(urlsplit(seen_urls[0]).query)
        assert qs0["q"] == ["newer_than:30d"]
        assert qs0["maxResults"] == ["20"]

        # unread flag + smaller count
        await client.recent_summaries("未读 5")
        qs_unread = parse_qs(urlsplit(seen_urls[-3]).query)
        assert qs_unread["q"] == ["newer_than:30d is:unread"]
        assert qs_unread["maxResults"] == ["5"]

        # search caps maxResults at 20
        res_search = await client.search_messages("体检")
        assert "18f0000000000001" in res_search

        # read_message by exact ID cleans HTML & lists attachments
        full = await client.read_message("18f0000000000001")
        assert "color:red" not in full
        assert "alert(1)" not in full
        assert "软件园 A 座 & 二楼" in full
        assert "体检指南.pdf (application/pdf, 20.0 KB)" in full

        # read_message by natural keyword fallback resolves matching email
        full_kw = await client.read_message("HR 体检")
        assert "ID: 18f0000000000001" in full_kw
        assert "空腹前往体检中心" in full_kw

        # read_thread renders chronological conversation
        thr = await client.read_thread("18f0000000000001")
        assert "#1 [id=18f0000000000001]" in thr
        assert "#2 [id=18f0000000000002]" in thr
        assert "下周二准时过去" in thr

    asyncio.run(_run())


def test_tool_perception_unquarantined_sparks_memory_echo() -> None:
    class _Backend:
        def __init__(self) -> None:
            self.n = 0

        async def stream(self, req):
            self.n += 1
            if self.n == 1:
                yield '<volition tool="gmail_recent">5</volition>'
            elif self.n == 2:
                yield "<volition>收件箱里没有顺丰快递的邮件。</volition>"
            elif self.n == 3:
                return
            else:
                yield "<thought>记起来早些时候扫到过林师兄的开题报告邮件。</thought>"

    clock = VirtualClock(0)
    sensory = SensorySubsystem()
    store = KeywordMemoryStore()
    archive = InMemoryArchiveStore()
    memory = MemorySubsystem(store, archive=archive, episode_gap_ms=15_000)
    drive = DriveSubsystem()
    cons = ConsciousnessSubsystem(_Backend())
    action = ActionSubsystem(
        tool_result_sink=lambda tn, rt, m: sensory.ingest(
            f"（工具返回 · {tn}）{rt}",
            channel="tool",
            extra_payload={"reply_to": m.get("focus_id", "")},
        )
    )

    async def _fake_gmail_recent(_arg: str, _meta: dict) -> str:
        await clock.sleep(100)
        return (
            "[id=18f1] 12-26 08:00 | 物业 | 水费账单提醒\n"
            "[id=18f2] 12-26 08:20 | 林师兄 | 周四下午讨论开题报告"
        )

    action.register_tool("gmail_recent", _fake_gmail_recent)
    container = UnconsciousContainer(clock, [sensory, memory, cons, drive, action])

    # Ask about something unrelated to the second email.
    sensory.ingest("有没有顺丰快递邮件？", channel="dialog")
    clock.advance_to(30_000)

    # Background email perception MUST have entered both physiological memory (per-line) and ArchiveStore!
    assert len(archive._entries) == 1
    assert any("林师兄" in row[1] and "开题报告" in row[1] and row[3].get("archive_id") == archive._entries[0][0] for row in store._entries)

    # Later, a quiet-night latent drive naturally wakes up and spontaneously triggers MEMORY_ECHO!
    drive.add("林师兄周四下午讨论开题报告的事", last_fired_offset_ms=2 * 3_600_000)
    clock.run_for(4 * 3_600_000)

    echoes = [
        r
        for r in container.trace.records
        if r.event_type == "IGNITION_BROADCAST" and r.data.get("focus_kind") == "memory_echo"
    ]
    assert len(echoes) >= 1
    assert "林师兄" in echoes[0].data.get("focus_text", "")
