from __future__ import annotations

import json
from pathlib import Path

from ..models import Paper, ReadingNote, utc_now_iso
from ..storage import LibraryStore
from .prompts import NOTE_JSON_SCHEMA_HINT


def extract_body_for_reading(parsed_md_path: str | Path, max_chars: int = 48000) -> str:
    """Return the parsed paper body (stripping the References tail) within a char budget."""
    text = Path(parsed_md_path).read_text(encoding="utf-8")
    marker = "## References Section (Extracted)"
    idx = text.find(marker)
    if idx != -1:
        text = text[:idx].rstrip()
    if len(text) <= max_chars:
        return text
    # Keep head (intro/method) + tail (results/conclusion) when very long
    head_len = int(max_chars * 0.72)
    tail_len = max_chars - head_len - 120
    return (
        text[:head_len].rstrip()
        + "\n\n[... MIDDLE SECTION TRUNCATED FOR TOKEN BUDGET; READ FULL FILE FOR DETAILS ...]\n\n"
        + text[-tail_len:].lstrip()
    )


def _yaml_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
    return f'"{escaped}"'


def render_note_markdown(paper: Paper, note: ReadingNote) -> str:
    """Render an Obsidian-friendly structured Markdown reading note with YAML frontmatter."""
    tags = sorted(set([t.strip().replace(" ", "-") for t in note.tags if t.strip()]))
    authors_yaml = ", ".join(_yaml_quote(a) for a in paper.authors[:12])
    tags_yaml = ", ".join(_yaml_quote(t) for t in tags)
    tech_yaml = ", ".join(_yaml_quote(t) for t in note.technology if str(t).strip())
    method_yaml = ", ".join(_yaml_quote(m) for m in note.method if str(m).strip())

    lines = [
        "---",
        f"paper_id: {_yaml_quote(paper.paper_id)}",
        f"title: {_yaml_quote(paper.title)}",
        f"authors: [{authors_yaml}]",
        f"year: {paper.year if paper.year else 'null'}",
        f"venue: {_yaml_quote(paper.venue)}",
        f"doi: {_yaml_quote(paper.doi or '')}",
        f"arxiv_id: {_yaml_quote(paper.arxiv_id or '')}",
        f"citations: {paper.citation_count}",
        f"rating: {note.rating}",
        f"domain: {_yaml_quote(note.domain)}",
        f"problem: {_yaml_quote(note.problem)}",
        f"technology: [{tech_yaml}]",
        f"method: [{method_yaml}]",
        f"reader_model: {_yaml_quote(note.reader_model)}",
        f"tags: [{tags_yaml}]",
        f"updated_at: {_yaml_quote(note.created_at)}",
        "---",
        "",
        f"# {paper.title}",
        "",
        f"> **Citation Key**: `{paper.paper_id}` | **Year**: {paper.year or 'N/A'} | "
        f"**Venue**: {paper.venue or 'N/A'} | **Citations**: {paper.citation_count} | "
        f"**Rating**: {'★' * max(0, min(5, note.rating))}{'☆' * max(0, 5 - max(0, min(5, note.rating)))}",
        "",
    ]

    if note.domain or note.problem or note.technology or note.method:
        lines.extend(
            [
                "## Classification (Domain / Problem / Technology / Method)",
                "",
                f"- **Domain**: {note.domain or '—'}",
                f"- **Problem**: {note.problem or '—'}",
                f"- **Technology**: {', '.join(note.technology) if note.technology else '—'}",
                f"- **Method**: {', '.join(note.method) if note.method else '—'}",
                "",
            ]
        )

    links: list[str] = []
    if paper.url:
        links.append(f"[Paper Page]({paper.url})")
    if paper.pdf_url:
        links.append(f"[OA PDF]({paper.pdf_url})")
    if paper.local_pdf_path:
        links.append(f"[Local PDF](../raw/{Path(paper.local_pdf_path).name})")
    if paper.parsed_md_path:
        links.append(f"[Parsed Full Text](../parsed/{Path(paper.parsed_md_path).name})")
    if links:
        lines.append("**Links**: " + " · ".join(links))
        lines.append("")

    lines.extend(
        [
            "## TL;DR",
            "",
            note.tldr or "_Not provided._",
            "",
            "## Research Problem",
            "",
            note.research_problem or "_Not provided._",
            "",
            "## Methodology",
            "",
            note.methodology or "_Not provided._",
            "",
            "## Datasets / Experimental Setup",
            "",
            note.datasets_or_setup or "_Not provided._",
            "",
            "## Key Findings",
            "",
        ]
    )
    if note.key_findings:
        lines.extend(f"- {item}" for item in note.key_findings)
    else:
        lines.append("- _None recorded._")

    lines.extend(["", "## Limitations & Risks", ""])
    if note.limitations:
        lines.extend(f"- {item}" for item in note.limitations)
    else:
        lines.append("- _None recorded._")

    lines.extend(["", "## Notable Quotes & Anchors", ""])
    if note.notable_quotes:
        lines.extend(f"> {q}" for q in note.notable_quotes)
    else:
        lines.append("_None recorded._")

    if note.relevance_to_topic:
        lines.extend(["", "## Relevance to Research Topic", "", note.relevance_to_topic])

    lines.append("")
    return "\n".join(lines)


def _write_text(path, content):
    path.write_text(content, encoding="utf-8")


def save_note_and_markdown(paper: Paper, note: ReadingNote, store: LibraryStore, *, write_text=_write_text) -> Path:
    """Persist structured ReadingNote to SQLite and render `notes/<paper_id>.md`."""
    note.paper_id = paper.paper_id
    note.created_at = note.created_at or utc_now_iso()
    store.save_note(note)

    note_path = store.notes_dir / f"{paper.paper_id}.md"
    write_text(note_path, render_note_markdown(paper, note))

    paper.note_md_path = str(note_path)
    paper.status = "read"
    store.upsert_paper(paper)
    return note_path


def write_reading_packet(
    paper: Paper,
    store: LibraryStore,
    *,
    topic: str = "",
    max_chars: int = 48000,
    write_text=_write_text,
) -> Path:
    """Write a self-contained reading packet for an AI Agent / Subagent (no API key needed)."""
    if not paper.parsed_md_path or not Path(paper.parsed_md_path).exists():
        raise FileNotFoundError(
            f"Paper `{paper.paper_id}` has not been parsed yet. Run `litagent parse --ids {paper.paper_id}` first."
        )
    body = extract_body_for_reading(paper.parsed_md_path, max_chars=max_chars)
    packet_path = store.parsed_dir / f"{paper.paper_id}_packet.md"
    content = "\n".join(
        [
            f"# Agent Reading Packet: `{paper.paper_id}`",
            "",
            f"- **Research Topic**: {topic or store.get_meta('topic', 'General')}",
            f"- **Title**: {paper.title}",
            f"- **Save Command**: `litagent save-note {paper.paper_id} --lib \"{store.root}\" --from-json <note.json>`",
            "",
            "## Grounding Instructions",
            "",
            "1. Read the paper text below carefully. Never fabricate numbers, baselines, or claims.",
            "2. Attach exact page anchors `[p.N]` to every key finding, limitation, and quote.",
            "3. Produce JSON matching this schema and save it with `litagent save-note`:",
            "",
            "```json",
            NOTE_JSON_SCHEMA_HINT,
            "```",
            "",
            "---",
            "",
            body,
            "",
        ]
    )
    write_text(packet_path, content)
    return packet_path


def _md_cell(text: str, max_len: int = 120) -> str:
    cleaned = " ".join((text or "").split()).replace("|", "\\|")
    if len(cleaned) > max_len:
        return cleaned[: max_len - 1] + "…"
    return cleaned or "—"


def export_library(store: LibraryStore, topic: str = "", *, write_text=_write_text) -> tuple[Path, Path]:
    """Export `INDEX.md` (overview + comparison table) and `papers.bib`."""
    topic_label = topic or store.get_meta("topic", "Literature Library")
    papers = store.list_papers(order_by="score")
    notes = store.list_notes()
    counts = store.status_counts()

    # 1. BibTeX (exclude rejected)
    bib_entries = [p.to_bibtex() for p in papers if p.status != "rejected"]
    bib_path = store.root / "papers.bib"
    write_text(bib_path, "\n\n".join(bib_entries) + ("\n" if bib_entries else ""))

    # 2. INDEX.md
    read_papers = [p for p in papers if p.paper_id in notes]
    other_papers = [p for p in papers if p.paper_id not in notes and p.status != "rejected"]

    lines = [
        f"# Literature Knowledge Base: {topic_label}",
        "",
        f"- **Updated**: {utc_now_iso()}",
        f"- **Total Papers**: {len(papers)} "
        f"(read: {counts.get('read', 0)}, parsed: {counts.get('parsed', 0)}, "
        f"fetched: {counts.get('fetched', 0)}, shortlisted: {counts.get('shortlisted', 0)}, "
        f"candidate: {counts.get('candidate', 0)}, rejected: {counts.get('rejected', 0)})",
        f"- **BibTeX**: [`papers.bib`](./papers.bib)",
        "",
    ]

    if (store.root / "SYNTHESIS.md").exists():
        lines.append("- **Literature Review**: [`SYNTHESIS.md`](./SYNTHESIS.md)")
        lines.append("")

    lines.extend(["## Read Papers Comparison Matrix", ""])
    if read_papers:
        lines.append("| Paper | Year | Cites | Rating | TL;DR | Methodology | Key Limitation |")
        lines.append("|---|---:|---:|---:|---|---|---|")
        for p in read_papers:
            n = notes[p.paper_id]
            link = f"[`{p.paper_id}`](./notes/{p.paper_id}.md)<br>{_md_cell(p.title, 70)}"
            lim = n.limitations[0] if n.limitations else ""
            lines.append(
                f"| {link} | {p.year or '—'} | {p.citation_count} | {n.rating or '—'} | "
                f"{_md_cell(n.tldr, 110)} | {_md_cell(n.methodology, 100)} | {_md_cell(lim, 90)} |"
            )
    else:
        lines.append("_No papers have been deep-read yet._")

    lines.extend(["", "## Pipeline Queue (Shortlisted / Fetched / Parsed / Candidates)", ""])
    if other_papers:
        lines.append("| Paper ID | Status | Year | Cites | OA PDF | Score | Title |")
        lines.append("|---|---|---:|---:|:---:|---:|---|")
        for p in other_papers[:100]:
            oa = "Yes" if (p.pdf_url or p.local_pdf_path) else "No"
            lines.append(
                f"| `{p.paper_id}` | {p.status} | {p.year or '—'} | {p.citation_count} | "
                f"{oa} | {p.relevance_score:.2f} | {_md_cell(p.title, 95)} |"
            )
    else:
        lines.append("_Queue is empty._")

    lines.append("")
    index_path = store.root / "INDEX.md"
    write_text(index_path, "\n".join(lines))
    return index_path, bib_path
