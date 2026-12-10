"""HTTP boundary tests; the runtime factory alone is replaced for these tests."""
import hashlib
from http.client import HTTPConnection
import json
from pathlib import Path
import socket
import tempfile
import threading
from types import SimpleNamespace
import unittest

from m_agent.contracts.control import GatewayReply
from m_agent.contracts.data import Accepted
from m_agent.web.server import DemoHTTPServer, RuntimeHost


class TestRuntime:
    def __init__(self, output, records, thread_log):
        self.output_dir = output
        self.records = records
        self.thread_log = thread_log
        self.owner = threading.get_ident()
        self.inputs = []
        self.replacements = 0
        self.interruptions = 0
        self.center = TestCenter(self)
        self.check()

    def check(self):
        current = threading.get_ident()
        self.thread_log.append(current)
        if current != self.owner:
            raise RuntimeError("Runtime accessed outside its owning thread")

    def input(self, text):
        self.check()
        self.inputs.append(text)
        if text == "busy":
            self.center.scheduler.current_run = object()
        return GatewayReply(subsystem_reply=Accepted("input-" + str(len(self.inputs))))

    def replace_reasoner(self):
        self.check()
        self.replacements += 1

    def snapshot(self):
        self.check()
        return {"mode": "real", "files": self.records, "inputs": self.inputs,
                "replacements": self.replacements, "interruptions": self.interruptions,
                "lease": "do-not-serve-lease", "api_key": "do-not-serve-key",
                "nested": {"raw_response": "do-not-serve-provider-body", "visible": "yes"}}


class TestCenter:
    def __init__(self, runtime):
        self.runtime = runtime
        self.scheduler = SimpleNamespace(current_run=None)

    async def start(self):
        self.runtime.check()
        return SimpleNamespace(phase="running")

    async def stop(self, options):
        self.runtime.check()
        return SimpleNamespace(phase="stopped")

    def get_status(self):
        self.runtime.check()
        return {"phase": "running"}

    def interrupt_subject(self, reason):
        self.runtime.check()
        self.runtime.interruptions += 1
        self.scheduler.current_run = None
        return True


class WebServerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="m-agent-http-")
        self.output = Path(self.directory.name)
        self.content = "# 真实文件\nUTF-8 内容".encode("utf-8")
        self.artifact_id = "a" * 32
        self.path = self.output / "brief.md"
        self.path.write_bytes(self.content)
        self.records = [{"artifact_id": self.artifact_id, "name": "brief.md", "path": str(self.path),
                         "bytes_written": len(self.content), "sha256": hashlib.sha256(self.content).hexdigest()}]
        self.thread_log = []
        self.host = RuntimeHost(lambda: TestRuntime(self.output, self.records, self.thread_log)).start()
        self.server = DemoHTTPServer(("127.0.0.1", 0), self.host)
        self.server_thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        self.server_thread.start()
        self.origin = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.server_thread.join(2)
        self.host.close()
        self.directory.cleanup()

    def request(self, method, path, body=None, headers=None):
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        defaults = {"Origin": self.origin, "Content-Type": "application/json"}
        if headers:
            defaults.update(headers)
        defaults = {key: value for key, value in defaults.items() if value is not None}
        if isinstance(body, dict):
            body = json.dumps(body).encode("utf-8")
        try:
            connection.request(method, path, body, defaults)
            response = connection.getresponse()
            content = response.read()
            return response.status, dict(response.getheaders()), content
        finally:
            connection.close()

    def test_state_serializes_only_public_detached_data_on_owner_thread(self):
        status, headers, body = self.request("GET", "/api/state")
        self.assertEqual(status, 200)
        value = json.loads(body)
        self.assertEqual(value["mode"], "real")
        self.assertEqual(value["nested"], {"visible": "yes"})
        self.assertNotIn(b"do-not-serve", body)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertEqual(set(self.thread_log), {self.host._thread.ident})
        self.assertNotIn(threading.get_ident(), self.thread_log)

    def test_input_replace_and_interrupt_dispatch_actual_runtime_methods(self):
        status, _, body = self.request("POST", "/api/input", {"text": "hello"})
        self.assertEqual(status, 202)
        self.assertEqual(json.loads(body)["subsystem_reply"]["receipt"], "input-1")
        self.assertEqual(self.request("POST", "/api/reasoner/replace", {})[0], 200)
        self.assertEqual(self.request("POST", "/api/input", {"text": "busy"})[0], 202)
        status, _, body = self.request("POST", "/api/reasoner/replace", {})
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body)["error"], "subject_running")
        self.assertEqual(self.request("POST", "/api/interrupt", {})[0], 200)
        status, _, body = self.request("GET", "/api/state")
        value = json.loads(body)
        self.assertEqual(value["inputs"], ["hello", "busy"])
        self.assertEqual(value["replacements"], 1)
        self.assertEqual(value["interruptions"], 1)
        self.assertEqual(set(self.thread_log), {self.host._thread.ident})

    def test_host_and_exact_origin_are_required_for_mutation(self):
        for headers in ({"Origin": None}, {"Origin": "null"}, {"Origin": "https://malicious.example"},
                        {"Origin": self.origin + "/"}, {"Host": "malicious.example"},
                        {"Host": f"localhost:{self.server.server_port}"}):
            with self.subTest(headers=headers):
                self.assertEqual(self.request("POST", "/api/input", {"text": "blocked"}, headers)[0], 403)
        self.assertEqual(self.request("GET", "/api/state", headers={"Host": "malicious.example"})[0], 403)
        self.assertEqual(json.loads(self.request("GET", "/api/state")[2])["inputs"], [])

    def test_json_and_length_limits_reject_without_dispatch(self):
        cases = ((b"{", {}, 400), (b"[]", {}, 400), (b'{"text":"x","text":"y"}', {}, 400),
                 (b"{}", {"Content-Type": "text/plain"}, 415),
                 (b"{}", {"Content-Length": "16385"}, 413),
                 (b"{}", {"Transfer-Encoding": "chunked"}, 400),
                 ({"text": ""}, {}, 400), ({"text": "x", "other": 1}, {}, 400))
        for body, headers, expected in cases:
            with self.subTest(body=body, headers=headers):
                self.assertEqual(self.request("POST", "/api/input", body, headers)[0], expected)
        self.assertEqual(self.request("POST", "/api/interrupt", {"reason": "not accepted"})[0], 400)
        self.assertEqual(json.loads(self.request("GET", "/api/state")[2])["inputs"], [])

    def test_download_only_known_file_and_verify_actual_evidence(self):
        path = "/api/artifacts/" + self.artifact_id
        status, headers, data = self.request("GET", path)
        self.assertEqual(status, 200)
        self.assertEqual(data, self.content)
        self.assertTrue(headers["Content-Type"].startswith("text/markdown"))
        self.assertIn("attachment", headers["Content-Disposition"])
        self.path.write_bytes(b"externally changed")
        status, _, body = self.request("GET", path)
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body)["error"], "artifact_changed")
        self.path.unlink()
        self.assertEqual(self.request("GET", path)[0], 409)

    def test_path_routes_cannot_expose_configuration_or_arbitrary_files(self):
        for path in ("/.env", "/static/../../.env", "/static/%2e%2e/.env", "/api/artifacts/../brief.md",
                     "/api/artifacts/" + "f" * 32, "/api/state?file=.env", "//evil.example/api/state"):
            with self.subTest(path=path):
                self.assertEqual(self.request("GET", path)[0], 404)
        status, _, body = self.request("GET", "/api/scenario")
        self.assertEqual(status, 200)
        self.assertEqual(set(json.loads(body)), {"archive", "brief", "confirm"})
        self.assertEqual(json.loads(self.request("GET", "/api/state")[2])["inputs"], [])

    def test_installed_frontend_assets_are_real_files_with_restricted_csp(self):
        status, headers, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b'<html lang="zh-CN">', body)
        self.assertIn(b'<script src="/static/app.js" defer></script>', body)
        self.assertIn("script-src 'self'", headers["Content-Security-Policy"])
        for route, content_type in (("/static/app.js", "text/javascript"), ("/static/style.css", "text/css")):
            status, headers, body = self.request("GET", route)
            self.assertEqual(status, 200)
            self.assertTrue(headers["Content-Type"].startswith(content_type))
            self.assertGreater(len(body), 100)

    def test_thread_capacity_rejects_excess_clients_without_new_worker(self):
        entered = threading.Event()
        class OneClientServer(DemoHTTPServer):
            def process_request_thread(inner, request, address):
                entered.set()
                return super().process_request_thread(request, address)
        server = OneClientServer(("127.0.0.1", 0), self.host, max_clients=1)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        thread.start()
        held = socket.create_connection(server.server_address, timeout=2)
        try:
            held.sendall(b"GET /api/state HTTP/1.1\r\n")
            self.assertTrue(entered.wait(2))
            connection = HTTPConnection(*server.server_address, timeout=2)
            try:
                connection.request("GET", "/api/state")
                response = connection.getresponse()
                self.assertEqual(response.status, 503)
                response.read()
            finally:
                connection.close()
        finally:
            held.close()
            server.shutdown()
            server.server_close()
            thread.join(2)


if __name__ == "__main__":
    unittest.main()
