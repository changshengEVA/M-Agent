"""Read-only monitor preview using an explicitly labeled, saved runtime snapshot."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import argparse
import json

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src/m_agent/web/static"
ASSETS = {"/monitor": ("monitor.html", "text/html; charset=utf-8"),
          "/static/monitor.css": ("monitor.css", "text/css; charset=utf-8"),
          "/static/monitor-model.js": ("monitor-model.js", "text/javascript; charset=utf-8"),
          "/static/monitor.js": ("monitor.js", "text/javascript; charset=utf-8")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8876)
    parser.add_argument("--snapshot", default="artifacts/monitor-events/demo-state.json")
    parser.add_argument("--qa", help="Optional local browser test script; not loaded by normal preview")
    parser.add_argument("--live-url", help="Conversation URL to link from this saved preview")
    args = parser.parse_args()
    source = (ROOT / args.snapshot).resolve()
    source.relative_to(ROOT)
    state = json.loads(source.read_text(encoding="utf-8"))
    if state.get("mode") not in ("real", "demo"):
        raise ValueError("Preview requires an explicitly identified runtime or demo snapshot")
    metadata = state.get("monitor_snapshot", {})
    state["monitor_snapshot"] = {
        "label": metadata.get("label") or ("本地演示记录" if state["mode"] == "demo" else "运行历史快照"),
        "source": source.relative_to(ROOT).as_posix(),
        "live_url": args.live_url or metadata.get("live_url", "http://127.0.0.1:8765/")}
    body = json.dumps(state, ensure_ascii=False).encode("utf-8")
    qa = (ROOT / args.qa).resolve() if args.qa else None
    if qa:
        qa.relative_to(ROOT)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, code, value, content_type="application/json; charset=utf-8"):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(value)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(value)

        def do_GET(self):
            if self.headers.get("Host") not in (f"127.0.0.1:{args.port}", f"localhost:{args.port}"):
                return self.reply(403, b'{"error":"host_rejected"}')
            path = self.path.split("?", 1)[0]
            if path == "/api/state":
                return self.reply(200, body)
            if path == "/qa.js" and qa:
                return self.reply(200, qa.read_bytes(), "text/javascript; charset=utf-8")
            if path == "/qa" and qa:
                html = (STATIC / "monitor.html").read_text(encoding="utf-8")
                html = html.replace("</head>", '<script src="/qa.js" defer></script></head>')
                return self.reply(200, html.encode("utf-8"), "text/html; charset=utf-8")
            asset = ASSETS.get("/monitor" if path == "/" else path)
            if asset:
                name, mime = asset
                return self.reply(200, (STATIC / name).read_bytes(), mime)
            self.reply(404, b'{"error":"not_found"}')

        def do_POST(self):
            if self.path == "/qa/result" and qa:
                if self.headers.get("Origin") != f"http://127.0.0.1:{args.port}":
                    return self.reply(403, b'{"error":"origin_rejected"}')
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 65536:
                    return self.reply(413, b'{"error":"size_rejected"}')
                report = json.loads(self.rfile.read(size))
                result_path = ROOT / "artifacts/monitor-events" / f"browser-{args.port}.json"
                result_path.parent.mkdir(parents=True, exist_ok=True)
                result_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
                return self.reply(200, b'{"saved":true}')
            self.reply(405, b'{"error":"read_only_snapshot"}')

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"Read-only monitor snapshot: http://127.0.0.1:{args.port}/monitor", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
