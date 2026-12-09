import base64
import json
import tempfile
import unittest
from contextlib import closing
from http.client import HTTPConnection
from io import BytesIO
from threading import Thread
from unittest.mock import patch
from xml.etree import ElementTree
from zipfile import ZipFile, ZIP_DEFLATED

from docx import Document
from litagent.backend import BackendConfig, LitAgentService, create_server
from litagent.models import Paper
from litagent.storage import LibraryStore
from litagent.zotero.client import ZoteroClient


class CitationHttpTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        store = LibraryStore(directory.name)
        for key in ("a", "b", "c"):
            store.upsert_paper(Paper(key, "Paper " + key, status="read"))
        self.store = store
        client = ZoteroClient()
        # Exercise real store fallback, filtering and RDF generation without a socket probe.
        self.enter_patch(patch.object(client, "status", return_value={}))
        self.enter_patch(patch.object(client, "_fetch_api_records", side_effect=OSError("offline")))
        service = LitAgentService(store, zotero_client=client)
        self.cap = 100000
        config = BackendConfig(lib_dir=directory.name, port=0, max_body_bytes=self.cap, auth_token="test")
        self.server = create_server(config, service)
        thread = Thread(target=self.server.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def enter_patch(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def request(self, method, path, obj=None, expected=200, auth=True):
        body = json.dumps(obj).encode() if obj is not None else None
        headers = {"Authorization": "Bearer test"} if auth else {}
        with closing(HTTPConnection(*self.server.server_address, timeout=5)) as conn:
            conn.request(method, "/api/" + path, body=body, headers=headers)
            response = conn.getresponse()
            payload = json.loads(response.read().decode("utf-8"))
            self.assertEqual(response.status, expected, str(payload)[:200])
            self.assertEqual(payload["ok"], expected == 200)
            return payload["data" if expected == 200 else "error"]

    @staticmethod
    def document():
        doc = Document()
        doc.add_paragraph("First. Middle. Last [[cite:c]].")
        stream = BytesIO()
        doc.save(stream)
        return base64.b64encode(stream.getvalue()).decode()

    def test_zotero(self):
        self.request("GET", "zotero/status", expected=401, auth=False)
        status = self.request("GET", "zotero/status")
        self.assertEqual(len(status), 5)
        rdf = self.request("GET", "zotero/rdf")
        ElementTree.fromstring(rdf["content"])
        self.assertIn("Paper a", rdf["content"])
        sync = self.request("POST", "zotero/sync", {"mode": "rdf", "statuses": ["read"]})
        self.assertEqual(sync, {"total_selected": 3, "channel": "rdf_only", "rdf_filename": rdf["filename"]})
        result = self.request("GET", "zotero/query?q=Paper&limit=1")
        self.assertEqual((result["matched"], result["total_in_source"]), (1, 3))

    def test_word_round_trip(self):
        fmt = self.request("POST", "citations/format", {"keys": ["b", "absent"], "style": "ieee"})
        self.assertEqual(fmt["missing_keys"], ["absent"])
        encoded = self.document()
        steps = [("render", {}, ["c"]), ("insert", {"after": "Middle", "keys": ["b"]}, ["b", "c"]),
                 ("insert", {"after": "First", "keys": ["a"]}, ["a", "b", "c"])]
        for action, options, order in steps:
            style = "gbt7714" if action == "render" else "ieee"
            result = self.request("POST", "citations/" + action,
                                  {"docx_base64": encoded, "style": style, **options})
            encoded = result["docx_base64"]
            doc = Document(BytesIO(base64.b64decode(encoded, validate=True)))
            self.assertEqual(result["citation_count"], len(order))
            self.assertEqual([r["key"] for r in result["references"]], order)
            superscripts = doc.paragraphs[0]._p.xpath('./w:r[w:rPr/w:vertAlign[@w:val="superscript"]]/w:t')
            self.assertEqual([el.text for el in superscripts], [f"[{i+1}]" for i in range(len(order))])
            self.assertEqual(doc.paragraphs[1].text, "參考文獻")
            self.assertEqual([p.text for p in doc.paragraphs[2:]], [r["formatted"] for r in result["references"]])
            self.assertIn("[J]" if style == "gbt7714" else '"Paper', doc.paragraphs[2].text)

    def test_error_contract(self):
        encoded = self.document()
        stream = BytesIO()
        with ZipFile(stream, "w") as archive:
            archive.writestr("ordinary.txt", "not a Word package")
        invalid = base64.b64encode(stream.getvalue()).decode()
        cases = [
            ("GET", "zotero/query?limit=0", None, 400),
            ("POST", "zotero/sync", {"statuses": ["bad"]}, 400),
            ("GET", "citations/render", None, 405),
            ("POST", "citations/format", {"keys": ["missing"]}, 404),
            ("POST", "citations/format", {"keys": ["a"], "style": "other"}, 400),
            ("POST", "citations/render", {"docx_base64": "not base64"}, 400),
            ("POST", "citations/render", {"docx_base64": "UEsDBA=="}, 400),
            ("POST", "citations/render", {"docx_base64": invalid}, 400),
            ("POST", "citations/insert", {"docx_base64": invalid, "after": "x", "keys": ["a"]}, 400),
            ("POST", "citations/insert", {"docx_base64": encoded, "after": "x", "keys": ["missing"]}, 404),
            ("POST", "citations/render", {"docx_base64": "x" * self.cap}, 413),
        ]
        for method, path, obj, code in cases:
            with self.subTest(path=path, code=code):
                error = self.request(method, path, obj, code)
                self.assertEqual(set(error), {"code", "message", "details"})
        error = self.request("POST", "citations/insert", {"docx_base64": encoded, "after": "x", "keys": ["a"]}, 400)
        self.assertEqual(error["message"], "Anchor text not found in document")

    def test_long_manifest_round_trip(self):
        doc = Document()
        doc.add_paragraph(" ".join(["[[cite:a]]"] * 25))
        stream = BytesIO()
        doc.save(stream)
        encoded = base64.b64encode(stream.getvalue()).decode()
        for _ in range(2):
            result = self.request("POST", "citations/render", {"docx_base64": encoded})
            encoded = result["docx_base64"]
            rendered = Document(BytesIO(base64.b64decode(encoded)))
            self.assertEqual(rendered.paragraphs[0].text, " ".join(["[1]"] * 25))
            self.assertEqual(result["citation_count"], 1)

    @staticmethod
    def encode(doc):
        stream = BytesIO()
        doc.save(stream)
        return base64.b64encode(stream.getvalue()).decode()

    def test_document_order_boundaries_and_structured_keys(self):
        self.store.upsert_paper(Paper("x,y", "Unique managed title", status="read"))
        doc = Document()
        cell = doc.add_table(rows=1, cols=2)
        merged = cell.cell(0, 0).merge(cell.cell(0, 1))
        merged.add_table(rows=1, cols=1).cell(0, 0).text = "[[cite:b]]"
        p = doc.add_paragraph()
        p.add_run("An").bold = True
        p.add_run("chor").italic = True
        p.add_run("\tAnchor\n[[ci")
        p.add_run("te:a]]").bold = True
        doc.add_heading("References")
        doc.add_paragraph("User reference")
        def call(action, doc, **kwargs):
            result = self.request("POST", "citations/" + action,
                                  {"docx_base64": self.encode(doc), **kwargs})
            return result, Document(BytesIO(base64.b64decode(result["docx_base64"])))
        _, doc = call("render", doc)
        result, doc = call("insert", doc, after="Anchor", keys=["x,y", "pending"])
        self.assertEqual([r["key"] for r in result["references"]], ["b", "x,y", "a"])
        self.assertEqual(result["missing_keys"], ["pending"])
        doc.add_paragraph("Appendix")
        result, doc = call("render", doc)
        self.assertEqual(result["missing_keys"], ["pending"])
        p = doc.paragraphs[0]
        self.assertEqual(p.text, "Anchor[2]\tAnchor\n[3]")
        self.assertTrue(next(r for r in p.runs if r.text == "An").bold)
        self.assertTrue(next(r for r in p.runs if r.text == "chor").italic)
        self.assertEqual([r.text for r in p.runs if r.font.superscript], ["[2]", "[3]"])
        self.assertEqual([p.text for p in doc.paragraphs[1:3]], ["References", "User reference"])
        self.assertEqual(doc.paragraphs[-1].text, "Appendix")
        self.request("POST", "citations/insert", {"docx_base64": self.encode(doc),
                     "after": "Unique managed title", "keys": ["a"]}, 400)
        self.store.upsert_paper(Paper("pending", "Now available", status="read"))
        result, _ = call("render", doc)
        self.assertEqual(result["missing_keys"], [])
        self.assertIn("pending", [r["key"] for r in result["references"]])

    def test_docx_validation_precedence_io_and_limits(self):
        def insert(data, code):
            return self.request("POST", "citations/insert", {"docx_base64": base64.b64encode(data).decode(),
                                "after": "First", "keys": ["missing"]}, code)
        insert(b"PK\x03\x04invalid", 400)
        stream = BytesIO()
        with ZipFile(stream, "w", ZIP_DEFLATED) as archive:
            archive.writestr("large", bytes(64 * 1024 * 1024 + 1))
        insert(stream.getvalue(), 413)
        stream = BytesIO()
        with ZipFile(BytesIO(base64.b64decode(self.document()))) as original, ZipFile(stream, "w", ZIP_DEFLATED) as out:
            for name in original.namelist():
                out.writestr(name, b"<unexpected/>" if name == "word/document.xml" else original.read(name))
        insert(stream.getvalue(), 400)
        with patch("litagent.backend.services_cite.Path.write_bytes", side_effect=OSError("secret path")):
            error = self.request("POST", "citations/render", {"docx_base64": self.document()}, 500)
            self.assertNotIn("secret", str(error))
        doc = Document()
        doc.add_paragraph("[[cite:a]]" * 1001)
        self.request("POST", "citations/render", {"docx_base64": self.encode(doc)}, 400)

    def check_bad_rdf(self):
        self.request("GET", "zotero/rdf", expected=400)
        self.request("POST", "zotero/sync", {"mode": "rdf"}, 400)

    def test_rdf_directory(self):
        (self.store.root / "zotero_export.rdf").mkdir()
        self.check_bad_rdf()

    def test_rdf_link(self):
        target = self.store.root / "zotero_export.rdf"
        try:
            target.symlink_to(self.store.root / "library.db")
        except OSError:
            # Windows without symlink privilege: exercise a real directory junction.
            import subprocess
            subprocess.run(["cmd", "/c", "mklink", "/J", str(target), str(self.store.root / "papers")],
                           check=True, capture_output=True)
        self.check_bad_rdf()

    def test_legacy_start_marker(self):
        from docx.oxml.ns import qn
        from docx.shared import Pt
        doc = Document()
        doc.add_paragraph("[[cite:a]]")
        def render(doc):
            result = self.request("POST", "citations/render", {"docx_base64": self.encode(doc)})
            return Document(BytesIO(base64.b64decode(result["docx_base64"])))
        doc = render(doc)
        heading, entry = doc.paragraphs[1:]
        heading._p.xpath("./w:bookmarkStart")[0].set(qn("w:name"), "_litcite_refs_start")
        end = entry._p.xpath("./w:bookmarkEnd")[0]
        heading._p.append(end)
        # Even when the appendix shares the exact next number AND 21pt hanging indent, manifest bounds preserve it.
        appendix = doc.add_paragraph("[2] User appendix")
        appendix.paragraph_format.left_indent = Pt(21)
        appendix.paragraph_format.first_line_indent = Pt(-21)
        doc = render(doc)
        self.assertEqual(len(doc.paragraphs), 4)
        self.assertEqual(doc.paragraphs[-1].text, "[2] User appendix")

    def test_atomic_citation_hyperlink_order_and_missing_rel_target(self):
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        # 1. Existing citation bookmark is atomic: anchor ending inside "[1]" returns 400; boundary succeeds.
        # Also include an unwrapped <w:sdt> body child (common in real MS Word theses) to verify no XPath ns crash.
        doc = Document()
        doc.element.body.append(OxmlElement("w:sdt"))
        doc.add_paragraph("First [[cite:a]] end.")
        rendered = self.request("POST", "citations/render", {"docx_base64": self.encode(doc)})
        err = self.request(
            "POST",
            "citations/insert",
            {"docx_base64": rendered["docx_base64"], "after": "First [", "keys": ["b"]},
            expected=400,
        )
        self.assertIn("existing citation", err["message"])
        boundary = self.request(
            "POST",
            "citations/insert",
            {"docx_base64": rendered["docx_base64"], "after": "First [1]", "keys": ["b"]},
            expected=200,
        )
        bdoc = Document(BytesIO(base64.b64decode(boundary["docx_base64"])))
        self.assertEqual(bdoc.paragraphs[0].text, "First [1][2] end.")

        # 2. Hyperlink visible text prevents false "prepost" match across hyperlink; boundary after hyperlink works.
        hdoc = Document()
        p1 = hdoc.add_paragraph()
        p1.add_run("pre")
        hyperlink = OxmlElement("w:hyperlink")
        hrun = OxmlElement("w:r")
        ht = OxmlElement("w:t")
        ht.text = "LINK"
        hrun.append(ht)
        hyperlink.append(hrun)
        p1._p.append(hyperlink)
        p1.add_run("post")
        hdoc.add_paragraph("prepost")
        res = self.request(
            "POST",
            "citations/insert",
            {"docx_base64": self.encode(hdoc), "after": "prepost", "keys": ["a"]},
            expected=200,
        )
        out_doc = Document(BytesIO(base64.b64decode(res["docx_base64"])))
        self.assertEqual("".join(t.text or "" for t in out_doc.paragraphs[0]._p.xpath(".//w:t")), "preLINKpost")
        self.assertEqual(out_doc.paragraphs[1].text, "prepost[1]")
        # Splitting inside hyperlink returns 400; exact hyperlink end boundary succeeds.
        self.request(
            "POST",
            "citations/insert",
            {"docx_base64": self.encode(hdoc), "after": "preLI", "keys": ["a"]},
            expected=400,
        )
        res_link_end = self.request(
            "POST",
            "citations/insert",
            {"docx_base64": self.encode(hdoc), "after": "preLINK", "keys": ["a"]},
            expected=200,
        )
        out_link = Document(BytesIO(base64.b64decode(res_link_end["docx_base64"])))
        self.assertEqual("".join(t.text or "" for t in out_link.paragraphs[0]._p.xpath(".//w:t")), "preLINK[1]post")

        # 3. Malformed .rels missing Target attribute triggers TypeError in python-docx -> must map to 400.
        bad_stream = BytesIO()
        with ZipFile(BytesIO(base64.b64decode(self.document()))) as original, ZipFile(bad_stream, "w", ZIP_DEFLATED) as out:
            for name in original.namelist():
                if name == "_rels/.rels":
                    out.writestr(
                        name,
                        b'<?xml version="1.0" encoding="UTF-8"?>'
                        b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                        b'<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"/>'
                        b"</Relationships>",
                    )
                else:
                    out.writestr(name, original.read(name))
        bad_b64 = base64.b64encode(bad_stream.getvalue()).decode()
        self.request("POST", "citations/render", {"docx_base64": bad_b64}, expected=400)
        self.request(
            "POST",
            "citations/insert",
            {"docx_base64": bad_b64, "after": "First", "keys": ["a"]},
            expected=400,
        )
