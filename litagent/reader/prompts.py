from __future__ import annotations

import json
from typing import Any

from ..models import Paper, ReadingNote

NOTE_JSON_SCHEMA_HINT = """{
  "tldr": "1-2 sentence concise summary of the paper's core contribution",
  "domain": "Primary research domain (e.g. 'AI for Science', 'Power Electronics')",
  "problem": "Concise name of the core problem solved (used for Zotero sub-collection & problem: tag)",
  "technology": ["Key technology, model, or hardware platform 1", "Technology 2"],
  "method": ["Core method, algorithm, or evaluation technique 1", "Method 2"],
  "research_problem": "What specific problem or gap this paper addresses [p.N]",
  "methodology": "Core architecture, algorithm, theoretical setup, or experimental design [p.N]",
  "datasets_or_setup": "Datasets, benchmarks, hardware, baselines, or evaluation setup [p.N]",
  "key_findings": [
    "Concrete finding or quantitative result with exact numbers and page citation [p.N]"
  ],
  "limitations": [
    "Explicit limitation, assumption, or failure mode noted by authors or evident from setup [p.N]"
  ],
  "notable_quotes": [
    "Short verbatim quote or key definition worth citing [p.N]"
  ],
  "relevance_to_topic": "How this paper connects to the user's research topic",
  "tags": ["keyword1", "keyword2", "keyword3"],
  "rating": 4
}"""


def build_screening_prompt(topic: str, candidates: list[Paper], top_k: int) -> tuple[str, str]:
    system = (
        "You are a rigorous academic literature screener. "
        "Select the most relevant, high-impact, and complementary papers for the user's research topic. "
        "Prefer papers with full-text availability when relevance is comparable, but never discard a seminal paper solely for that. "
        "Return STRICT JSON only."
    )
    items = []
    for p in candidates:
        items.append(
            {
                "paper_id": p.paper_id,
                "title": p.title,
                "year": p.year,
                "venue": p.venue,
                "citations": p.citation_count,
                "has_pdf": bool(p.pdf_url or p.local_pdf_path),
                "abstract": (p.abstract or "")[:900],
            }
        )
    user = (
        f"Research Topic: {topic}\n"
        f"Select up to {top_k} best papers to shortlist for deep reading.\n\n"
        f"Candidates:\n{json.dumps(items, ensure_ascii=False, indent=2)}\n\n"
        "Respond with STRICT JSON in this exact shape:\n"
        '{\n'
        '  "shortlist": [\n'
        '    {"paper_id": "...", "score": 9.5, "reason": "Why it is essential"}\n'
        '  ],\n'
        '  "reject": [\n'
        '    {"paper_id": "...", "reason": "Why it is off-topic or redundant"}\n'
        '  ]\n'
        '}'
    )
    return system, user


def build_deep_read_prompt(
    paper: Paper,
    body_markdown: str,
    topic: str = "",
    language: str = "Traditional Chinese (keep technical terms, dataset names, and verbatim quotes in English)",
) -> tuple[str, str]:
    system = (
        "You are an expert academic researcher performing a grounded deep read of a scientific paper.\n"
        "CRITICAL ANTI-HALLUCINATION RULES:\n"
        "1. Rely ONLY on the provided paper text. NEVER invent metrics, datasets, baselines, or claims.\n"
        "2. Cite exact page anchors like [p.3] or [p.5-6] for every major claim, number, limitation, and quote.\n"
        "3. If a detail is not present in the provided text, state 'Not specified in provided text'.\n"
        f"4. Write analysis fields in {language}.\n"
        "5. Return STRICT JSON only."
    )
    meta = {
        "paper_id": paper.paper_id,
        "title": paper.title,
        "authors": paper.authors,
        "year": paper.year,
        "venue": paper.venue,
        "doi": paper.doi,
        "arxiv_id": paper.arxiv_id,
    }
    user = (
        f"Research Topic: {topic or 'General understanding'}\n"
        f"Paper Metadata:\n{json.dumps(meta, ensure_ascii=False, indent=2)}\n\n"
        f"Return STRICT JSON matching this schema:\n{NOTE_JSON_SCHEMA_HINT}\n\n"
        "--- PAPER TEXT START ---\n"
        f"{body_markdown}\n"
        "--- PAPER TEXT END ---"
    )
    return system, user


def build_synthesis_prompt(
    topic: str,
    papers_with_notes: list[tuple[Paper, ReadingNote]],
    language: str = "Traditional Chinese (keep technical terms in English)",
) -> tuple[str, str]:
    system = (
        "You are a senior researcher writing a grounded, publication-grade literature synthesis.\n"
        "CRITICAL GROUNDING RULES:\n"
        "1. Cite EVERY factual claim using the exact citation key format `[paper_id]` or `[paper_id, p.N]`.\n"
        "2. NEVER cite any paper outside the provided reading notes.\n"
        "3. Highlight concrete quantitative comparisons, methodological trade-offs, contradictions, and open research gaps.\n"
        f"4. Write in {language}, formatted as clean Markdown."
    )
    payload: list[dict[str, Any]] = []
    for paper, note in papers_with_notes:
        payload.append(
            {
                "paper_id": paper.paper_id,
                "title": paper.title,
                "year": paper.year,
                "venue": paper.venue,
                "citations": paper.citation_count,
                "doi": paper.doi,
                "arxiv_id": paper.arxiv_id,
                "note": note.to_dict(),
            }
        )
    user = (
        f"Research Topic: {topic or 'Literature Synthesis'}\n\n"
        "Synthesize the following grounded reading notes into a structured Markdown Literature Review with these sections:\n"
        "1. Executive Summary\n"
        "2. Taxonomy & Methodological Comparison (include a Markdown comparison table)\n"
        "3. Key Findings & Quantitative Trends\n"
        "4. Disagreements, Limitations & Open Research Gaps\n"
        "5. Recommended Reading Order & Next Steps\n\n"
        f"Reading Notes:\n{json.dumps(payload, ensure_ascii=False, indent=2)}"
    )
    return system, user
