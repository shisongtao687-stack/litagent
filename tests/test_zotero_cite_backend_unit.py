import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from io import BytesIO
import json

from docx import Document
from litagent.models import Paper
from litagent.zotero.client import ZoteroClient, ZoteroConfig

from litagent.backend import CitationBackendService, ZoteroBackendService
from litagent.backend import schemas_zotero_cite as schemas
from litagent.backend.errors import BadRequestError, InternalServerError, NotFoundError
from litagent.storage import LibraryStore
from litagent.zotero.client import ZoteroRecord


class SchemaTests(unittest.TestCase):
    def test_defaults_and_limits(self):
        self.assertEqual(schemas.zotero_sync({}), {"mode": "auto", "statuses": None})
        self.assertEqual(schemas.zotero_query_params({})["limit"], 20)
        self.assertEqual(schemas.zotero_query_params({"tech": "Ti", "limit": "10000"}),
                         {"technology": "Ti", "limit": 10000})
        doc = b"PK\x03\x04"
        obj = {"docx_base64": base64.b64encode(doc).decode()}
        self.assertEqual(schemas.citation_render(obj), {"docx_bytes": doc, "style": "gbt7714", "heading": "參考文獻"})
        self.assertEqual(schemas.citation_insert({**obj, "after": "x", "keys": [" y "]})["keys"], ["y"])

    def test_rejections(self):
        cases = [
            (schemas.zotero_sync, [{"mode": "push"}, {"statuses": []}, {"statuses": ["read", "read"]},
                                  {"statuses": ["unknown"]}, {"statuses": [1]}]),
            (schemas.zotero_query_params, [{"limit": "0"}, {"limit": "10001"}, {"limit": "all"}, {"foo": ""}]),
            (schemas.citation_format, [{}, {"keys": [" "]}, {"keys": ["k"] * 101}, {"keys": ["k"], "style": "APA"}]),
            (schemas.citation_render, [{"docx_base64": "!!!"}, {"docx_base64": "YWJj"},
                                       {"docx_base64": "UEsDBA==", "heading": "x" * 121}]),
            (schemas.citation_insert, [{"after": "x", "keys": ["k"] * 51, "docx_base64": "UEsDBA=="},
                                       {"after": " "}, {"after": "x" * 501}]),
        ]
        for validate, requests in cases:
            for req in requests:
                with self.subTest(validate=validate.__name__, req=req), self.assertRaises(BadRequestError):
                    validate(req)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = LibraryStore(directory.name)
        self.client = Mock()
        self.zotero = ZoteroBackendService(self.store, self.client)
        self.cite = CitationBackendService(self.store, self.client)

    def test_sanitized_publication_and_failure(self):
        secret = "https://invalid.test/token=private"
        self.client.status.return_value = {"local_connector_reachable": True, "local_api_hint": secret, "url": secret}
        self.assertNotIn(secret, str(self.zotero.status()))

        def sync(store, *, rdf_out, mode, statuses):
            self.assertEqual(mode, "local")
            self.assertEqual(statuses, ["read"])
            self.assertNotEqual(Path(rdf_out), store.root / self.zotero.filename)
            Path(rdf_out).write_text("<rdf/>")
            return {"channel": "rdf_only", "total_selected": 1, "local_connector_error": secret, "hint": secret}

        self.client.sync_library.side_effect = sync
        result = self.zotero.sync("local", ["read"])
        self.assertNotIn(secret, str(result))
        self.assertEqual(result["rdf_filename"], "zotero_export.rdf")
        self.client.sync_library.side_effect = OSError(secret)
        with self.assertRaisesRegex(InternalServerError, "^Zotero sync failed$"):
            self.zotero.sync()
        self.assertEqual(self.zotero.export_rdf()["content"], "<rdf/>")

    def test_format_partial_and_missing(self):
        record = ZoteroRecord("a", "a", "Material")
        self.client.resolve_key.side_effect = lambda key, fallback_store: record if key == "a" else None
        result = self.cite.format_entries(["absent", "a", "a"])
        self.assertEqual(result["inline"], "[1]")
        self.assertEqual(result["missing_keys"], ["absent"])
        self.assertEqual(result["references"][0]["title"], "Material")
        self.client.resolve_key.assert_called_with("a", fallback_store=self.store)
        with self.assertRaises(NotFoundError):
            self.cite.format_entries(["absent"])

    def test_paged_snapshot_and_web_retry(self):
        client = ZoteroClient(ZoteroConfig(user_id="offline"))
        cite = CitationBackendService(self.store, client)
        items = [{"key": str(i), "data": {"itemType": "book", "title": "Book " + str(i)}}
                 for i in range(101)]
        def get(url, params, **kwargs):
            start = params["start"]
            return [] if url.endswith("/collections") else items[start:start + params["limit"]]
        doc = Document()
        doc.add_paragraph("anchor")
        stream = BytesIO()
        doc.save(stream)
        with patch("litagent.zotero.client.get_json", side_effect=get) as pages:
            self.assertEqual(client.query(q="Book 100")["total_in_source"], 101)
            result = cite.format_entries(["0", "Book 100", "unknown"])
            self.assertEqual(result["references"][1]["title"], "Book 100")
            self.assertEqual(pages.call_count, 6)
            self.assertEqual(cite.insert_docx(stream.getvalue(), "anchor", ["Book 100"])["citation_count"], 1)

            entered, release = Event(), Event()
            parents, notes = [], []
            def post(url, data, **kwargs):
                obj, = json.loads(data)
                if obj["itemType"] == "note":
                    if obj["parentItem"] == "new" and not entered.is_set():
                        entered.set()
                        if not release.wait(3):
                            raise AssertionError("retry timed out")
                        raise OSError("offline write failed")
                    notes.append(obj["parentItem"])
                    key = "note" + str(len(notes))
                else:
                    parents.append(obj)
                    key = "new"
                items.append({"key": key, "data": obj})
                return json.dumps({"successful": {"0": {"key": key}}}).encode(), {}
            with patch.object(client, "_ensure_web_collections", return_value={}), patch(
                    "litagent.zotero.client.request_bytes", side_effect=post), ThreadPoolExecutor(2) as pool:
                pairs = [(Paper("new", "New"), None), (Paper("100", "Book 100"), None)]
                first = pool.submit(client._sync_web_api, pairs, "topic")
                self.assertTrue(entered.wait(3))
                retry = pool.submit(client._sync_web_api, pairs, "topic")
                release.set()
                with self.assertRaises(OSError):
                    first.result()
                self.assertEqual(retry.result()["skipped_existing"], 2)
                client._sync_web_api(pairs, "topic")
                self.assertEqual(len(parents), 1)
                self.assertCountEqual(notes, ["100", "new"])

    def test_web_write_token_lost_response_and_failed_collection(self):
        client = ZoteroClient(ZoteroConfig(user_id="offline", api_key="secret-key"))
        # 1. Parent collection HTTP 200 with failed payload must abort instead of creating top-level child.
        posted_collections = []

        def post_col_fail(url, data, **kwargs):
            posted_collections.append((json.loads(data), kwargs))
            self.assertEqual(kwargs.get("retries"), 0)
            self.assertEqual(len(kwargs["headers"]["Zotero-Write-Token"]), 32)
            return json.dumps({"successful": {}, "failed": {"0": {"code": 400, "message": "denied"}}}).encode(), {}

        with patch("litagent.zotero.client.get_json", return_value=[]), patch(
            "litagent.zotero.client.request_bytes", side_effect=post_col_fail
        ):
            with self.assertRaises(RuntimeError):
                client._ensure_web_collections([["ParentDomain", "ChildProblem"]])
        self.assertEqual(len(posted_collections), 1)

        # 2. Lost response after remote item creation reconciles via read-back without duplicate POST.
        remote_items = []
        item_posts = []

        def get_items(url, params, **kwargs):
            if url.endswith("/collections"):
                return []
            start = params["start"]
            return remote_items[start:start + params["limit"]]

        def post_lost_response(url, data, **kwargs):
            self.assertEqual(kwargs.get("retries"), 0)
            self.assertEqual(len(kwargs["headers"]["Zotero-Write-Token"]), 32)
            obj, = json.loads(data)
            if obj["itemType"] == "note":
                remote_items.append({"key": "N1", "data": obj})
                return json.dumps({"successful": {"0": {"key": "N1"}}}).encode(), {}
            item_posts.append(obj)
            # Remote server committed the item, then network dropped before response reached client.
            remote_items.append({"key": "P1", "data": obj})
            raise OSError("connection reset after commit")

        with patch.object(client, "_ensure_web_collections", return_value={}), patch(
            "litagent.zotero.client.get_json", side_effect=get_items
        ), patch("litagent.zotero.client.request_bytes", side_effect=post_lost_response):
            summary = client._sync_web_api([(Paper("p1", "Recovered Paper"), None)], "AI")
        self.assertEqual(summary["created"], 1)
        self.assertEqual(len(item_posts), 1)
        self.assertTrue(any(it["data"].get("itemType") == "note" and it["data"].get("parentItem") == "P1" for it in remote_items))
