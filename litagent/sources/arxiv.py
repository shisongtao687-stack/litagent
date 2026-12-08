from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from ..models import Paper, make_paper_id, normalize_arxiv_id, normalize_doi
from .http_client import get_text

ARXIV_API_URL = "https://export.arxiv.org/api/query"
ATOM_NS = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}


def _clean_ws(text: str | None) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


def search_arxiv(
    query: str,
    *,
    limit: int = 15,
    year_from: int | None = None,
    year_to: int | None = None,
) -> list[Paper]:
    # Request slightly more when year-filtering locally so enough results remain
    fetch_count = min(max(limit * 2 if (year_from or year_to) else limit, 1), 50)
    search_query = f"all:{query}" if ":" not in query else query
    xml_text = get_text(
        ARXIV_API_URL,
        params={
            "search_query": search_query,
            "start": 0,
            "max_results": fetch_count,
            "sortBy": "relevance",
            "sortOrder": "descending",
        },
        timeout=30,
    )
    root = ET.fromstring(xml_text)
    papers: list[Paper] = []

    for entry in root.findall("atom:entry", ATOM_NS):
        title = _clean_ws(entry.findtext("atom:title", default="", namespaces=ATOM_NS))
        if not title:
            continue
        abstract = _clean_ws(entry.findtext("atom:summary", default="", namespaces=ATOM_NS))
        raw_id = _clean_ws(entry.findtext("atom:id", default="", namespaces=ATOM_NS))
        arxiv_id = normalize_arxiv_id(raw_id)
        published = _clean_ws(entry.findtext("atom:published", default="", namespaces=ATOM_NS))
        year = int(published[:4]) if len(published) >= 4 and published[:4].isdigit() else None

        if year_from and year and year < year_from:
            continue
        if year_to and year and year > year_to:
            continue

        authors = [
            _clean_ws(a.findtext("atom:name", default="", namespaces=ATOM_NS))
            for a in entry.findall("atom:author", ATOM_NS)
        ]
        authors = [a for a in authors if a]

        doi_text = _clean_ws(entry.findtext("arxiv:doi", default="", namespaces=ATOM_NS))
        doi = normalize_doi(doi_text)
        primary_cat = entry.find("arxiv:primary_category", ATOM_NS)
        cat_term = primary_cat.attrib.get("term", "") if primary_cat is not None else ""
        venue = f"arXiv:{cat_term}" if cat_term else "arXiv"

        pdf_url = f"https://arxiv.org/pdf/{arxiv_id}.pdf" if arxiv_id else ""
        abs_url = f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else raw_id

        paper_id = make_paper_id(
            title=title, year=year, authors=authors, doi=doi, arxiv_id=arxiv_id
        )
        papers.append(
            Paper(
                paper_id=paper_id,
                title=title,
                authors=authors,
                year=year,
                venue=venue,
                abstract=abstract,
                doi=doi,
                arxiv_id=arxiv_id,
                url=abs_url,
                pdf_url=pdf_url,
                citation_count=0,
                is_open_access=True,
                sources=["arxiv"],
                query_tags=[query],
            )
        )
        if len(papers) >= limit:
            break

    return papers
