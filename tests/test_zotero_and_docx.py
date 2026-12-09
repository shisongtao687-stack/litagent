from __future__ import annotations

import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from docx import Document
from docx.oxml.ns import qn

from litagent.cli import main as cli_main
from litagent.docx_cite import (
    format_inline_numbers,
    format_reference,
    insert_citation_after,
    render_citations_docx,
)
from litagent.models import Paper, ReadingNote
from litagent.reader import save_note_and_markdown
from litagent.storage import LibraryStore
from litagent.zotero import (
    ZoteroClient,
    ZoteroConfig,
    ZoteroRecord,
    build_zotero_tags,
    collection_path,
    export_zotero_rdf,
    paper_to_zotero_item,
)


class ZoteroAndDocxTests(unittest.TestCase):
    def _build_fixture_library(self, root: Path) -> LibraryStore:
        store = LibraryStore(root)
        store.set_meta("topic", "AI for Science")

        p1 = Paper(
            paper_id="schmidgall2025_29ee65",
            title="Agent Laboratory: Using LLM Agents as Research Assistants",
            authors=["Samuel Schmidgall", "Yusheng Su", "Ze Wang", "Ximeng Sun"],
            year=2025,
            venue="arXiv",
            doi="10.48550/arxiv.2501.04227",
            arxiv_id="2501.04227",
            url="https://arxiv.org/abs/2501.04227",
            status="read",
        )
        p2 = Paper(
            paper_id="kalbani2026_53f884",
            title="Can Large Language Models Review the Scientific Literature? A Test Against a 102-Article Benchmark",
            authors=["Abdullah Al Kalbani", "David M. Schultz"],
            year=2026,
            venue="arXiv:cs.AI",
            arxiv_id="2611.05459",
            url="https://arxiv.org/abs/2611.05459",
            status="read",
        )
        p3 = Paper(
            paper_id="zhu2025_ee9fb2",
            title="SafeScientist: Toward Risk-Aware Scientific Discoveries by LLM Agents",
            authors=["Kunlun Zhu", "Jiaxun Zhang", "Ziheng Qi"],
            year=2025,
            venue="arXiv",
            doi="10.48550/arxiv.2505.23559",
            arxiv_id="2505.23559",
            url="https://arxiv.org/abs/2505.23559",
            status="read",
        )
        for p in (p1, p2, p3):
            store.upsert_paper(p)

        save_note_and_markdown(
            p1,
            ReadingNote(
                paper_id=p1.paper_id,
                tldr="End-to-end ML research assistant reducing cost by 84%.",
                domain="AI for Science",
                problem="Autonomous Research Automation",
                technology=["LLM Agents", "o1-preview"],
                method=["Multi-Agent Pipeline", "mle-solver"],
                key_findings=["Reduces research cost by 84% [p.1]."],
                tags=["agent-lab"],
                rating=5,
            ),
            store,
        )
        save_note_and_markdown(
            p2,
            ReadingNote(
                paper_id=p2.paper_id,
                tldr="Evaluates 6 AI tools against a 102-article benchmark.",
                domain="AI for Science",
                problem="Literature Review Reliability",
                technology=["Coding Agents", "NotebookLM"],
                method=["Closed-Corpus Benchmark", "Quotation Audit"],
                key_findings=["Library login raised Codex recall from 42 to 82 [p.10]."],
                tags=["benchmark"],
                rating=5,
            ),
            store,
        )
        save_note_and_markdown(
            p3,
            ReadingNote(
                paper_id=p3.paper_id,
                tldr="Four-layer safety framework for AI scientists.",
                domain="AI Safety",
                problem="Scientific Agent Safety",
                technology=["LLaMA-Guard-3", "LLM Agents"],
                method=["Multi-Layer Defense", "Tool-Use Monitor"],
                key_findings=["Improves safety score by 35% [p.1]."],
                tags=["safety"],
                rating=4,
            ),
            store,
        )
        return store

    def test_four_dimensional_taxonomy_and_rdf_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = self._build_fixture_library(root)
            papers = store.list_papers()
            notes = store.list_notes()

            p1 = store.get_paper("schmidgall2025_29ee65")
            n1 = notes["schmidgall2025_29ee65"]
            self.assertEqual(collection_path(p1, n1), ["AI for Science", "Autonomous Research Automation"])
            tags = build_zotero_tags(p1, n1)
            self.assertIn("domain:AI for Science", tags)
            self.assertIn("problem:Autonomous Research Automation", tags)
            self.assertIn("tech:LLM Agents", tags)
            self.assertIn("method:mle-solver", tags)

            item = paper_to_zotero_item(p1, n1, collection_keys=["COL1"])
            self.assertIn("Citation Key: schmidgall2025_29ee65", item["extra"])
            self.assertEqual(item["collections"], ["COL1"])

            rdf_path = export_zotero_rdf([(p, notes.get(p.paper_id)) for p in papers], root / "export.rdf")
            self.assertTrue(rdf_path.is_file())
            tree = ET.parse(rdf_path)
            xml_text = rdf_path.read_text(encoding="utf-8")
            self.assertIn("domain:AI for Science", xml_text)
            self.assertIn("problem:Literature Review Reliability", xml_text)
            self.assertIn("tech:LLaMA-Guard-3", xml_text)
            self.assertIn("method:Multi-Layer Defense", xml_text)
            self.assertIsNotNone(tree.getroot())

    def test_zotero_query_and_local_connector_sync_offline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = self._build_fixture_library(root)
            client = ZoteroClient(ZoteroConfig(local_url="http://127.0.0.1:29999", api_key="", user_id=""))

            # Fallback query against local LibraryStore when Zotero is offline
            res = client.query(domain="AI for Science", method="Benchmark", fallback_store=store)
            self.assertEqual(res["source"], "local_library")
            self.assertEqual(res["matched"], 1)
            self.assertEqual(res["items"][0]["citation_key"], "kalbani2026_53f884")

            # Query via mocked Zotero Local API
            fake_cols = [{"data": {"key": "C1", "name": "AI Safety"}}]
            fake_items = [
                {
                    "key": "ZITEM01",
                    "data": {
                        "key": "ZITEM01",
                        "itemType": "journalArticle",
                        "title": "SafeScientist: Toward Risk-Aware Scientific Discoveries by LLM Agents",
                        "creators": [{"creatorType": "author", "firstName": "Kunlun", "lastName": "Zhu"}],
                        "date": "2025",
                        "publicationTitle": "arXiv",
                        "DOI": "10.48550/arxiv.2505.23559",
                        "extra": "Citation Key: zhu2025_ee9fb2\nDomain: AI Safety\nProblem: Scientific Agent Safety",
                        "tags": [{"tag": "tech:LLaMA-Guard-3"}, {"tag": "method:Tool-Use Monitor"}],
                        "collections": ["C1"],
                    },
                },
                {
                    "key": "ZNOTE01",
                    "data": {"key": "ZNOTE01", "itemType": "note", "parentItem": "ZITEM01", "note": "<p>Improves safety by 35% [p.1]</p>"},
                },
            ]

            def fake_get_json(url, **kw):
                return fake_cols if url.endswith("/collections") else fake_items

            with patch("litagent.zotero.client.get_json", side_effect=fake_get_json):
                qres = client.query(technology="LLaMA-Guard", fallback_store=store)
            self.assertEqual(qres["source"], "zotero_local")
            self.assertEqual(qres["matched"], 1)
            self.assertEqual(qres["items"][0]["key"], "ZITEM01")
            self.assertIn("35%", qres["items"][0]["notes_text"])

            # Local connector push mock
            with patch.object(client, "status", return_value={"local_connector_reachable": True}), patch(
                "litagent.zotero.client.request_bytes", return_value=(b"{}", {})
            ) as req:
                sres = client.sync_library(store, mode="local")
            self.assertEqual(sres["channel"], "zotero_local_connector")
            self.assertEqual(sres["pushed"], 3)
            self.assertTrue(Path(sres["rdf_path"]).is_file())
            sent = json.loads(req.call_args.kwargs["data"].decode("utf-8"))
            self.assertEqual(len(sent["items"]), 3)

    def test_citation_formatting_and_ranges(self) -> None:
        self.assertEqual(format_inline_numbers([1]), "[1]")
        self.assertEqual(format_inline_numbers([2, 1]), "[1,2]")
        self.assertEqual(format_inline_numbers([1, 2, 3]), "[1-3]")
        self.assertEqual(format_inline_numbers([1, 3, 4, 5, 8]), "[1,3-5,8]")

        rec = ZoteroRecord(
            key="K1",
            citation_key="schmidgall2025_29ee65",
            title="Agent Laboratory: Using LLM Agents as Research Assistants",
            authors=["Samuel Schmidgall", "Yusheng Su", "Ze Wang", "Ximeng Sun"],
            year=2025,
            venue="arXiv",
            doi="10.48550/arxiv.2501.04227",
        )
        gbt = format_reference(1, rec, style="gbt7714")
        self.assertIn("[1] SCHMIDGALL S, SU Y, WANG Z, et al.", gbt)
        self.assertIn("[J]. arXiv, 2025. DOI: 10.48550/arxiv.2501.04227.", gbt)

        ieee = format_reference(1, rec, style="ieee")
        self.assertIn('[1] S. Schmidgall, Y. Su, Z. Wang, et al., "Agent Laboratory: Using LLM Agents as Research Assistants,"', ieee)

    def test_word_docx_render_and_incremental_insert_renumbering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = self._build_fixture_library(root)
            client = ZoteroClient(ZoteroConfig(local_url="http://127.0.0.1:29999"))
            resolver = lambda k: client.resolve_key(k, fallback_store=store)

            # 1. Test `render_citations_docx` with placeholders
            draft = root / "draft.docx"
            doc = Document()
            doc.add_heading("自主科研代理綜述草稿", level=1)
            doc.add_paragraph("近年研究顯示 AI 代理能大幅降低實驗成本[[cite:schmidgall2025_29ee65]]。")
            doc.add_paragraph("但文獻查全率與安全性仍須重視[[cite:kalbani2026_53f884,zhu2025_ee9fb2]]。")
            doc.save(draft)

            out = root / "rendered.docx"
            res = render_citations_docx(draft, out, resolver, style="gbt7714", heading="參考文獻")
            self.assertEqual(res.citation_count, 3)
            self.assertEqual(res.missing_keys, [])

            rendered_doc = Document(out)
            texts = [p.text for p in rendered_doc.paragraphs]
            self.assertIn("近年研究顯示 AI 代理能大幅降低實驗成本[1]。", texts)
            self.assertIn("但文獻查全率與安全性仍須重視[2,3]。", texts)
            self.assertIn("參考文獻", texts)
            self.assertTrue(any(t.startswith("[1] SCHMIDGALL S") for t in texts))
            self.assertTrue(any(t.startswith("[2] KALBANI AA") for t in texts))
            self.assertTrue(any(t.startswith("[3] ZHU K") for t in texts))

            # Verify genuine Word superscript XML exists on [1] and [2,3]
            sup_texts = []
            for p in rendered_doc.paragraphs:
                for r in p._p.findall(qn("w:r")):
                    rPr = r.find(qn("w:rPr"))
                    if rPr is not None:
                        va = rPr.find(qn("w:vertAlign"))
                        if va is not None and va.get(qn("w:val")) == "superscript":
                            sup_texts.append("".join(t.text or "" for t in r.iter(qn("w:t"))))
            self.assertEqual(sup_texts, ["[1]", "[2,3]"])

            # 2. Test incremental `insert_citation_after` inserting an EARLIER citation and auto-renumbering!
            thesis = root / "thesis.docx"
            t_doc = Document()
            t_doc.add_paragraph("第一段討論安全防護機制的重要性。")
            t_doc.add_paragraph("第二段介紹端到端研究代理框架。")
            t_doc.save(thesis)

            # Insert on paragraph 2 first -> becomes [1]
            r1 = insert_citation_after(thesis, "端到端研究代理框架", ["schmidgall2025_29ee65"], resolver)
            self.assertEqual(r1.citation_count, 1)
            self.assertEqual(Document(thesis).paragraphs[1].text, "第二段介紹端到端研究代理框架[1]。")

            # Now insert on paragraph 1 -> paragraph 1 becomes [1], paragraph 2 automatically renumbers to [2]!
            r2 = insert_citation_after(thesis, "安全防護機制的重要性", ["zhu2025_ee9fb2"], resolver)
            self.assertEqual(r2.citation_count, 2)
            updated = Document(thesis)
            self.assertEqual(updated.paragraphs[0].text, "第一段討論安全防護機制的重要性[1]。")
            self.assertEqual(updated.paragraphs[1].text, "第二段介紹端到端研究代理框架[2]。")
            ref_paras = [p.text for p in updated.paragraphs if p.text.startswith("[")]
            self.assertEqual(len(ref_paras), 2)
            self.assertTrue(ref_paras[0].startswith("[1] ZHU K"))
            self.assertTrue(ref_paras[1].startswith("[2] SCHMIDGALL S"))

            # Verify CLI `zotero query` and `cite render` exit 0
            rc = cli_main(["zotero", "query", "--lib", str(root), "--domain", "AI Safety", "--json"])
            self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
