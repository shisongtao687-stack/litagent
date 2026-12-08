from __future__ import annotations

import os
import urllib.parse
from typing import Any

from ..models import Paper, make_paper_id, normalize_arxiv_id, normalize_doi
from .http_client import get_json

S2_API_BASE = "https://api.semanticscholar.org/graph/v1"
S2_FIELDS = (
    "paperId,title,abstract,year,venue,authors,citationCount,"
    "isOpenAccess,openAccessPdf,externalIds,url"
)


def _s2_headers() -> dict[str, str]:
    api_key = os.environ.get("S2_API_KEY", "").strip()
    return {"x-api-key": api_key} if api_key else {}


def _item_to_paper(item: dict[str, Any], query_tag: str = "") -> Paper:
    title = (item.get("title") or "").strip()
    year = item.get("year")
    authors = [
        a["name"].strip()
        for a in (item.get("authors") or [])
        if a and a.get("name")
    ]
    ext = item.get("externalIds") or {}
    doi = normalize_doi(ext.get("DOI"))
    arxiv_id = normalize_arxiv_id(ext.get("ArXiv"))
    oa_pdf = (item.get("openAccessPdf") or {}).get("url") or ""
    if not oa_pdf and arxiv_id:
        oa_pdf = f"https://arxiv.org/pdf/{arxiv_id}.pdf"
    url = item.get("url") or (f"https://doi.org/{doi}" if doi else "")
    is_oa = bool(item.get("isOpenAccess")) or bool(oa_pdf)
    paper_id = make_paper_id(title=title, year=year, authors=authors, doi=doi, arxiv_id=arxiv_id)

    return Paper(
        paper_id=paper_id,
        title=title,
        authors=authors,
        year=year,
        venue=(item.get("venue") or "").strip(),
        abstract=(item.get("abstract") or "").strip(),
        doi=doi,
        arxiv_id=arxiv_id,
        s2_id=item.get("paperId"),
        url=str(url),
        pdf_url=str(oa_pdf),
        citation_count=int(item.get("citationCount") or 0),
        is_open_access=is_oa,
        sources=["semantic_scholar"],
        query_tags=[query_tag] if query_tag else [],
    )


def search_semantic_scholar(
    query: str,
    *,
    limit: int = 15,
    year_from: int | None = None,
    year_to: int | None = None,
    oa_only: bool = False,
) -> list[Paper]:
    params: dict[str, Any] = {
        "query": query,
        "limit": min(max(limit, 1), 50),
        "fields": S2_FIELDS,
    }
    if year_from or year_to:
        lo = str(year_from) if year_from else ""
        hi = str(year_to) if year_to else ""
        params["year"] = f"{lo}-{hi}"
    if oa_only:
        params["openAccessPdf"] = ""

    data = get_json(
        f"{S2_API_BASE}/paper/search",
        params=params,
        headers=_s2_headers(),
        retries=1,
    )
    papers: list[Paper] = []
    for item in data.get("data") or []:
        if not item.get("title"):
            continue
        papers.append(_item_to_paper(item, query_tag=query))
    return papers


def _s2_lookup_id(paper: Paper) -> str | None:
    if paper.s2_id:
        return paper.s2_id
    if paper.doi:
        return f"DOI:{paper.doi}"
    if paper.arxiv_id:
        return f"ARXIV:{paper.arxiv_id}"
    return None


def snowball_semantic_scholar(
    paper: Paper,
    *,
    direction: str = "both",
    limit: int = 10,
) -> list[Paper]:
    s2_ref = _s2_lookup_id(paper)
    if not s2_ref:
        return []
    encoded = urllib.parse.quote(s2_ref, safe=":")
    collected: list[Paper] = []
    tag = f"snowball:{paper.paper_id}"

    if direction in ("citations", "both"):
        data = get_json(
            f"{S2_API_BASE}/paper/{encoded}/citations",
            params={"fields": S2_FIELDS, "limit": min(max(limit, 1), 50)},
            headers=_s2_headers(),
            retries=1,
        )
        for row in data.get("data") or []:
            citing = row.get("citingPaper") or {}
            if citing.get("title"):
                collected.append(_item_to_paper(citing, query_tag=f"{tag}:cited_by"))

    if direction in ("references", "both"):
        data = get_json(
            f"{S2_API_BASE}/paper/{encoded}/references",
            params={"fields": S2_FIELDS, "limit": min(max(limit, 1), 50)},
            headers=_s2_headers(),
            retries=1,
        )
        for row in data.get("data") or []:
            cited = row.get("citedPaper") or {}
            if cited.get("title"):
                collected.append(_item_to_paper(cited, query_tag=f"{tag}:ref"))

    return collected
