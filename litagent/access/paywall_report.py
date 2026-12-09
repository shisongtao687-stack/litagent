from __future__ import annotations

import urllib.parse
from pathlib import Path
from typing import Any

from ..models import Paper, normalize_doi, normalize_title
from ..storage import LibraryStore


def _has_local_pdf(paper: Paper) -> bool:
    return bool(paper.local_pdf_path and Path(paper.local_pdf_path).is_file())


def build_paywalled_markdown(
    papers: list[Paper],
    *,
    lib_dir: Path,
    ezproxy_prefix: str = "",
    vpn_portal: str = "",
) -> str:
    """Render a checklist of papers still needing legal institutional/manual PDF download."""
    lines = [
        "# Papers Needing Institutional / Manual PDF Access (`PAYWALLED.md`)",
        "",
        f"- **Library**: `{lib_dir}`",
        f"- **Count**: {len(papers)} paper(s) without a local PDF",
    ]
    if vpn_portal:
        lines.append(f"- **Campus SSL VPN Portal**: {vpn_portal}")
    if ezproxy_prefix:
        lines.append(f"- **EZproxy Prefix**: `{ezproxy_prefix}`")
    lines.extend(
        [
            "",
            "## Next Steps (100% Legal Institutional Access)",
            "1. Connect to your university SSL VPN (or sign in via library EZproxy / institutional login).",
            "2. Download the PDFs below into a local folder (e.g. `./downloaded_pdfs/`), or save them into Zotero Desktop.",
            f"3. Run `litagent ingest ./downloaded_pdfs --lib \"{lib_dir}\" --parse` (or `litagent campus ingest-zotero --lib \"{lib_dir}\" --parse`).",
            "",
        ]
    )
    if not papers:
        lines.append("_All selected papers already have local PDFs._")
        return "\n".join(lines) + "\n"

    lines.append("| # | Status | Score | Year | Paper ID | Title | Links |")
    lines.append("|---:|---|---:|---:|---|---|---|")
    for idx, p in enumerate(papers, start=1):
        doi_url = f"https://doi.org/{p.doi}" if p.doi else ""
        target_url = doi_url or p.url or ""
        links: list[str] = []
        if doi_url:
            links.append(f"[DOI]({doi_url})")
        elif p.url:
            links.append(f"[Publisher]({p.url})")
        if ezproxy_prefix and target_url:
            prefix = ezproxy_prefix.strip()
            proxy_url = prefix + urllib.parse.quote(target_url, safe=":/?&=%#") if prefix.endswith("=") else prefix + target_url
            links.append(f"[EZproxy]({proxy_url})")
        safe_title = p.title.replace("|", "\\|").replace("\n", " ").strip()
        lines.append(
            f"| {idx} | `{p.status}` | {p.relevance_score:.1f} | {p.year or '-'} | `{p.paper_id}` | {safe_title} | {' · '.join(links) or '-'} |"
        )
    lines.append("")
    return "\n".join(lines)


def export_paywalled_report(
    store: LibraryStore,
    *,
    ezproxy_prefix: str = "",
    vpn_portal: str = "",
    statuses: list[str] | None = None,
    out_path: Path | None = None,
) -> dict[str, Any]:
    """Generate `PAYWALLED.md` for papers missing a local PDF."""
    target_statuses = statuses or ["shortlisted", "candidate", "fetched"]
    candidates = store.list_papers(statuses=target_statuses, order_by="score")
    missing = [p for p in candidates if not _has_local_pdf(p)]
    markdown = build_paywalled_markdown(
        missing,
        lib_dir=store.root,
        ezproxy_prefix=ezproxy_prefix,
        vpn_portal=vpn_portal,
    )
    target = out_path if out_path is not None else (store.root / "PAYWALLED.md")
    target.write_text(markdown, encoding="utf-8")
    return {
        "filename": target.name,
        "path": str(target),
        "count": len(missing),
        "paper_ids": [p.paper_id for p in missing],
        "markdown": markdown,
    }


def _default_zotero_storage_dir() -> Path:
    return Path.home() / "Zotero" / "storage"


def ingest_zotero_storage_pdfs(
    store: LibraryStore,
    *,
    zotero_dir: str | Path | None = None,
    match_only: bool = True,
    parse: bool = False,
    enrich: bool = False,
) -> dict[str, Any]:
    """Import legally saved PDF attachments from local Zotero Desktop `storage/` into `store`."""
    from ..parser.fetcher import _extract_pdf_metadata, ingest_local_pdf
    from ..parser.pdf_parser import parse_pdf_to_markdown
    from ..reader.note_builder import export_library

    storage_dir = Path(zotero_dir).expanduser().resolve() if zotero_dir else _default_zotero_storage_dir()
    if not storage_dir.is_dir():
        raise FileNotFoundError(f"Zotero storage directory not found: {storage_dir}")

    existing_papers = store.list_papers(order_by="score")
    by_doi = {normalize_doi(p.doi): p for p in existing_papers if p.doi}
    by_title = {normalize_title(p.title): p for p in existing_papers if p.title}

    pdf_files = sorted(storage_dir.rglob("*.pdf"))
    ingested_ids: list[str] = []
    skipped_existing = 0
    skipped_unmatched = 0

    for pdf in pdf_files:
        if not pdf.is_file() or pdf.stat().st_size < 64:
            continue
        try:
            with pdf.open("rb") as fh:
                if not fh.read(1024).lstrip().startswith(b"%PDF-"):
                    continue
            meta = _extract_pdf_metadata(pdf)
        except Exception:
            continue

        matched: Paper | None = None
        doi = normalize_doi(str(meta.get("doi") or ""))
        if doi and doi in by_doi:
            matched = by_doi[doi]
        else:
            norm_t = normalize_title(str(meta.get("title") or ""))
            if norm_t and norm_t in by_title:
                matched = by_title[norm_t]

        if matched is not None:
            if _has_local_pdf(matched):
                skipped_existing += 1
                continue
            saved = ingest_local_pdf(pdf, store, paper_id=matched.paper_id, enrich=False)
        elif match_only:
            skipped_unmatched += 1
            continue
        else:
            saved = ingest_local_pdf(pdf, store, enrich=enrich)

        if parse and saved.local_pdf_path:
            res = parse_pdf_to_markdown(saved, saved.local_pdf_path, store.parsed_dir, store.figures_dir)
            saved.parsed_md_path = res.md_path
            saved.page_count = res.page_count
            saved.status = "parsed"
            store.upsert_paper(saved)
        ingested_ids.append(saved.paper_id)

    if ingested_ids:
        export_library(store)

    return {
        "zotero_storage": str(storage_dir),
        "scanned_pdfs": len(pdf_files),
        "ingested_count": len(ingested_ids),
        "skipped_already_have_pdf": skipped_existing,
        "skipped_unmatched": skipped_unmatched,
        "paper_ids": ingested_ids,
    }
