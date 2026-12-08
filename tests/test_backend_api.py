import json
import socket
from concurrent.futures import ThreadPoolExecutor
import time
from threading import Event
import tempfile
import unittest
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

from litagent.backend import BackendConfig, LitAgentService, create_server
from litagent.models import Paper
from litagent.storage import LibraryStore


class ApiTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        store = LibraryStore(self.root)

        def fetch(paper, raw):
            path = raw / "seed.pdf"
            path.write_bytes(b"offline fixture")
            return SimpleNamespace(ok=True, pdf_path=str(path))

        def parse(paper, pdf_path, parsed, figures, *, render_figures):
            self.assertTrue(render_figures)
            path = parsed / "seed.md"
            path.write_text("Body\n## References Section (Extracted)\nCitation", encoding="utf-8")
            return SimpleNamespace(md_path=str(path), page_count=3)

        service = LitAgentService(store, search_fn=lambda **kw: ([Paper("seed", "Seed", abstract="Carbon")], ["[openalex] search failed: api_key=secret"]),
                                  snowball_fn=lambda p, **kw: ([Paper("next", "Next")], []),
                                  fetch_fn=fetch, parse_fn=parse)
        self.service = service
        config = BackendConfig(lib_dir=self.root, port=0, max_body_bytes=512, cors_origin="http://localhost")
        self.server = create_server(config, service)
        thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, expected=200):
        conn = HTTPConnection(*self.server.server_address, timeout=5)
        try:
            raw = body if isinstance(body, bytes) or body is None else json.dumps(body).encode()
            conn.request(method, "/api/" + path, body=raw)
            response = conn.getresponse()
            payload = json.loads(response.read())
            self.assertEqual(response.status, expected, payload)
            self.assertEqual(response.getheader("Access-Control-Allow-Origin"), "http://localhost")
            self.assertEqual(payload["ok"], expected == 200)
            if method == "OPTIONS" or expected == 405:
                self.assertIn("GET", response.getheader("Allow"))
            return payload["data" if expected == 200 else "error"]
        finally:
            conn.close()

    def test_workflow(self):
        self.assertTrue(self.request("GET", "health")["version"])
        for count in (1, 0):
            found = self.request("POST", "search", {"query": "carbon"})
            self.assertEqual(found["newly_added"], count)
            self.assertEqual(found["warnings"], ["[openalex] search failed"])
        base = "papers/seed"
        self.assertFalse(self.request("GET", base)["has_pdf"])
        self.request("GET", base + "/parsed", expected=404)
        self.request("POST", base + "/parse", expected=409)
        self.request("PATCH", base + "/status", {"status": "shortlisted", "reason": "match", "score": 2})
        listing = self.request("GET", "papers?q=cArBoN&limit=1&status=shortlisted&order=year")
        self.assertEqual(listing["papers"][0]["screen_reason"], "match")
        self.assertEqual(self.request("POST", base + "/snowball")["newly_added"], 1)
        self.assertTrue(self.request("POST", base + "/fetch")["has_pdf"])
        parsed = self.request("POST", base + "/parse", {"render_figures": True, "packet": True})
        self.assertEqual(parsed["paper"]["page_count"], 3)
        self.assertTrue(Path(parsed["packet_path"]).is_file())
        self.assertEqual(self.request("GET", base + "/parsed?body_only=true&max_chars=3")["content"], "Bod")
        self.assertIn("Body", self.request("POST", base + "/packet")["content"])
        saved = self.request("PUT", base + "/note", {"tldr": "Summary", "rating": 4})
        self.assertEqual(saved["note"]["rating"], 4)
        self.assertIn("Summary", Path(saved["paper"]["note_md_path"]).read_text(encoding="utf-8"))
        self.assertEqual(self.request("GET", "status")["counts"]["read"], 1)
        self.request("PUT", "synthesis", {"content": "Review"})
        self.assertEqual(self.request("GET", "synthesis")["content"], "Review")
        exports = self.request("POST", "export")
        self.assertIn("SYNTHESIS.md", Path(exports["index_path"]).read_text(encoding="utf-8"))
        self.assertIn("Seed", Path(exports["bib_path"]).read_text(encoding="utf-8"))

    def test_errors_and_preflight(self):
        for method, path, body, code in [
            ("GET", "missing", None, 404), ("GET", "papers/missing", None, 404),
            ("DELETE", "health", None, 405), ("POST", "search", b"{", 400),
            ("POST", "search", b"x" * 513, 413), ("GET", "papers?limit=-1", None, 400),
            ("PUT", "synthesis", [], 400), ("PATCH", "papers/id/status", {"status": "other"}, 400),
            ("GET", "papers/id/parsed?body_only=perhaps", None, 400),
        ]:
            with self.subTest(path=path, code=code):
                self.assertTrue(self.request(method, path, body, code)["message"])
        self.request("OPTIONS", "health")

    def test_newlines_score_and_malformed_target(self):
        for content, normalized in [("a\r\nb\rc", "a\nb\nc"), ("", "")]:
            self.request("PUT", "synthesis", {"content": content})
            self.assertEqual(self.request("GET", "synthesis")["content"], normalized)
            self.assertEqual((self.root / "SYNTHESIS.md").read_bytes(), normalized.encode())
        self.request("POST", "search", {"query": "x"})
        data = self.request("PATCH", "papers/seed/status", {"status": "read", "score": 2**63})
        self.assertEqual(data["paper"]["relevance_score"], float(2**63))
        self.request("PATCH", "papers/seed/status", {"status": "read", "score": 10**310}, 400)
        self.service.store.update_status(["seed"], status="read", score=float("inf"))
        self.assertIsNone(self.request("GET", "papers/seed")["paper"]["relevance_score"])
        for path in ("papers/%FF", "papers?q=%FF"):
            self.request("GET", path, expected=400)
        with socket.create_connection(self.server.server_address, timeout=2) as sock:
            sock.sendall(b"GET /api/health INVALID VERSION\r\n\r\n")
            with sock.makefile("rb") as stream:
                headers, body = stream.read().split(b"\r\n\r\n", 1)
            self.assertIn(b"400", headers)
            self.assertFalse(json.loads(body)["ok"])

    def test_host_origin_and_bearer(self):
        config = BackendConfig(lib_dir=self.root, port=0, auth_token="test-token")
        with create_server(config, self.service) as server:
            thread = Thread(target=server.serve_forever, args=(0.01,))
            thread.start()
            try:
                for method, headers, status in [
                    ("GET", {"Host": "other.example"}, 400),
                    ("PUT", {"Origin": "https://other.example"}, 400),
                    ("GET", {}, 401), ("GET", {"Authorization": "Bearer wrong"}, 401),
                    ("GET", {"Authorization": "Bearer test-token"}, 200),
                    ("OPTIONS", {"Origin": f"http://127.0.0.1:{server.server_port}"}, 200),
                ]:
                    with self.subTest(headers=headers):
                        conn = HTTPConnection(*server.server_address, timeout=2)
                        try:
                            conn.request(method, "/api/health", headers=headers)
                            response = conn.getresponse()
                            self.assertEqual(response.status, status)
                            self.assertEqual(json.loads(response.read())["ok"], status == 200)
                        finally:
                            conn.close()
            finally:
                server.shutdown()
                thread.join()

    def test_slow_search_does_not_block_reads(self):
        entered, release = Event(), Event()
        def slow_search(**kw):
            entered.set()
            release.wait(4)
            return [], []
        self.service.search_fn = slow_search
        with ThreadPoolExecutor(1) as pool:
            result = pool.submit(self.request, "POST", "search", {"query": "x"})
            try:
                self.assertTrue(entered.wait(2))
                start = time.monotonic()
                self.request("GET", "health")
                self.request("GET", "papers")
                self.assertLess(time.monotonic() - start, 2)
            finally:
                release.set()
            result.result()

    def test_stalled_socket_cap_timeout_and_shutdown(self):
        config = BackendConfig(lib_dir=self.root, port=0, max_connections=1, request_timeout=0.5)
        with create_server(config, self.service) as server:
            thread = Thread(target=server.serve_forever, args=(0.01,))
            thread.start()
            try:
                with socket.create_connection(server.server_address, timeout=2) as stalled:
                    stalled.sendall(b"GET /api/health HTTP/1.1\r\n")
                    with socket.create_connection(server.server_address, timeout=2) as excess:
                        self.assertEqual(excess.recv(1), b"")
                    self.assertEqual(stalled.recv(1), b"")
                with socket.create_connection(server.server_address, timeout=2) as stalled:
                    stalled.sendall(b"GET /api/health HTTP/1.1\r\n")
                    with socket.create_connection(server.server_address, timeout=2) as excess:
                        self.assertEqual(excess.recv(1), b"")
                    start = time.monotonic()
                    server.shutdown()
                    self.assertEqual(stalled.recv(1), b"")
                    self.assertLess(time.monotonic() - start, 0.45)
            finally:
                server.shutdown()
                thread.join()

    def test_slowloris_trickle_hits_total_deadline_and_frees_slot(self):
        config = BackendConfig(lib_dir=self.root, port=0, max_connections=1, request_timeout=0.35)
        with create_server(config, self.service) as server:
            thread = Thread(target=server.serve_forever, args=(0.01,))
            thread.start()
            try:
                start = time.monotonic()
                with socket.create_connection(server.server_address, timeout=2) as trickle:
                    trickle.settimeout(0.2)
                    trickle.sendall(b"GET /api/health HTTP/1.1\r\n")
                    disconnected = False
                    for i in range(25):
                        time.sleep(0.05)
                        try:
                            trickle.sendall(f"X-Pad-{i}: a\r\n".encode())
                        except OSError:
                            disconnected = True
                            break
                        if time.monotonic() - start > 1.2:
                            break
                    if not disconnected:
                        # Server should close the trickle connection right after deadline
                        try:
                            data = trickle.recv(16)
                            disconnected = data == b""
                        except OSError:
                            disconnected = True
                    self.assertTrue(disconnected)
                    self.assertLess(time.monotonic() - start, 1.5)

                # Slot must now be free for a normal request
                conn = HTTPConnection(*server.server_address, timeout=2)
                try:
                    conn.request("GET", "/api/health")
                    resp = conn.getresponse()
                    self.assertEqual(resp.status, 200)
                finally:
                    conn.close()
            finally:
                server.shutdown()
                thread.join()

    def test_shutdown_drains_inflight_write_cleanly(self):
        from unittest.mock import patch
        from litagent.backend import services as svc_mod

        entered, release = Event(), Event()
        real_export = svc_mod.export_library

        def slow_export(store, **kwargs):
            entered.set()
            release.wait(2)
            return real_export(store, **kwargs)

        config = BackendConfig(lib_dir=self.root, port=0, shutdown_timeout=3.0)
        with create_server(config, self.service) as server:
            thread = Thread(target=server.serve_forever, args=(0.01,))
            thread.start()
            try:
                with patch.object(svc_mod, "export_library", side_effect=slow_export):
                    def do_put():
                        conn = HTTPConnection(*server.server_address, timeout=5)
                        try:
                            conn.request("PUT", "/api/synthesis", body=json.dumps({"content": "Committed"}).encode())
                            return conn.getresponse().status
                        finally:
                            conn.close()

                    with ThreadPoolExecutor(1) as pool:
                        fut = pool.submit(do_put)
                        self.assertTrue(entered.wait(2))
                        # Initiate shutdown mid-write, then release export shortly after
                        shutdown_thread = Thread(target=server.shutdown)
                        shutdown_thread.start()
                        time.sleep(0.12)
                        self.assertTrue(shutdown_thread.is_alive())
                        release.set()
                        shutdown_thread.join(timeout=3)
                        self.assertFalse(shutdown_thread.is_alive())
                        self.assertEqual(fut.result(timeout=3), 200)
                self.assertEqual((self.root / "SYNTHESIS.md").read_text(encoding="utf-8"), "Committed")
                self.assertIn("SYNTHESIS.md", (self.root / "INDEX.md").read_text(encoding="utf-8"))
            finally:
                release.set()
                server.shutdown()
                thread.join()

    def test_query_integer_upper_bounds_return_400(self):
        self.request("GET", "papers?limit=999999999999999999999", expected=400)
        self.request("GET", "papers/seed/parsed?max_chars=999999999999999999999", expected=400)

    def test_frontend_static_assets_and_security(self):
        for path, ctype, marker in [
            ("/", "text/html", b"litagent"),
            ("/assets/styles.css", "text/css", b"--accent"),
            ("/assets/app.js", "application/javascript", b"/api/"),
        ]:
            conn = HTTPConnection(*self.server.server_address, timeout=2)
            try:
                conn.request("GET", path)
                resp = conn.getresponse()
                body = resp.read()
                self.assertEqual(resp.status, 200, path)
                self.assertIn(ctype, resp.getheader("Content-Type"))
                self.assertEqual(resp.getheader("X-Content-Type-Options"), "nosniff")
                self.assertIn(marker, body)
            finally:
                conn.close()

        # Path traversal and invalid Host must be rejected cleanly
        for path, headers, expected in [
            ("/assets/../config.py", {}, 404),
            ("/", {"Host": "evil.example"}, 400),
        ]:
            conn = HTTPConnection(*self.server.server_address, timeout=2)
            try:
                conn.request("GET", path, headers=headers)
                resp = conn.getresponse()
                payload = json.loads(resp.read())
                self.assertEqual(resp.status, expected, path)
                self.assertFalse(payload["ok"])
            finally:
                conn.close()


