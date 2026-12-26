"""In-process end-to-end smoke test for the M-Agent v1 local lab HTTP + SSE server."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from m_agent.adapters import LabConfig  # noqa: E402
from m_agent.lab import LabServer, LabSession  # noqa: E402


async def _http_get(port: int, path: str) -> tuple[int, bytes]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n".encode("ascii"))
    await writer.drain()
    raw = await reader.read()
    writer.close()
    await writer.wait_closed()
    head, _, body = raw.partition(b"\r\n\r\n")
    status = int(head.split(b" ")[1])
    return status, body


async def _http_post_json(port: int, path: str, payload: dict) -> tuple[int, dict]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    req = (
        f"POST {path} HTTP/1.1\r\n"
        "Host: 127.0.0.1\r\n"
        "Content-Type: application/json\r\n"
        f"Content-Length: {len(data)}\r\n"
        "Connection: close\r\n\r\n"
    ).encode("ascii") + data
    writer.write(req)
    await writer.drain()
    raw = await reader.read()
    writer.close()
    await writer.wait_closed()
    head, _, body = raw.partition(b"\r\n\r\n")
    status = int(head.split(b" ")[1])
    return status, json.loads(body.decode("utf-8"))


async def _http_delete(port: int, path: str) -> tuple[int, dict]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(f"DELETE {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n".encode("ascii"))
    await writer.drain()
    raw = await reader.read()
    writer.close()
    await writer.wait_closed()
    head, _, body = raw.partition(b"\r\n\r\n")
    status = int(head.split(b" ")[1])
    return status, json.loads(body.decode("utf-8"))


async def _main() -> int:
    tmp_data = ROOT / ".tmp" / "smoke_data"
    session = await LabSession.create(LabConfig(), backend="template", memory="keyword", data_dir=tmp_data)
    server = LabServer(session, host="127.0.0.1", port=0)
    await server.start()
    port = server.bound_port

    try:
        # 1. GET / returns HTML
        status, html = await _http_get(port, "/")
        assert status == 200 and b"M-Agent v1" in html, f"unexpected GET / status={status}"

        # 1b. GET /editor and /static/track-model.js
        ed_status, ed_html = await _http_get(port, "/editor")
        assert ed_status == 200 and "轨道编辑器".encode("utf-8") in ed_html, f"unexpected GET /editor status={ed_status}"
        tm_status, tm_js = await _http_get(port, "/static/track-model.js")
        assert tm_status == 200 and b"MAgentTrackModel" in tm_js, f"unexpected GET /static/track-model.js status={tm_status}"

        # 1c. Track library CRUD + load_track with ref/close
        save_status, save_res = await _http_post_json(
            port,
            "/api/tracks",
            {
                "id": "smoke-track",
                "track": {
                    "name": "冒烟测试轨道",
                    "events": [
                        {"at": 0, "type": "intention", "text": "冒烟意图", "ref": "s1"},
                        {"at": 0, "type": "close", "target_ref": "s1"},
                    ],
                },
            },
        )
        assert save_status == 200 and save_res.get("ok") is True and save_res.get("id") == "smoke-track"

        list_status, list_body = await _http_get(port, "/api/tracks")
        assert list_status == 200
        list_data = json.loads(list_body.decode("utf-8"))
        assert any(t["id"] == "smoke-track" for t in list_data.get("user", []))

        get_status, get_body = await _http_get(port, "/api/tracks/user/smoke-track")
        assert get_status == 200
        get_data = json.loads(get_body.decode("utf-8"))
        assert get_data["name"] == "冒烟测试轨道"

        load_status, load_res = await _http_post_json(port, "/api/command", {"cmd": "load_track", "track": get_data})
        assert load_status == 200 and load_res.get("ok") is True and "loaded_at_ms" in load_res

        del_status, del_res = await _http_delete(port, "/api/tracks/user/smoke-track")
        assert del_status == 200 and del_res.get("ok") is True

        list_status2, list_body2 = await _http_get(port, "/api/tracks")
        assert list_status2 == 200
        list_data2 = json.loads(list_body2.decode("utf-8"))
        assert not any(t["id"] == "smoke-track" for t in list_data2.get("user", []))

        # Reset session so the previous track's thought doesn't inflate Theta for the dialog check.
        reset_status, reset_res = await _http_post_json(port, "/api/command", {"cmd": "reset"})
        assert reset_status == 200 and reset_res.get("ok") is True, f"reset failed: {reset_status} {reset_res}"

        # 2. Open SSE stream and wait for hello
        sse_reader, sse_writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            sse_writer.write(b"GET /api/events HTTP/1.1\r\nHost: 127.0.0.1\r\nAccept: text/event-stream\r\n\r\n")
            await sse_writer.drain()
            # Skip HTTP headers
            while True:
                line = await asyncio.wait_for(sse_reader.readline(), timeout=3.0)
                if line in (b"\r\n", b"\n", b""):
                    break

            # 3. POST dialog command
            p_status, p_res = await _http_post_json(port, "/api/command", {"cmd": "dialog", "text": "你好，请问三苏祠怎么走？"})
            assert p_status == 200 and p_res.get("ok") is True, f"POST failed: {p_status} {p_res}"

            seen_events: set[str] = set()
            deadline = asyncio.get_running_loop().time() + 5.0
            required = {"SIGNAL_EMITTED", "IGNITION_BROADCAST", "ACTION_OUTPUT"}

            while not required.issubset(seen_events):
                rem = deadline - asyncio.get_running_loop().time()
                if rem <= 0:
                    break
                line = await asyncio.wait_for(sse_reader.readline(), timeout=rem)
                if not line.startswith(b"data:"):
                    continue
                msg = json.loads(line[5:].decode("utf-8").strip())
                if msg.get("type") == "trace":
                    seen_events.add(msg["record"]["event_type"])

            missing = required - seen_events
            assert not missing, f"Missing expected SSE events: {missing}; got {seen_events}"
            print(f"LAB SMOKE PASS: port={port}, events={sorted(seen_events)}")
            return 0
        finally:
            sse_writer.close()
            try:
                await sse_writer.wait_closed()
            except Exception:
                pass
    finally:
        await server.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
