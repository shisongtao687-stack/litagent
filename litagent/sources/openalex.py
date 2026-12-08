from __future__ import annotations

import os
import re
from typing import Any

from ..models import Paper, make_paper_id, normalize_arxiv_id, normalize_doi
from .http_client import get_json

OPENALEX_WORKS_URL = "https://api.openalex.org/works"


def decode_abstract_inverted_index(index: dict[str, list[int]] | None) -> str:
    """Reconstruct plain-text abstract from OpenAlex's inverted index format."""
    if not index:
        return ""
    max_pos = -1
    for positions in index.values():
        if positions:
            max_pos = max(max_pos, max(positions))
    if max_pos < 0:
        return ""
    tokens = [""] * (max_pos + 1)
    for word, positions in index.items():
        for pos in positions:
            if 0 <= pos <= max_pos:
                tokens[pos] = word
    return " ".join(t for t in tokens if t).strip()


def _extract_arxiv_id(work: dict[str, Any]) -> str | None:
    locations = work.get("locations") or []
    for loc in locations:
        for key in ("landing_page_url", "pdf_url"):
            u = (loc or {}).get(key) or ""
            m = re.search(r"arxiv\.org/(?:abs|pdf)/([0-9]{4}\.[0-9]{4,5}|[a-z-]+/\d+)", u, re.I)
            if m:
                return normalize_arxiv_id(m.group(1))
    doi = work.get("doi") or ""
    m = re.search(r"10\.48550/arxiv\.([0-9]{4}\.[0-9]{4,5})", doi, re.I)
    if m:
        return normalize_arxiv_id(m.group(1))
    return None


def _extract_pdf_url(work: dict[str, Any], arxiv_id: str | None) -> str:
    best = work.get("best_oa_location") or {}
    if best.get("pdf_url"):
        return str(best["pdf_url"])
    for loc in work.get("locations") or []:
        if loc and loc.get("pdf_url"):
            return str(loc["pdf_url"])
    oa_url = (work.get("open_access") or {}).get("oa_url") or ""
    if oa_url and oa_url.lower().endswith(".pdf"):
        return str(oa_url)
    if arxiv_id:
        return f"https://arxiv.org/pdf/{arxiv_id}.pdf"
    return ""


def _work_to_paper(work: dict[str, Any], query_tag: str = "") -> Paper:
    title = (work.get("display_name") or work.get("title") or "").strip()
    title = re.sub(r"\s+", " ", title)
    year = work.get("publication_year")
    authors: list[str] = []
    for authorship in work.get("authorships") or []:
        name = ((authorship or {}).get("author") or {}).get("display_name")
        if name:
            authors.append(name.strip())

    doi = normalize_doi(work.get("doi"))
    arxiv_id = _extract_arxiv_id(work)
    openalex_id = (work.get("id") or "").replace("https://openalex.org/", "").strip() or None

    primary_loc = work.get("primary_location") or {}
    venue = ((primary_loc.get("source") or {}).get("display_name") or "").strip()
    url = (
        primary_loc.get("landing_page_url")
        or (f"https://doi.org/{doi}" if doi else "")
        or work.get("id")
        or ""
    )
    pdf_url = _extract_pdf_url(work, arxiv_id)
    is_oa = bool((work.get("open_access") or {}).get("is_oa")) or bool(pdf_url)
    abstract = decode_abstract_inverted_index(work.get("abstract_inverted_index"))
    citations = int(work.get("cited_by_count") or 0)

    paper_id = make_paper_id(title=title, year=year, authors=authors, doi=doi, arxiv_id=arxiv_id)
    return Paper(
        paper_id=paper_id,
        title=title,
        authors=authors,
        year=year,
        venue=venue,
        abstract=abstract,
        doi=doi,
        arxiv_id=arxiv_id,
        openalex_id=openalex_id,
        url=str(url),
        pdf_url=pdf_url,
        citation_count=citations,
        is_open_access=is_oa,
        sources=["openalex"],
        query_tags=[query_tag] if query_tag else [],
    )


def _polite_params() -> dict[str, Any]:
    params: dict[str, Any] = {}
    email = os.environ.get("LITAGENT_EMAIL", "").strip()
    if email:
        params["mailto"] = email
    api_key = os.environ.get("OPENALEX_API_KEY", "").strip()
    if api_key:
        params["api_key"] = api_key
    return params


def search_openalex(
    query: str,
    *,
    limit: int = 15,
    year_from: int | None = None,
    year_to: int | None = None,
    oa_only: bool = False,
) -> list[Paper]:
    filters: list[str] = ["type:article|preprint|book-chapter|dissertation|review"]
    if year_from and year_to:
        filters.append(f"publication_year:{year_from}-{year_to}")
    elif year_from:
        filters.append(f"publication_year:{year_from}-2100")
    elif year_to:
        filters.append(f"publication_year:1900-{year_to}")
    if oa_only:
        filters.append("is_oa:true")

    params: dict[str, Any] = {
        "search": query,
        "per-page": min(max(limit, 1), 50),
        "filter": ",".join(filters),
        **_polite_params(),
    }
    data = get_json(OPENALEX_WORKS_URL, params=params)
    results = data.get("results") or []
    papers: list[Paper] = []
    for work in results:
        if not (work.get("display_name") or work.get("title")):
            continue
        papers.append(_work_to_paper(work, query_tag=query))
    return papers


def lookup_openalex_by_doi(doi: str) -> Paper | None:
    norm = normalize_doi(doi)
    if not norm:
        return None
    url = f"{OPENALEX_WORKS_URL}/https://doi.org/{norm}"
    try:
        work = get_json(url, params=_polite_params())
        return _work_to_paper(work)
    except Exception:
        return None


def snowball_openalex(
    paper: Paper,
    *,
    direction: str = "both",
    limit: int = 10,
) -> list[Paper]:
    """Fetch references and/or citing papers via OpenAlex."""
    oa_id = paper.openalex_id
    if not oa_id and paper.doi:
        found = lookup_openalex_by_doi(paper.doi)
        if found:
            oa_id = found.openalex_id
    if not oa_id:
        return []

    short_id = oa_id.replace("https://openalex.org/", "")
    collected: list[Paper] = []
    tag = f"snowball:{paper.paper_id}"

    if direction in ("citations", "both"):
        params = {
            "filter": f"cites:{short_id}",
            "sort": "cited_by_count:desc",
            "per-page": min(max(limit, 1), 50),
            **_polite_params(),
        }
        data = get_json(OPENALEX_WORKS_URL, params=params)
        for work in data.get("results") or []:
            if work.get("display_name") or work.get("title"):
                collected.append(_work_to_paper(work, query_tag=f"{tag}:cited_by"))

    if direction in ("references", "both"):
        work = get_json(f"{OPENALEX_WORKS_URL}/{short_id}", params=_polite_params())
        refs = [r.replace("https://openalex.org/", "") for r in (work.get("referenced_works") or [])]
        refs = refs[: min(limit, 25)]
        if refs:
            params = {
                "filter": f"openalex_id:{'|'.join(refs)}",
                "per-page": len(refs),
                **_polite_params(),
            }
            data = get_json(OPENALEX_WORKS_URL, params=params)
            for ref_work in data.get("results") or []:
                if ref_work.get("display_name") or ref_work.get("title"):
                    collected.append(_work_to_paper(ref_work, query_tag=f"{tag}:ref"))

    return collected
