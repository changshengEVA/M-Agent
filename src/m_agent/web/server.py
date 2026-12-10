"""A bounded localhost HTTP server. Runtime state belongs to one asyncio thread."""
from __future__ import annotations

import argparse
import asyncio
import base64
import binascii
from concurrent.futures import Future, TimeoutError as FutureTimeout
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
import json
from pathlib import Path
import re
import socket
import threading
from urllib.parse import quote, urlsplit

from ..contracts.data import Accepted, Rejected, StopOptions
from ..contracts.validation import to_data


class HTTPProblem(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def require_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", value):
        raise HTTPProblem(400, "invalid_id", "Use a bounded opaque identifier")


def require_id_list(value, maximum):
    if not isinstance(value, list) or len(value) > maximum:
        raise HTTPProblem(400, "invalid_ids", "Too many identifiers or invalid array")
    for item in value:
        require_id(item)
    if len(set(value)) != len(value):
        raise HTTPProblem(400, "invalid_ids", "Identifiers must be distinct")


def decode_blob(value, maximum):
    if not isinstance(value, str) or len(value) > ((maximum + 2) // 3) * 4:
        raise HTTPProblem(413, "file_too_large", "Encoded file exceeds its limit")
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        raise HTTPProblem(400, "invalid_base64", "File body must be valid base64") from None
    if len(raw) > maximum:
        raise HTTPProblem(413, "file_too_large", "File exceeds its limit")
    return raw


def public_data(value):
    """Defense in depth; transport never includes leases or provider responses."""
    value = to_data(value)
    if isinstance(value, dict):
        return {key: public_data(item) for key, item in value.items()
                if key.lower() not in {"lease", "api_key", "authorization", "diagnostics",
                                       "raw_response", "raw_responses", "responses"}}
    if isinstance(value, (tuple, list)):
        return [public_data(item) for item in value]
    return value


class RuntimeHost:
    """Construct and operate the real runtime only on its owning event loop."""
    def __init__(self, factory, *, request_timeout=10.0):
        self.factory = factory
        self.request_timeout = request_timeout
        self.loop = None
        self._runtime = None
        self._thread = None
        self._ready = Future()
        self._pending = threading.BoundedSemaphore(16)

    def start(self):
        if self._thread is not None:
            raise RuntimeError("Runtime host can only start once")
        self._thread = threading.Thread(target=self._run, name="m-agent-runtime", daemon=True)
        self._thread.start()
        self._ready.result(timeout=20)
        return self

    def _run(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self._start())
            self._ready.set_result(True)
            self.loop.run_forever()
        except BaseException as exc:
            if not self._ready.done():
                self._ready.set_exception(exc)
        finally:
            if self._runtime is not None:
                try:
                    self.loop.run_until_complete(self._runtime.center.stop(StopOptions(15000, "cancel")))
                except Exception:
                    pass  # The public close() operation reports shutdown failure first.
            remaining = asyncio.all_tasks(self.loop)
            for task in remaining:
                task.cancel()
            if remaining:
                self.loop.run_until_complete(asyncio.gather(*remaining, return_exceptions=True))
            self.loop.run_until_complete(self.loop.shutdown_asyncgens())
            self.loop.close()

    async def _start(self):
        self._runtime = self.factory()
        result = await self._runtime.center.start()
        if result.phase != "running":
            raise RuntimeError("Real runtime startup failed: " + str(result.error))

    def request(self, operation, payload=None):
        if self.loop is None or not self._ready.done() or not self._thread.is_alive():
            raise HTTPProblem(503, "runtime_unavailable", "Runtime is not running")
        if not self._pending.acquire(blocking=False):
            raise HTTPProblem(503, "runtime_capacity_exceeded", "Too many runtime operations await completion")
        try:
            future = asyncio.run_coroutine_threadsafe(self._request(operation, payload), self.loop)
        except BaseException:
            self._pending.release()
            raise
        future.add_done_callback(lambda _: self._pending.release())
        try:
            return future.result(timeout=self.request_timeout)
        except FutureTimeout:
            # The operation may already have taken effect. Do not promise rollback.
            raise HTTPProblem(504, "runtime_wait_timeout", "Runtime reply timed out; inspect current state before retrying") from None

    async def _request(self, operation, payload):
        runtime = self._runtime
        if operation == "state":
            value = runtime.snapshot()
        elif operation == "input":
            options = {}
            if "input_id" in payload:
                options["input_id"] = payload["input_id"]
            if "session_id" in payload:
                options["session"] = payload["session_id"]
            if "file_ids" in payload:
                options["file_ids"] = payload["file_ids"]
            value = runtime.input(payload["text"], **options)
            if not isinstance(value.subsystem_reply, Accepted):
                rejection = value.subsystem_reply
                code = rejection.error.code if isinstance(rejection, Rejected) else value.gateway_error
                raise HTTPProblem(429 if code == "capacity_exceeded" else 409,
                                  code or "input_rejected", "Runtime did not accept this input")
        elif operation == "message_ack":
            value = runtime.messages.acknowledge(payload["message_ids"])
        elif operation == "upload":
            raw = decode_blob(payload["content_base64"], runtime.files.max_file_bytes)
            record = await runtime.files.store_upload(payload["name"], raw, upload_id=payload.get("upload_id"))
            value = {**public_data(record), "download_url": "/api/files/" + record.file_id}
        elif operation == "file":
            record = next((v for v in runtime.files.files if v.file_id == payload), None)
            if record is None:
                raise HTTPProblem(404, "file_not_found", "No stored file has this ID")
            content = await asyncio.to_thread(runtime.files.read_bytes, payload)
            return content, record.name, record.media_type
        elif operation == "voice_synthesize":
            value = await runtime.synthesize(payload["request_id"], payload["message_id"])
        elif operation == "voice_transcribe":
            value = await runtime.transcribe(payload["request_id"], decode_blob(payload["audio_base64"], 1444096))
        elif operation == "voice_operation":
            value = runtime.voice_operation(payload)
        elif operation == "voice_cancel":
            value = runtime.voice_operation(payload, cancel=True)
        elif operation == "voice_audio":
            return await asyncio.to_thread(runtime.voice.read_audio, payload)
        elif operation == "replace":
            if runtime.center.scheduler.current_run is not None:
                raise HTTPProblem(409, "subject_running", "Wait for the current subject run to finish")
            runtime.replace_reasoner()
            value = {"replaced": True, "status": runtime.center.get_status()}
        elif operation == "interrupt":
            value = {"interrupted": runtime.center.interrupt_subject("user_requested_from_web"),
                     "status": runtime.center.get_status()}
        elif operation == "artifact":
            record = next((item for item in runtime.snapshot()["files"] if item.get("artifact_id") == payload), None)
            if record is None:
                raise HTTPProblem(404, "artifact_not_found", "No published artifact has this ID")
            path = Path(record["path"])
            try:
                root = runtime.output_dir.resolve(strict=True)
                if path.resolve(strict=True).parent != root:
                    raise HTTPProblem(409, "artifact_path_changed", "Published artifact is outside its output directory")
                # Cap the read independently of both file metadata and HTTP request.
                def read_bounded():
                    with path.open("rb") as stream:
                        return stream.read(131073)
                content = await asyncio.to_thread(read_bounded)
            except OSError:
                raise HTTPProblem(409, "artifact_unavailable", "Published artifact is no longer readable") from None
            if (len(content) > 131072 or len(content) != record["bytes_written"]
                    or hashlib.sha256(content).hexdigest() != record["sha256"]):
                raise HTTPProblem(409, "artifact_changed", "Published artifact no longer matches its execution evidence")
            return content, record["name"]
        else:
            raise HTTPProblem(404, "operation_not_found", "Unknown runtime operation")
        # Serialize on the owning loop, so mutable API event records cannot race
        # with HTTP serialization. Only plain detached data crosses threads.
        return json.loads(json.dumps(public_data(value), ensure_ascii=False, allow_nan=False))

    def close(self):
        if self._thread is None or not self._thread.is_alive():
            return
        async def stop():
            return await self._runtime.center.stop(StopOptions(15000, "cancel"))
        try:
            result = asyncio.run_coroutine_threadsafe(stop(), self.loop).result(timeout=17)
            if result.phase != "stopped":
                raise RuntimeError("Runtime shutdown is incomplete: " + result.phase)
        finally:
            self.loop.call_soon_threadsafe(self.loop.stop)
            self._thread.join(timeout=18)
        if self._thread.is_alive():
            raise RuntimeError("Runtime thread has not exited")


class DemoHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 16

    def __init__(self, address, runtime_host, *, max_clients=8):
        if address[0] != "127.0.0.1":
            raise ValueError("The demo server binds only to 127.0.0.1")
        self.runtime_host = runtime_host
        self._slots = threading.BoundedSemaphore(max_clients)
        super().__init__(address, DemoHandler)
        self.allowed_hosts = {f"127.0.0.1:{self.server_port}", f"localhost:{self.server_port}"}

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            try:
                request.settimeout(.05)
                request.sendall(b"HTTP/1.0 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                request.shutdown(socket.SHUT_WR)
                # Windows may reset a socket closed with unread request bytes,
                # discarding the response. Drain only a small bounded amount.
                remaining = 16384
                while remaining:
                    chunk = request.recv(min(remaining, 4096))
                    if not chunk:
                        break
                    remaining -= len(chunk)
            except OSError:
                pass  # The peer may already have consumed the 503 and closed.
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


class DemoHandler(BaseHTTPRequestHandler):
    server_version = "M-Agent/0"
    sys_version = ""
    protocol_version = "HTTP/1.0"
    max_body_bytes = 16384
    assets = {"/": ("index.html", "text/html; charset=utf-8"),
              "/monitor": ("monitor.html", "text/html; charset=utf-8"),
              "/static/monitor.js": ("monitor.js", "text/javascript; charset=utf-8"),
              "/static/monitor.css": ("monitor.css", "text/css; charset=utf-8"),
              "/static/recorder-worklet.js": ("recorder-worklet.js", "text/javascript; charset=utf-8"),
              "/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
              "/static/style.css": ("style.css", "text/css; charset=utf-8")}

    def setup(self):
        self.request.settimeout(5)
        super().setup()

    def log_message(self, format, *args):
        # URLs and request bodies may contain private user text; do not log them.
        pass

    def _reply(self, status, body, content_type="application/json; charset=utf-8", *, filename=None):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; media-src 'self' blob:; worker-src 'self'; "
                         "object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        if filename is not None:
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(filename, safe=""))
        self.end_headers()
        self.wfile.write(body)

    def _check_origin(self, mutation):
        hosts = self.headers.get_all("Host", ())
        if len(hosts) != 1 or hosts[0] not in self.server.allowed_hosts:
            raise HTTPProblem(403, "host_rejected", "Use this server's localhost URL")
        if mutation:
            origins = self.headers.get_all("Origin", ())
            if len(origins) != 1 or origins[0] != "http://" + hosts[0]:
                raise HTTPProblem(403, "origin_rejected", "Mutations require an exact same-origin Origin header")

    def _json_body(self, max_bytes=None):
        limit = self.max_body_bytes if max_bytes is None else max_bytes
        if self.headers.get("Transfer-Encoding") is not None:
            raise HTTPProblem(400, "transfer_encoding_rejected", "Use a bounded Content-Length body")
        lengths = self.headers.get_all("Content-Length", ())
        if len(lengths) != 1 or not re.fullmatch(r"[0-9]+", lengths[0]):
            raise HTTPProblem(411, "length_required", "One valid Content-Length header is required")
        if len(lengths[0]) > 8:
            raise HTTPProblem(413, "body_too_large", "JSON body exceeds the route's limit")
        length = int(lengths[0])
        if length > limit:
            raise HTTPProblem(413, "body_too_large", "JSON body exceeds the route's limit")
        if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
            raise HTTPProblem(415, "json_required", "Use application/json")
        body = self.rfile.read(length)
        if len(body) != length:
            raise HTTPProblem(400, "incomplete_body", "Body is shorter than Content-Length")
        def unique_pairs(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("Duplicate JSON keys")
                result[key] = value
            return result
        try:
            value = json.loads(body.decode("utf-8"), object_pairs_hook=unique_pairs)
        except (UnicodeError, ValueError):
            raise HTTPProblem(400, "invalid_json", "Body must be valid UTF-8 JSON without duplicate keys") from None
        if not isinstance(value, dict):
            raise HTTPProblem(400, "invalid_body", "A JSON object is required")
        return value

    def _handle(self, mutation):
        try:
            self._check_origin(mutation)
            url = urlsplit(self.path)
            if url.scheme or url.netloc or url.query or url.fragment:
                raise HTTPProblem(404, "route_not_found", "Unknown route")
            path = url.path
            if mutation:
                body = self._json_body(710000 if path == "/api/files" else
                                       2000000 if path == "/api/voice/transcribe" else None)
                if path == "/api/input":
                    if (not set(body) <= {"text", "input_id", "session_id", "file_ids"}
                            or not isinstance(body.get("text"), str) or not body["text"].strip()):
                        raise HTTPProblem(400, "invalid_input", "Provide nonblank text and optional input/session/file IDs")
                    for name in ("input_id", "session_id"):
                        if name in body:
                            require_id(body[name])
                    if "file_ids" in body:
                        require_id_list(body["file_ids"], 8)
                    self._reply(202, self.server.runtime_host.request("input", body))
                elif path == "/api/messages/ack":
                    if set(body) != {"message_ids"}:
                        raise HTTPProblem(400, "invalid_body", "Provide message_ids")
                    require_id_list(body["message_ids"], 64)
                    self._reply(200, self.server.runtime_host.request("message_ack", body))
                elif path == "/api/files":
                    if (not {"name", "content_base64"} <= set(body) or
                            not set(body) <= {"name", "content_base64", "upload_id"} or
                            not isinstance(body["name"], str) or not isinstance(body["content_base64"], str)):
                        raise HTTPProblem(400, "invalid_upload", "Provide name and content_base64, optional stable upload_id")
                    if "upload_id" in body:
                        require_id(body["upload_id"])
                    self._reply(201, self.server.runtime_host.request("upload", body))
                elif path == "/api/voice/synthesize":
                    if set(body) != {"request_id", "message_id"}:
                        raise HTTPProblem(400, "invalid_body", "Provide request_id and actual assistant message_id")
                    require_id(body["request_id"])
                    require_id(body["message_id"])
                    self._reply(202, self.server.runtime_host.request("voice_synthesize", body))
                elif path == "/api/voice/transcribe":
                    if (set(body) != {"request_id", "audio_base64", "mime_type"} or body["mime_type"] != "audio/wav"):
                        raise HTTPProblem(400, "invalid_audio", "Provide request_id, audio_base64 and mime_type audio/wav")
                    require_id(body["request_id"])
                    self._reply(202, self.server.runtime_host.request("voice_transcribe", body))
                elif re.fullmatch(r"/api/voice/operations/[0-9a-f]{32}/cancel", path):
                    if body:
                        raise HTTPProblem(400, "invalid_body", "Cancellation expects an empty object")
                    self._reply(200, self.server.runtime_host.request("voice_cancel", path.split('/')[4]))
                elif path in ("/api/reasoner/replace", "/api/interrupt"):
                    if body:
                        raise HTTPProblem(400, "invalid_body", "This operation expects an empty JSON object")
                    self._reply(200, self.server.runtime_host.request("replace" if path.endswith("replace") else "interrupt"))
                else:
                    raise HTTPProblem(404, "route_not_found", "Unknown route")
            elif path == "/api/state":
                self._reply(200, self.server.runtime_host.request("state"))
            elif path == "/api/scenario":
                from ..real_scenario import ARCHIVE, BRIEF, CONFIRM
                self._reply(200, {"archive": ARCHIVE, "brief": BRIEF, "confirm": CONFIRM})
            elif path.startswith("/api/files/"):
                file_id = path.removeprefix("/api/files/")
                require_id(file_id)
                data, filename, media_type = self.server.runtime_host.request("file", file_id)
                self._reply(200, data, media_type, filename=filename)
            elif re.fullmatch(r"/api/voice/operations/[0-9a-f]{32}", path):
                self._reply(200, self.server.runtime_host.request("voice_operation", path.split('/')[4]))
            elif re.fullmatch(r"/api/voice/audio/[0-9a-f]{32}", path):
                data, media_type = self.server.runtime_host.request("voice_audio", path.split('/')[4])
                self._reply(200, data, media_type)
            elif path.startswith("/api/artifacts/"):
                artifact_id = path.removeprefix("/api/artifacts/")
                if not re.fullmatch(r"[0-9a-f]{32}", artifact_id):
                    raise HTTPProblem(404, "artifact_not_found", "No published artifact has this ID")
                data, filename = self.server.runtime_host.request("artifact", artifact_id)
                self._reply(200, data, "text/markdown; charset=utf-8", filename=filename)
            elif path in self.assets:
                name, content_type = self.assets[path]
                resource = files("m_agent.web").joinpath("static", name)
                if not resource.is_file():
                    raise HTTPProblem(503 if path == "/" else 404, "frontend_not_installed", "The frontend asset is not installed")
                self._reply(200, resource.read_bytes(), content_type)
            else:
                raise HTTPProblem(404, "route_not_found", "Unknown route")
        except HTTPProblem as exc:
            self._reply(exc.status, {"error": exc.code, "message": exc.message})
        except ValueError as exc:
            code = getattr(exc, "code", "invalid_argument")
            self._reply(429 if "capacity" in code else 409 if "conflict" in code else 400,
                        {"error": code, "message": str(exc)[:256]})
        except (TimeoutError, ConnectionError, BrokenPipeError):
            self.close_connection = True
        except Exception as exc:
            self._reply(500, {"error": "runtime_error", "message": type(exc).__name__})

    def do_GET(self):
        try:
            self._handle(False)
        except (TimeoutError, ConnectionError):
            self.close_connection = True

    def do_POST(self):
        try:
            self._handle(True)
        except (TimeoutError, ConnectionError):
            self.close_connection = True


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run the real M-Agent localhost demo")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--env", default=".env", help="Local credentials file (never served)")
    parser.add_argument("--output", default="artifacts/live-demo", help="Directory for actual Markdown deliverables")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("--port must be within 1..65535")
    from ..real_config import RealConfig
    from ..real_runtime import RealRuntime
    config = RealConfig.load(args.env)
    host = RuntimeHost(lambda: RealRuntime(config, args.output)).start()
    server = None
    try:
        server = DemoHTTPServer(("127.0.0.1", args.port), host)
        print(f"M-Agent real runtime: http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever(poll_interval=.25)
    except KeyboardInterrupt:
        pass
    finally:
        if server is not None:
            server.server_close()
        host.close()


if __name__ == "__main__":
    main()
