from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from pathlib import Path

import pymupdf

from ..access.unpaywall import lookup_unpaywall_pdf_urls
from ..models import Paper, make_paper_id, normalize_doi
from ..sources.http_client import request_bytes
from ..sources.openalex import lookup_openalex_by_doi
from ..storage import LibraryStore


@dataclass
class FetchResult:
    paper_id: str
    ok: bool
    pdf_path: str = ""
    source_url: str = ""
    reason: str = ""


def _candidate_pdf_urls(paper: Paper) -> list[str]:
    urls: list[str] = []
    if paper.pdf_url:
        urls.append(paper.pdf_url)
    if paper.arxiv_id:
        arxiv_pdf = f"https://arxiv.org/pdf/{paper.arxiv_id}.pdf"
        if arxiv_pdf not in urls:
            urls.append(arxiv_pdf)
    return urls


def fetch_paper_pdf(
    paper: Paper,
    raw_dir: Path,
    *,
    force: bool = False,
    timeout: int = 45,
    downloader=None,
    use_unpaywall: bool = True,
    unpaywall_lookup=None,
) -> FetchResult:
    """Download an Open Access PDF for `paper` and verify it is a valid PDF."""
    raw_dir.mkdir(parents=True, exist_ok=True)
    target = raw_dir / f"{paper.paper_id}.pdf"

    if target.exists() and not force and target.stat().st_size > 1024:
        return FetchResult(
            paper_id=paper.paper_id,
            ok=True,
            pdf_path=str(target),
            source_url="local_cache",
            reason="already_downloaded",
        )

    urls = _candidate_pdf_urls(paper)
    errors: list[str] = []

    def _try_urls(candidates: list[str], reason_label: str) -> FetchResult | None:
        for url in candidates:
            try:
                data, headers = (downloader or request_bytes)(
                    url,
                    headers={"Accept": "application/pdf,*/*;q=0.8"},
                    timeout=timeout,
                    retries=2,
                )
                # Verify PDF magic header (allowing minor leading whitespace)
                prefix = data[:1024].lstrip()
                if not prefix.startswith(b"%PDF-"):
                    ctype = headers.get("content-type", "unknown")
                    errors.append(f"{url} returned non-PDF ({ctype})")
                    continue
                target.write_bytes(data)
                return FetchResult(
                    paper_id=paper.paper_id,
                    ok=True,
                    pdf_path=str(target),
                    source_url=url,
                    reason=reason_label,
                )
            except Exception as exc:
                errors.append(f"{url}: {exc}")
        return None

    hit = _try_urls(urls, "downloaded")
    if hit is not None:
        return hit

    # Legal Green/Gold OA fallback via Unpaywall when direct PDF URLs are absent or paywalled.
    if use_unpaywall and paper.doi:
        oa_urls = [u for u in (unpaywall_lookup or lookup_unpaywall_pdf_urls)(paper.doi) if u not in urls]
        hit = _try_urls(oa_urls, "downloaded_unpaywall")
        if hit is not None:
            return hit

    if not urls and not errors:
        return FetchResult(
            paper_id=paper.paper_id,
            ok=False,
            reason="no_open_access_pdf_url (paywalled or metadata only; connect campus VPN and use `litagent ingest`)",
        )

    return FetchResult(
        paper_id=paper.paper_id,
        ok=False,
        reason="; ".join(errors) or "download_failed",
    )


DOI_RE = re.compile(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)\b")


def _extract_pdf_metadata(pdf_path: Path) -> dict[str, object]:
    info: dict[str, object] = {"title": "", "authors": [], "year": None, "doi": None, "page_count": 0}
    with pymupdf.open(pdf_path) as doc:
        info["page_count"] = len(doc)
        meta = doc.metadata or {}
        meta_title = (meta.get("title") or "").strip()
        if meta_title and len(meta_title) > 5 and not meta_title.lower().endswith(".pdf"):
            info["title"] = meta_title

        meta_author = (meta.get("author") or "").strip()
        if meta_author:
            authors = [a.strip() for a in re.split(r"[;,]|\band\b", meta_author) if a.strip()]
            info["authors"] = authors

        first_pages_text = ""
        for idx in range(min(2, len(doc))):
            first_pages_text += "\n" + doc[idx].get_text("text")

        doi_match = DOI_RE.search(first_pages_text)
        if doi_match:
            info["doi"] = normalize_doi(doi_match.group(1).rstrip(".,;)"))

        # Fallback title from first non-empty meaningful lines on page 1
        if not info["title"]:
            lines = [ln.strip() for ln in first_pages_text.splitlines() if len(ln.strip()) > 10]
            for ln in lines[:10]:
                if not re.match(r"^(arxiv:|doi:|http|copyright|vol\.|proceedings)", ln, re.I):
                    info["title"] = ln[:200]
                    break

        creation = (meta.get("creationDate") or "") + " " + first_pages_text[:600]
        year_match = re.search(r"\b(199\d|20[0-3]\d)\b", creation)
        if year_match:
            info["year"] = int(year_match.group(1))

    if not info["title"]:
        info["title"] = pdf_path.stem.replace("_", " ").replace("-", " ").strip()
    return info


def ingest_local_pdf(
    pdf_path: str | Path,
    store: LibraryStore,
    *,
    paper_id: str | None = None,
    title: str | None = None,
    enrich: bool = True,
) -> Paper:
    """Import a local PDF (e.g., behind a paywall) into the library."""
    src = Path(pdf_path).resolve()
    if not src.exists() or not src.is_file():
        raise FileNotFoundError(f"PDF not found: {src}")

    # Attach to an existing catalog entry if paper_id is provided
    if paper_id:
        existing = store.get_paper(paper_id)
        if not existing:
            raise KeyError(f"Paper ID not found in library: {paper_id}")
        dest = store.raw_dir / f"{existing.paper_id}.pdf"
        if src != dest:
            shutil.copy2(src, dest)
        existing.local_pdf_path = str(dest)
        existing.status = "fetched" if existing.status in ("candidate", "shortlisted", "rejected") else existing.status
        with pymupdf.open(dest) as doc:
            existing.page_count = len(doc)
        saved, _ = store.upsert_paper(existing)
        return saved

    meta = _extract_pdf_metadata(src)
    enriched: Paper | None = None
    if enrich and meta.get("doi"):
        enriched = lookup_openalex_by_doi(str(meta["doi"]))

    if enriched:
        paper = enriched
        if title:
            paper.title = title
        paper.sources = sorted(set(paper.sources) | {"local_pdf"})
    else:
        final_title = title or str(meta["title"])
        authors = list(meta.get("authors") or [])
        year = meta.get("year") if isinstance(meta.get("year"), int) else None
        doi = str(meta["doi"]) if meta.get("doi") else None
        pid = make_paper_id(title=final_title, year=year, authors=authors, doi=doi)
        paper = Paper(
            paper_id=pid,
            title=final_title,
            authors=authors,
            year=year,
            doi=doi,
            is_open_access=False,
            sources=["local_pdf"],
            query_tags=["local_ingest"],
        )

    paper.page_count = int(meta.get("page_count") or 0)
    paper.status = "fetched"
    saved, _ = store.upsert_paper(paper)

    dest = store.raw_dir / f"{saved.paper_id}.pdf"
    if src != dest:
        shutil.copy2(src, dest)
    saved.local_pdf_path = str(dest)
    saved, _ = store.upsert_paper(saved)
    return saved
