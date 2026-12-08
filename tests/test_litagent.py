from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import pymupdf

from litagent.cli import main as cli_main
from litagent.models import Paper, ReadingNote, make_paper_id, normalize_arxiv_id, normalize_doi
from litagent.parser import ingest_local_pdf, parse_pdf_to_markdown
from litagent.reader import (
    export_library,
    extract_body_for_reading,
    extract_json_object,
    save_note_and_markdown,
    write_reading_packet,
)
from litagent.sources.aggregator import deduplicate_papers, score_paper
from litagent.sources.openalex import decode_abstract_inverted_index
from litagent.storage import LibraryStore


def _create_sample_pdf(path: Path) -> None:
    doc = pymupdf.open()
    page1 = doc.new_page()
    page1.insert_text(
        (72, 72),
        "Autonomous Literature Agents: A Grounded Benchmark\n\n"
        "Abstract\n"
        "We present a benchmark for evaluating autonomous literature agents.\n"
        "DOI: 10.1234/example.2025.001\n\n"
        "1. Introduction\n"
        "Scientific discovery requires accurate retrieval and reading.\n"
        "Figure 1: System architecture of the grounded reader.\n",
    )
    page2 = doc.new_page()
    page2.insert_text(
        (72, 72),
        "2. Experiments\n"
        "Our method achieves 92.4% citation precision across 120 papers.\n"
        "Table 1: Precision and recall comparison across baselines.\n\n"
        "References\n"
        "[1] Vaswani et al., Attention Is All You Need, 2017.\n",
    )
    doc.set_metadata({"title": "Autonomous Literature Agents: A Grounded Benchmark", "author": "Alice Smith; Bob Chen"})
    doc.save(path)
    doc.close()


class LitAgentTests(unittest.TestCase):
    def test_normalization_and_ids(self) -> None:
        self.assertEqual(normalize_doi("https://doi.org/10.1145/12345.6789."), "10.1145/12345.6789")
        self.assertEqual(normalize_arxiv_id("https://arxiv.org/abs/2401.12345v2"), "2401.12345")
        pid = make_paper_id("Test Paper", year=2025, authors=["Jane Doe"], doi="10.1000/xyz")
        self.assertTrue(pid.startswith("doe2025_"))

    def test_openalex_abstract_decoder(self) -> None:
        inv = {"We": [0], "propose": [1], "a": [2, 5], "fast": [3], "agent": [4], "system.": [6]}
        self.assertEqual(decode_abstract_inverted_index(inv), "We propose a fast agent a system.")

    def test_deduplication_and_scoring(self) -> None:
        p1 = Paper(
            paper_id="smith2024_111111",
            title="Grounded Literature Agents",
            authors=["Alice Smith"],
            year=2024,
            doi="10.1000/abc",
            citation_count=10,
            sources=["openalex"],
        )
        p2 = Paper(
            paper_id="smith2024_222222",
            title="Grounded Literature Agents!",
            authors=["Alice Smith", "Bob Lin"],
            year=2024,
            doi="https://doi.org/10.1000/abc",
            arxiv_id="2405.00001",
            pdf_url="https://arxiv.org/pdf/2405.00001.pdf",
            citation_count=42,
            abstract="Autonomous literature agents improve citation fidelity.",
            sources=["arxiv"],
        )
        deduped = deduplicate_papers([p1, p2])
        self.assertEqual(len(deduped), 1)
        merged = deduped[0]
        self.assertEqual(merged.citation_count, 42)
        self.assertEqual(merged.arxiv_id, "2405.00001")
        self.assertEqual(sorted(merged.sources), ["arxiv", "openalex"])
        self.assertGreater(score_paper(merged, "literature agents"), 4.0)

    def test_json_extractor(self) -> None:
        raw = 'Here is the result:\n```json\n{"tldr": "Good paper", "rating": 5}\n```'
        obj = extract_json_object(raw)
        self.assertEqual(obj["rating"], 5)

    def test_end_to_end_local_pdf_ingest_parse_note_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            pdf_file = tmp_path / "sample.pdf"
            _create_sample_pdf(pdf_file)

            lib_dir = tmp_path / "lib"
            store = LibraryStore(lib_dir)
            store.set_meta("topic", "Autonomous Literature Agents")

            paper = ingest_local_pdf(pdf_file, store, enrich=False)
            self.assertEqual(paper.status, "fetched")
            self.assertEqual(paper.doi, "10.1234/example.2025.001")
            self.assertEqual(paper.page_count, 2)

            parsed = parse_pdf_to_markdown(
                paper,
                paper.local_pdf_path,
                store.parsed_dir,
                store.figures_dir,
                render_figures=True,
            )
            self.assertEqual(parsed.page_count, 2)
            self.assertTrue(Path(parsed.md_path).exists())
            self.assertGreaterEqual(len(parsed.captions), 2)
            self.assertGreaterEqual(len(parsed.rendered_pages), 1)

            paper.parsed_md_path = parsed.md_path
            paper.status = "parsed"
            store.upsert_paper(paper)

            body = extract_body_for_reading(parsed.md_path)
            self.assertIn("## [Page 1]", body)
            self.assertNotIn("Attention Is All You Need", body)

            packet = write_reading_packet(paper, store, topic="Autonomous Literature Agents")
            self.assertTrue(packet.exists())
            self.assertIn('"key_findings"', packet.read_text(encoding="utf-8"))

            note = ReadingNote(
                paper_id=paper.paper_id,
                tldr="Introduces a grounded benchmark for literature agents.",
                research_problem="Evaluating citation precision of autonomous reading agents [p.1].",
                methodology="Multi-step grounded reader with page anchors [p.1].",
                datasets_or_setup="120 scientific papers [p.2].",
                key_findings=["Achieves 92.4% citation precision [p.2]."],
                limitations=["Small sample size of 120 papers [p.2]."],
                notable_quotes=["Our method achieves 92.4% citation precision across 120 papers. [p.2]"],
                tags=["literature-agent", "benchmark"],
                rating=5,
                reader_model="test-agent",
            )
            note_path = save_note_and_markdown(paper, note, store)
            self.assertTrue(note_path.exists())

            index_path, bib_path = export_library(store)
            self.assertIn("92.4%", note_path.read_text(encoding="utf-8"))
            self.assertIn(paper.paper_id, index_path.read_text(encoding="utf-8"))
            self.assertIn(f"@{ 'article' if paper.venue else 'misc' }{{{paper.bibtex_key()},", bib_path.read_text(encoding="utf-8"))

            # Verify CLI save-note & status roundtrip
            note_json_path = tmp_path / "note.json"
            note_json_path.write_text(json.dumps(note.to_dict()), encoding="utf-8")
            rc = cli_main(["save-note", paper.paper_id, "--lib", str(lib_dir), "--from-json", str(note_json_path)])
            self.assertEqual(rc, 0)
            rc2 = cli_main(["status", "--lib", str(lib_dir), "--json"])
            self.assertEqual(rc2, 0)

    def test_long_appendix_references_and_pipe_caption_split(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            pdf_file = tmp_path / "long_appendix.pdf"
            doc = pymupdf.open()
            p1 = doc.new_page()
            p1.insert_text((72, 72), "Title\nFigure 1 | Pipe style caption test\n1. Introduction\nMain content.")
            p2 = doc.new_page()
            p2.insert_text((72, 72), "2. Results\nKey finding: 99.1% accuracy.")
            p3 = doc.new_page()
            p3.insert_text((72, 72), "References      Vaswani et al., 2017.\n[1] Ref entry.")
            for i in range(4, 11):
                ap = doc.new_page()
                ap.insert_text((72, 72), f"Appendix Page {i}\nHuge prompt dump that should not bloat body.")
            doc.save(pdf_file)
            doc.close()

            paper = Paper(paper_id="long2025_abc123", title="Long Appendix Paper", year=2025)
            parsed = parse_pdf_to_markdown(paper, pdf_file, tmp_path / "parsed", tmp_path / "figs")
            self.assertEqual(len(parsed.captions), 1)
            body = extract_body_for_reading(parsed.md_path)
            self.assertIn("99.1% accuracy", body)
            self.assertNotIn("Huge prompt dump", body)


if __name__ == "__main__":
    unittest.main()
