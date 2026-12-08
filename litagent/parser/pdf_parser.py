from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

from ..models import Paper

CAPTION_RE = re.compile(
    r"^\s*(?:Figure|Fig\.|Table|Algorithm)\s+\d+[A-Za-z]?\s*[\.:\|]\s+.+",
    re.IGNORECASE,
)
REFERENCES_HEADING_RE = re.compile(
    r"^\s*(?:\d+\.?\s+)?(?:references|bibliography|acknowledg(?:e)?ments?\s*&\s*references)\s*$",
    re.IGNORECASE,
)
TWO_COL_REFERENCES_RE = re.compile(
    r"^\s*(?:\d+\.?\s+)?(?:references|bibliography)\s{3,}[A-Z]",
    re.IGNORECASE,
)
TOC_LINE_RE = re.compile(r"(?:\.{3,}|\s+\d{1,3}\s*$)")
HEADING_RE = re.compile(
    r"^(?:\d+(?:\.\d+)*\.?\s+[A-Z][^\n]{2,90}|(?:Abstract|Introduction|Related Work|Background|Method(?:ology)?|Experiments?|Evaluation|Results?|Discussion|Limitations?|Conclusion(?:s)?|Future Work|Appendix)\b[^\n]{0,60})$"
)


@dataclass
class ParseResult:
    paper_id: str
    md_path: str
    page_count: int
    char_count: int
    body_char_count: int
    captions: list[str] = field(default_factory=list)
    rendered_pages: list[str] = field(default_factory=list)


def _clean_page_text(raw_text: str) -> str:
    # Fix soft hyphens and hyphenated line breaks
    text = raw_text.replace("\u00ad", "")
    text = re.sub(r"([A-Za-z])-\n([a-z])", r"\1\2", text)
    # Collapse excessive blank lines while preserving paragraphs
    lines = [ln.rstrip() for ln in text.splitlines()]
    cleaned_lines: list[str] = []
    blank_run = 0
    for ln in lines:
        stripped = ln.strip()
        if not stripped:
            blank_run += 1
            if blank_run <= 1:
                cleaned_lines.append("")
            continue
        blank_run = 0
        if HEADING_RE.match(stripped) and len(stripped) < 100:
            cleaned_lines.append(f"### {stripped}")
        else:
            cleaned_lines.append(stripped)
    return "\n".join(cleaned_lines).strip()


def _is_references_start(line: str, page_idx: int, page_count: int) -> bool:
    probe = line.lstrip("# ").strip()
    if not probe:
        return False
    # Avoid Table of Contents entries on early pages (e.g. "References ...... 22")
    if page_idx <= 3 and page_count > 6 and TOC_LINE_RE.search(probe):
        return False
    if REFERENCES_HEADING_RE.match(probe):
        return True
    if TWO_COL_REFERENCES_RE.match(probe) and not TOC_LINE_RE.search(probe):
        return True
    return False


def parse_pdf_to_markdown(
    paper: Paper,
    pdf_path: str | Path,
    parsed_dir: Path,
    figures_dir: Path,
    *,
    render_figures: bool = False,
    max_rendered_pages: int = 6,
) -> ParseResult:
    """Convert PDF to clean page-anchored Markdown for Agent/LLM deep reading."""
    pdf = Path(pdf_path)
    if not pdf.exists():
        raise FileNotFoundError(f"PDF does not exist: {pdf}")

    parsed_dir.mkdir(parents=True, exist_ok=True)
    body_blocks: list[str] = []
    ref_blocks: list[str] = []
    captions: list[str] = []
    rendered_pages: list[str] = []
    in_references = False

    with pymupdf.open(pdf) as doc:
        page_count = len(doc)
        paper_fig_dir = figures_dir / paper.paper_id
        if render_figures:
            paper_fig_dir.mkdir(parents=True, exist_ok=True)

        for idx, page in enumerate(doc, start=1):
            raw_text = page.get_text("text", sort=True)
            cleaned = _clean_page_text(raw_text)

            page_has_visual_caption = False
            for ln in cleaned.splitlines():
                if CAPTION_RE.match(ln):
                    captions.append(f"[p.{idx}] {ln.strip()}")
                    page_has_visual_caption = True

            # Detect References section start (works even when long appendices follow References)
            page_body = cleaned
            page_ref = ""
            if not in_references and idx >= 2:
                lines = cleaned.splitlines()
                for line_i, ln in enumerate(lines):
                    if _is_references_start(ln, idx, page_count):
                        page_body = "\n".join(lines[:line_i]).strip()
                        page_ref = "\n".join(lines[line_i:]).strip()
                        in_references = True
                        break
            elif in_references:
                page_body = ""
                page_ref = cleaned

            if page_body:
                body_blocks.append(f"<!-- page: {idx} -->\n## [Page {idx}]\n\n{page_body}")
            if page_ref:
                ref_blocks.append(f"<!-- page: {idx} -->\n### [Page {idx}]\n\n{page_ref}")

            if render_figures and len(rendered_pages) < max_rendered_pages:
                has_images = bool(page.get_images(full=False))
                if page_has_visual_caption or (has_images and idx > 1):
                    pix = page.get_pixmap(dpi=150)
                    out_png = paper_fig_dir / f"page_{idx:02d}.png"
                    pix.save(out_png)
                    rendered_pages.append(str(out_png))

    header_lines = [
        f"# {paper.title}",
        "",
        f"- **Paper ID**: `{paper.paper_id}`",
        f"- **Authors**: {', '.join(paper.authors) if paper.authors else 'Unknown'}",
        f"- **Year**: {paper.year or 'N/A'}",
        f"- **Venue**: {paper.venue or 'N/A'}",
        f"- **DOI**: {paper.doi or 'N/A'}",
        f"- **arXiv**: {paper.arxiv_id or 'N/A'}",
        f"- **Pages**: {page_count}",
        f"- **Source PDF**: `{pdf}`",
        "",
    ]
    if captions:
        header_lines.append("## Detected Figures & Tables")
        header_lines.append("")
        for cap in captions[:40]:
            header_lines.append(f"- {cap}")
        header_lines.append("")

    if rendered_pages:
        header_lines.append("## Rendered Visual Pages")
        header_lines.append("")
        for rp in rendered_pages:
            header_lines.append(f"- `{rp}`")
        header_lines.append("")

    body_text = "\n\n---\n\n".join(body_blocks)
    full_sections = ["\n".join(header_lines), "## Full Text (Body)", "", body_text]
    if ref_blocks:
        full_sections.extend(["", "---", "", "## References Section (Extracted)", "", "\n\n".join(ref_blocks)])

    full_md = "\n".join(full_sections).strip() + "\n"
    md_path = parsed_dir / f"{paper.paper_id}.md"
    md_path.write_text(full_md, encoding="utf-8")

    return ParseResult(
        paper_id=paper.paper_id,
        md_path=str(md_path),
        page_count=page_count,
        char_count=len(full_md),
        body_char_count=len(body_text),
        captions=captions,
        rendered_pages=rendered_pages,
    )
