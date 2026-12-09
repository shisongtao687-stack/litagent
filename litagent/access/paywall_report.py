from __future__ import annotations

import urllib.parse
from pathlib import Path
from typing import Any

from ..models import Paper, normalize_doi, normalize_title
from ..storage import LibraryStore


def _has_local_pdf(paper: Paper) -> bool:
    return bool(paper.local_pdf_path and Path(paper.local_pdf_path).is_file())


def build_author_request_email(paper: Paper) -> str:
    """Generate a polite English full-text request email draft for the corresponding author."""
    first_author = paper.authors[0] if paper.authors else "Author"
    year_str = f" ({paper.year})" if paper.year else ""
    venue_str = f" in {paper.venue}" if paper.venue else ""
    doi_line = f"DOI: https://doi.org/{paper.doi}\n" if paper.doi else ""
    return (
        f"Subject: Full-Text Request for Academic Research: {paper.title}\n\n"
        f"Dear Dr. {first_author},\n\n"
        f"I hope this message finds you well. I am currently conducting an academic literature review "
        f"and am very interested in your paper:\n\n"
        f'"{paper.title}"{year_str}{venue_str}\n'
        f"{doi_line}\n"
        f"Unfortunately, my institution does not currently have full-text access to this article. "
        f"If permitted by your publisher's policy, would you be willing to share an author accepted "
        f"manuscript or personal copy for non-commercial academic research?\n\n"
        f"Thank you very much for your time and contribution to the field.\n\n"
        f"Best regards,\n"
        f"[Your Name / Affiliation]"
    )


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
            "3. If your library does not subscribe, use the **NDDS Interlibrary Loan fields** or the **Corresponding Author Email Draft** below.",
            f"4. Run `litagent ingest ./downloaded_pdfs --lib \"{lib_dir}\" --parse` (or `litagent campus ingest-zotero --lib \"{lib_dir}\" --parse`).",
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
        rg_url = "https://www.researchgate.net/search/publication?q=" + urllib.parse.quote(p.title)
        links: list[str] = []
        if doi_url:
            links.append(f"[DOI]({doi_url})")
        elif p.url:
            links.append(f"[Publisher]({p.url})")
        if ezproxy_prefix and target_url:
            prefix = ezproxy_prefix.strip()
            proxy_url = prefix + urllib.parse.quote(target_url, safe=":/?&=%#") if prefix.endswith("=") else prefix + target_url
            links.append(f"[EZproxy]({proxy_url})")
        links.append(f"[ResearchGate]({rg_url})")
        safe_title = p.title.replace("|", "\\|").replace("\n", " ").strip()
        lines.append(
            f"| {idx} | `{p.status}` | {p.relevance_score:.1f} | {p.year or '-'} | `{p.paper_id}` | {safe_title} | {' · '.join(links) or '-'} |"
        )

    lines.extend(["", "## NDDS 館際合作欄位摘要與通訊作者索取信草稿", ""])
    for idx, p in enumerate(papers, start=1):
        authors_str = ", ".join(p.authors) if p.authors else "N/A"
        lines.extend(
            [
                f"### {idx}. {p.title} (`{p.paper_id}`)",
                f"- **NDDS 申請欄位**：篇名=`{p.title}` ｜ 作者=`{authors_str}` ｜ 年份=`{p.year or 'N/A'}` ｜ 刊名=`{p.venue or 'N/A'}` ｜ DOI=`{p.doi or 'N/A'}`",
                "",
                "<details>",
                "<summary>展開英文索取全文信草稿（寄給通訊作者）</summary>",
                "",
                "```text",
                build_author_request_email(p),
                "```",
                "</details>",
                "",
            ]
        )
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
