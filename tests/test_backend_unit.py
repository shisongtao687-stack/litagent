import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, mock_open, patch
import tempfile
import unittest

from litagent.backend import BackendConfig, LitAgentService
from litagent.backend import schemas
from litagent.backend.errors import BadRequestError, ConflictError, NotFoundError, PayloadTooLargeError
from litagent.backend.router import Router
from litagent.models import Paper
from litagent.storage import LibraryStore


class BackendUnits(unittest.TestCase):
    def test_config(self):
        self.assertEqual(BackendConfig(port=0).port, 0)
        for options in ({"port": -1}, {"port": 65536}, {"port": True}, {"lib_dir": " "}, {"max_body_bytes": 0}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                BackendConfig(**options)

    def test_errors_and_json(self):
        error = ConflictError("message", {"id": "abc"})
        self.assertEqual(error.payload()["error"], {"code": "conflict", "message": "message", "details": {"id": "abc"}})
        for raw in (b"null", b"[]", b"\xff", b'{"a":1,"a":2}', b'{"score":NaN}', b'{"score":1e500}'):
            with self.subTest(raw=raw), self.assertRaises(BadRequestError):
                schemas.parse_json(raw, 200)
        with self.assertRaises(PayloadTooLargeError):
            schemas.parse_json(b"{}", 1)

    def test_validation(self):
        for fn, args in [(schemas.search, ({"query": " "},)), (schemas.search, ({"query": "q", "sources": []},)),
                         (schemas.snowball, ({"direction": "sideways"},)), (schemas.parse, ({"packet": 1},)),
                         (schemas.status, ({"status": "read", "score": True},)),
                         (schemas.note, ({"tags": [1]}, "p")), (schemas.note, ({"paper_id": "q"}, "p")),
                         (schemas.synthesis, ({"content": None},))]:
            with self.subTest(fn=fn, args=args), self.assertRaises(BadRequestError):
                fn(*args)

    def test_router(self):
        router = Router(BackendConfig())
        router.add("GET", "/x/{id}", lambda p, q, b: [p["id"], q["term"]])
        self.assertEqual(router.dispatch("GET", "/x/a%20b?term=a+b")[2]["data"], ["a b", "a b"])
        with self.assertLogs(level="ERROR"):
            status, _, payload = router.dispatch("GET", "/x/a")
        self.assertEqual(status, 500)
        self.assertEqual(payload["error"]["message"], "Internal server error")

    def test_service_existing_library(self):
        with tempfile.TemporaryDirectory() as directory:
            store = LibraryStore(directory)
            store.upsert_paper(Paper("one", "Existing"))
            store.set_meta("topic", "Metals")
            service = LitAgentService(store)
            self.assertEqual(service.status()["topic"], "Metals")
            self.assertIsNone(service.detail("one")["note"])
            with self.assertRaises(NotFoundError):
                service.synthesis()

class ServiceRegressions(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = LibraryStore(directory.name)
        self.service = LitAgentService(self.store)
        self.store.upsert_paper(Paper("seed", "Seed"))

    def test_search_and_snowball_preserve_screening_and_filter_oa(self):
        self.store.update_status(["seed"], status="rejected")
        self.service.search_fn = lambda **kw: ([Paper("seed", "Seed", is_open_access=True),
                                                Paper("closed", "Closed")], ["[arxiv] secret", "secret"])
        data = self.service.search(oa_only=True)
        self.assertEqual([p["status"] for p in data["papers"]], ["rejected"])
        self.assertIsNone(self.store.get_paper("closed"))
        self.assertEqual(data["warnings"], ["[arxiv] search failed", "search failed"])
        self.service.snowball_fn = lambda *args: ([Paper("seed", "Seed")], [])
        self.assertEqual(self.service.snowball("seed")["papers"][0]["status"], "rejected")

    def test_fetch_failure_and_path_guards(self):
        fetch = Mock(return_value=SimpleNamespace(ok=False, reason="C:/private/secret.pdf"))
        self.service.fetch_fn = fetch
        with self.assertRaisesRegex(ConflictError, "^PDF download failed$"):
            self.service.fetch("seed")
        for target in ("file:///example", "http://127.0.0.1/", "https://[::1]/", "http://169.254.1.1/"):
            paper = self.store.get_paper("seed")
            paper.pdf_url = target
            self.store._write_paper_row(paper)
            with self.assertRaises(BadRequestError):
                self.service.fetch("seed")
        self.assertEqual(fetch.call_count, 1)
        with self.assertRaises(BadRequestError):
            self.service.packet("../seed")
        paper.parsed_md_path = str(self.store.root.parent / "private.md")
        self.store._write_paper_row(paper)
        with self.assertRaises(BadRequestError):
            self.service.parsed("seed")

    def test_redirect_revalidates_before_connecting(self):
        from litagent.backend.download import download
        connection = Mock()
        response = connection.getresponse.return_value
        response.status = 302
        response.getheader.return_value = "http://127.0.0.1/internal"
        with patch("http.client.HTTPConnection", return_value=connection), patch("socket.create_connection") as connect:
            with self.assertRaises(BadRequestError):
                download("http://8.8.8.8/file", headers={}, timeout=1, retries=0)
        connect.assert_called_once()

    def test_publication_rolls_back_note_synthesis_and_exports(self):
        self.service.synthesis("old")
        self.service.save_note("seed", schemas.note({"tldr": "old note"}, "seed"))
        files = [self.store.root / name for name in ("SYNTHESIS.md", "INDEX.md", "papers.bib", "notes/seed.md")]
        original = [p.read_bytes() for p in files]
        from litagent.backend.publication import os
        replace = os.replace
        for operation, target in [
            (lambda: self.service.synthesis("new"), "INDEX.md"),
            (lambda: self.service.save_note("seed", schemas.note({"tldr": "new"}, "seed")), "seed.md"),
            (lambda: self.service.save_note("seed", schemas.note({"tldr": "new"}, "seed")), "INDEX.md"),
            (lambda: self.service.update_status("seed", status="rejected"), "INDEX.md"),
        ]:
            def fail_once(src, dst):
                if Path(dst).name == target:
                    raise OSError("injected write failure")
                return replace(src, dst)
            with self.subTest(target=target), patch.object(os, "replace", side_effect=fail_once):
                with self.assertRaises(OSError):
                    operation()
            self.assertEqual(original, [p.read_bytes() for p in files])
            self.assertEqual(self.store.get_note("seed").tldr, "old note")
            self.assertEqual(self.store.get_paper("seed").status, "read")

    def test_reparse_exact_count_and_bounded_reads(self):
        paper = self.store.get_paper("seed")
        pdf = self.store.raw_dir / "seed.pdf"
        pdf.write_bytes(b"fixture")
        paper.local_pdf_path, paper.page_count = str(pdf), 3
        self.store.upsert_paper(paper)

        def parse(paper, pdf, parsed, figures, **kw):
            md = parsed / "short.md"
            md.write_text("short", encoding="utf-8")
            return SimpleNamespace(md_path=str(md), page_count=1)
        self.service.parse_fn = parse
        data = self.service.parse("seed")["paper"]
        self.assertEqual(data["page_count"], 1)
        self.assertEqual(Path(data["parsed_md_path"]).name, "short.md")
        with patch.object(self.store, "list_papers", wraps=self.store.list_papers) as listing:
            self.service.papers(limit=1)
            self.assertEqual(listing.call_args.kwargs["limit"], 1)
        with patch.object(Path, "open", mock_open(read_data="short")) as stream:
            self.assertEqual(self.service.parsed("seed", max_chars=2)["content"], "sh")
            stream().read.assert_called_once_with(2)

    def test_token_required_and_invalid_cli_port(self):
        with self.assertRaises(ValueError):
            BackendConfig(host="0.0.0.0", auth_token="")
        result = subprocess.run([sys.executable, "-m", "litagent", "serve", "--port", "65536"],
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("port", result.stderr)
        self.assertNotIn("Traceback", result.stderr)


    def test_library_lock_between_processes(self):
        script = """
import sys
from litagent.storage import LibraryStore
from litagent.backend.services import LitAgentService
store = LibraryStore(sys.argv[1])
print("ready", flush=True)
sys.stdin.readline()
LitAgentService(store).synthesis("child")
"""
        with subprocess.Popen([sys.executable, "-c", script, str(self.store.root)], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True) as child:
            self.assertEqual(child.stdout.readline().strip(), "ready")
            with self.store.transaction():
                child.stdin.write("go\n")
                child.stdin.flush()
                with self.assertRaises(subprocess.TimeoutExpired):
                    child.wait(timeout=0.25)
                self.assertFalse((self.store.root / "SYNTHESIS.md").exists())
            self.assertEqual(child.wait(timeout=5), 0)
            self.assertEqual(self.service.synthesis()["content"], "child")

    def test_strict_output_and_urlsplit_failure(self):
        router = Router(BackendConfig())
        router.add("GET", "/value", lambda *args: float("nan"))
        with self.assertLogs(level="ERROR"):
            status, _, raw = router.dispatch("GET", "/value", encode=True)
        self.assertEqual(status, 500)
        self.assertNotIn(b"NaN", raw)
        self.assertEqual(router.dispatch("GET", "http://[broken")[0], 400)

    def test_semantic_scholar_oa_parameter_survives_encoding(self):
        from litagent.sources.semantic_scholar import search_semantic_scholar
        with patch("litagent.sources.http_client.request_bytes", return_value=(b'{"data":[]}', {})) as network:
            search_semantic_scholar("term", oa_only=True)
        self.assertIn("openAccessPdf=", network.call_args.args[0])

    def test_commit_failure_holds_lock_until_restore_and_preserves_failed_backup(self):
        import json
        import threading
        from litagent.backend import publication as pub_mod

        self.service.synthesis("original")
        syn_path = self.store.root / "SYNTHESIS.md"

        # Part A: commit fails -> outer lock stays held during restore, file restored cleanly
        restore_entered = threading.Event()
        release_restore = threading.Event()
        other_entered = threading.Event()
        real_restore = pub_mod.Publication.restore_on_failure

        def slow_restore(pub_self):
            restore_entered.set()
            release_restore.wait(2)
            return real_restore(pub_self)

        real_tx = self.store.transaction

        from contextlib import contextmanager

        fail_once = {"armed": True}

        @contextmanager
        def failing_commit_tx():
            with real_tx():
                yield
            if fail_once["armed"]:
                fail_once["armed"] = False
                raise OSError("simulated commit failure")

        def competing_write():
            with pub_mod.publication(self.store) as files:
                other_entered.set()
                files.text(syn_path, "concurrent-winner")

        with patch.object(self.store, "transaction", failing_commit_tx), patch.object(
            pub_mod.Publication, "restore_on_failure", slow_restore
        ):
            def run_failing():
                with self.assertRaises(OSError):
                    self.service.synthesis("broken")

            t1 = threading.Thread(target=run_failing)
            t1.start()
            self.assertTrue(restore_entered.wait(2))
            t2 = threading.Thread(target=competing_write)
            t2.start()
            self.assertFalse(other_entered.wait(0.15))
            release_restore.set()
            t1.join(timeout=5)
            t2.join(timeout=5)
        self.assertTrue(other_entered.is_set())
        self.assertEqual(syn_path.read_text(encoding="utf-8"), "concurrent-winner")

        # Part B: restore itself fails -> backup file is preserved and recovery journal recorded
        real_replace = pub_mod.os.replace
        call_count = {"n": 0}

        def fail_on_restore(src, dst):
            call_count["n"] += 1
            if Path(src).name.startswith(".litagent_bak_"):
                raise OSError("disk full during restore")
            return real_replace(src, dst)

        with patch.object(pub_mod.os, "replace", side_effect=fail_on_restore):
            with self.assertRaises(OSError):
                with pub_mod.publication(self.store) as files:
                    files.text(syn_path, "corrupted")
                    raise RuntimeError("trigger restore")

        journal = self.store.root / ".litagent_recovery.json"
        self.assertTrue(journal.is_file())
        records = json.loads(journal.read_text(encoding="utf-8"))
        self.assertTrue(records)
        preserved_backup = Path(records[-1]["backup"])
        self.assertTrue(preserved_backup.is_file())
        self.assertEqual(preserved_backup.read_text(encoding="utf-8"), "concurrent-winner")

    def test_concurrent_parse_serializes_on_single_worker_thread(self):
        import threading
        import time
        from concurrent.futures import ThreadPoolExecutor

        paper = self.store.get_paper("seed")
        pdf = self.store.raw_dir / "seed.pdf"
        pdf.write_bytes(b"fixture")
        paper.local_pdf_path = str(pdf)
        self.store.upsert_paper(paper)

        guard = threading.Lock()
        state = {"active": 0, "max_active": 0, "threads": []}

        def tracked_parse(p, pdf_path, parsed, figures, **kw):
            with guard:
                state["active"] += 1
                state["max_active"] = max(state["max_active"], state["active"])
                state["threads"].append(threading.get_ident())
            try:
                time.sleep(0.08)
                md = parsed / f"{p.paper_id}.md"
                md.write_text("Parsed body", encoding="utf-8")
                return SimpleNamespace(md_path=str(md), page_count=2)
            finally:
                with guard:
                    state["active"] -= 1

        self.service.parse_fn = tracked_parse
        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(self.service.parse, "seed")
            f2 = pool.submit(self.service.parse, "seed")
            f1.result()
            f2.result()

        self.assertEqual(state["max_active"], 1)
        self.assertEqual(len(set(state["threads"])), 1)

    def test_wildcard_host_accepts_allowed_hosts_with_bearer(self):
        from email.message import Message

        cfg = BackendConfig(
            lib_dir=self.store.root,
            host="0.0.0.0",
            port=8765,
            auth_token="sec",
            allowed_hosts=("api.example.com", "192.168.1.50"),
        )
        router = Router(cfg)
        router.add("GET", "/api/health", lambda p, q, b: {"ok": True})

        for host, expected in [
            ("api.example.com:8765", 200),
            ("192.168.1.50:8765", 200),
            ("evil.example:8765", 400),
        ]:
            req = Message()
            req["Host"] = host
            req["Authorization"] = "Bearer sec"
            status, _, _ = router.dispatch("GET", "/api/health", request=req, port=8765)
            self.assertEqual(status, expected, host)

    def test_body_only_streams_bounded_chunks(self):
        md = self.store.parsed_dir / "seed.md"
        md.write_text("A" * 50000 + "\n## References Section (Extracted)\nRef", encoding="utf-8")
        paper = self.store.get_paper("seed")
        paper.parsed_md_path = str(md)
        self.store.upsert_paper(paper)

        real_open = Path.open
        bytes_read = {"total": 0}

        class CountingStream:
            def __init__(self, inner):
                self._inner = inner

            def read(self, size=-1):
                chunk = self._inner.read(size)
                bytes_read["total"] += len(chunk)
                return chunk

            def __enter__(self):
                self._inner.__enter__()
                return self

            def __exit__(self, *args):
                return self._inner.__exit__(*args)

        def wrapped_open(path_self, *args, **kwargs):
            return CountingStream(real_open(path_self, *args, **kwargs))

        with patch.object(Path, "open", wrapped_open):
            out = self.service.parsed("seed", body_only=True, max_chars=25)["content"]
        self.assertEqual(out, "A" * 25)
        self.assertLess(bytes_read["total"], 1000)


