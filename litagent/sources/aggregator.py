from __future__ import annotations

import math
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Any

from ..models import Paper, normalize_arxiv_id, normalize_doi, normalize_title
from .arxiv import search_arxiv
from .openalex import search_openalex, snowball_openalex
from .semantic_scholar import search_semantic_scholar, snowball_semantic_scholar

ALL_SOURCES = ("openalex", "semantic_scholar", "arxiv")


def _merge_two(base: Paper, inc: Paper) -> Paper:
    if len(inc.abstract) > len(base.abstract):
        base.abstract = inc.abstract
    if len(inc.authors) > len(base.authors):
        base.authors = inc.authors
    if not base.year and inc.year:
        base.year = inc.year
    if not base.venue and inc.venue:
        base.venue = inc.venue
    if not base.doi and inc.doi:
        base.doi = inc.doi
    if not base.arxiv_id and inc.arxiv_id:
        base.arxiv_id = inc.arxiv_id
    if not base.openalex_id and inc.openalex_id:
        base.openalex_id = inc.openalex_id
    if not base.s2_id and inc.s2_id:
        base.s2_id = inc.s2_id
    if not base.url and inc.url:
        base.url = inc.url
    if not base.pdf_url and inc.pdf_url:
        base.pdf_url = inc.pdf_url
    base.citation_count = max(base.citation_count, inc.citation_count)
    base.is_open_access = base.is_open_access or inc.is_open_access
    base.sources = sorted(set(base.sources) | set(inc.sources))
    base.query_tags = sorted(set(base.query_tags) | set(inc.query_tags))
    return base


def deduplicate_papers(papers: list[Paper]) -> list[Paper]:
    """Deduplicate papers by DOI -> arXiv ID -> normalized title, merging metadata."""
    by_doi: dict[str, Paper] = {}
    by_arxiv: dict[str, Paper] = {}
    by_title: dict[str, Paper] = {}
    unique: list[Paper] = []

    for p in papers:
        p.doi = normalize_doi(p.doi)
        p.arxiv_id = normalize_arxiv_id(p.arxiv_id)
        nt = normalize_title(p.title)

        match: Paper | None = None
        if p.doi and p.doi in by_doi:
            match = by_doi[p.doi]
        elif p.arxiv_id and p.arxiv_id in by_arxiv:
            match = by_arxiv[p.arxiv_id]
        elif nt and nt in by_title:
            match = by_title[nt]

        if match is not None:
            _merge_two(match, p)
            target = match
        else:
            unique.append(p)
            target = p

        if target.doi:
            by_doi[target.doi] = target
        if target.arxiv_id:
            by_arxiv[target.arxiv_id] = target
        if nt:
            by_title[nt] = target

    return unique


def score_paper(paper: Paper, query: str) -> float:
    """Heuristic relevance score combining query lexical overlap, citations, OA, and recency."""
    tokens = [t for t in re.findall(r"[a-z0-9\u4e00-\u9fff]{2,}", query.lower())]
    haystack_title = paper.title.lower()
    haystack_abs = paper.abstract.lower()

    lexical = 0.0
    if tokens:
        title_hits = sum(1 for t in tokens if t in haystack_title)
        abs_hits = sum(1 for t in tokens if t in haystack_abs)
        lexical = (title_hits / len(tokens)) * 5.0 + (abs_hits / len(tokens)) * 2.5

    cite_score = math.log10(paper.citation_count + 1) * 1.2
    oa_bonus = 0.5 if paper.pdf_url else 0.0
    multi_source_bonus = 0.4 * max(0, len(paper.sources) - 1)
    recency = 0.0
    if paper.year:
        age = max(0, datetime.now().year - paper.year)
        recency = max(0.0, 1.0 - age * 0.12)

    return round(lexical + cite_score + oa_bonus + multi_source_bonus + recency, 3)


def search_all(
    query: str,
    *,
    sources: list[str] | None = None,
    limit_per_source: int = 15,
    year_from: int | None = None,
    year_to: int | None = None,
    oa_only: bool = False,
) -> tuple[list[Paper], list[str]]:
    """Query multiple academic sources concurrently, deduplicate, and rank."""
    selected = [s.strip().lower() for s in (sources or list(ALL_SOURCES))]
    warnings: list[str] = []
    raw_papers: list[Paper] = []

    def _run_one(src: str) -> tuple[str, list[Paper]]:
        if src == "openalex":
            return src, search_openalex(
                query, limit=limit_per_source, year_from=year_from, year_to=year_to, oa_only=oa_only
            )
        if src in ("semantic_scholar", "s2"):
            return src, search_semantic_scholar(
                query, limit=limit_per_source, year_from=year_from, year_to=year_to, oa_only=oa_only
            )
        if src == "arxiv":
            return src, search_arxiv(
                query, limit=limit_per_source, year_from=year_from, year_to=year_to
            )
        raise ValueError(f"Unknown source: {src}")

    with ThreadPoolExecutor(max_workers=len(selected) or 1) as pool:
        futs = {pool.submit(_run_one, src): src for src in selected}
        for fut in as_completed(futs):
            src = futs[fut]
            try:
                _, items = fut.result()
                raw_papers.extend(items)
            except Exception as exc:
                warnings.append(f"[{src}] search failed: {exc}")

    deduped = deduplicate_papers(raw_papers)
    for p in deduped:
        p.relevance_score = score_paper(p, query)
    deduped.sort(key=lambda p: (p.relevance_score, p.citation_count, p.year or 0), reverse=True)
    return deduped, warnings


def snowball_paper(
    paper: Paper,
    *,
    direction: str = "both",
    limit: int = 10,
    sources: list[str] | None = None,
) -> tuple[list[Paper], list[str]]:
    """Expand references/citations from OpenAlex and Semantic Scholar."""
    selected = [s.strip().lower() for s in (sources or ["openalex", "semantic_scholar"])]
    raw: list[Paper] = []
    warnings: list[str] = []

    for src in selected:
        try:
            if src == "openalex":
                raw.extend(snowball_openalex(paper, direction=direction, limit=limit))
            elif src in ("semantic_scholar", "s2"):
                raw.extend(snowball_semantic_scholar(paper, direction=direction, limit=limit))
        except Exception as exc:
            warnings.append(f"[{src}] snowball failed: {exc}")

    deduped = deduplicate_papers(raw)
    # Remove self if returned
    self_nt = normalize_title(paper.title)
    deduped = [
        p
        for p in deduped
        if p.paper_id != paper.paper_id and normalize_title(p.title) != self_nt
    ]
    deduped.sort(key=lambda p: (p.citation_count, p.year or 0), reverse=True)
    return deduped, warnings
