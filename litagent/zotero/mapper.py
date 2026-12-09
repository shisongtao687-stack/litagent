from __future__ import annotations

import html
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from ..models import Paper, ReadingNote

NS_RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
NS_Z = "http://www.zotero.org/namespaces/export#"
NS_DC = "http://purl.org/dc/elements/1.1/"
NS_DCTERMS = "http://purl.org/dc/terms/"
NS_BIB = "http://purl.org/net/biblio#"
NS_FOAF = "http://xmlns.com/foaf/0.1/"
NS_LINK = "http://purl.org/rss/1.0/modules/link/"


def split_author_name(name: str) -> dict[str, str]:
    cleaned = " ".join((name or "").split()).strip()
    if not cleaned:
        return {"creatorType": "author", "name": "Unknown"}
    if "," in cleaned:
        last, first = [part.strip() for part in cleaned.split(",", 1)]
        if last and first:
            return {"creatorType": "author", "firstName": first, "lastName": last}
    parts = cleaned.split(" ")
    if len(parts) == 1:
        return {"creatorType": "author", "name": cleaned}
    return {"creatorType": "author", "firstName": " ".join(parts[:-1]), "lastName": parts[-1]}


def collection_path(
    paper: Paper,
    note: ReadingNote | None = None,
    *,
    default_domain: str = "",
) -> list[str]:
    """Return 1- or 2-level Zotero collection path: `[domain]` or `[domain, problem]`."""
    domain = (note.domain.strip() if note and note.domain else "") or default_domain.strip() or "litagent"
    problem = note.problem.strip() if note and note.problem else ""
    if problem:
        return [domain, problem]
    return [domain]


def build_zotero_tags(paper: Paper, note: ReadingNote | None = None) -> list[str]:
    tags: list[str] = ["litagent"]
    if note:
        tags.extend(note.taxonomy_tags())
        for t in note.tags:
            cleaned = str(t).strip()
            if cleaned:
                tags.append(cleaned)
    return list(dict.fromkeys(tags))


def render_zotero_note_html(paper: Paper, note: ReadingNote | None) -> str:
    """Render an HTML child note for Zotero containing 4D classification and grounded findings."""
    e = html.escape
    parts = [f"<h2>{e(paper.title)}</h2>"]
    parts.append(f"<p><strong>Citation Key:</strong> <code>{e(paper.paper_id)}</code></p>")

    if note:
        parts.append("<h3>四維分類（Domain / Problem / Technology / Method）</h3>")
        parts.append(
            "<ul>"
            f"<li><strong>領域 (Domain):</strong> {e(note.domain or '—')}</li>"
            f"<li><strong>解決問題 (Problem):</strong> {e(note.problem or '—')}</li>"
            f"<li><strong>關鍵技術 (Technology):</strong> {e(', '.join(note.technology) if note.technology else '—')}</li>"
            f"<li><strong>具體方法 (Method):</strong> {e(', '.join(note.method) if note.method else '—')}</li>"
            "</ul>"
        )
        if note.tldr:
            parts.append(f"<h3>TL;DR</h3><p>{e(note.tldr)}</p>")
        if note.research_problem:
            parts.append(f"<h3>Research Problem</h3><p>{e(note.research_problem)}</p>")
        if note.methodology:
            parts.append(f"<h3>Methodology</h3><p>{e(note.methodology)}</p>")
        if note.key_findings:
            items = "".join(f"<li>{e(x)}</li>" for x in note.key_findings)
            parts.append(f"<h3>Key Findings</h3><ul>{items}</ul>")
        if note.limitations:
            items = "".join(f"<li>{e(x)}</li>" for x in note.limitations)
            parts.append(f"<h3>Limitations</h3><ul>{items}</ul>")
        if note.notable_quotes:
            quotes = "".join(f"<blockquote>{e(q)}</blockquote>" for q in note.notable_quotes)
            parts.append(f"<h3>Notable Quotes</h3>{quotes}")
    elif paper.abstract:
        parts.append(f"<h3>Abstract</h3><p>{e(paper.abstract)}</p>")

    return "\n".join(parts)


def paper_to_zotero_item(
    paper: Paper,
    note: ReadingNote | None = None,
    *,
    collection_keys: list[str] | None = None,
    connector_mode: bool = False,
) -> dict[str, Any]:
    """Build a Zotero Web API v3 (or Local Connector) item dictionary."""
    is_arxiv_only = bool(paper.arxiv_id) and (not paper.venue or paper.venue.lower().startswith("arxiv"))
    item_type = "preprint" if is_arxiv_only and not connector_mode else "journalArticle"

    extra_lines = [f"Citation Key: {paper.paper_id}"]
    if paper.arxiv_id:
        extra_lines.append(f"arXiv: {paper.arxiv_id}")
    if note and note.domain:
        extra_lines.append(f"Domain: {note.domain}")
    if note and note.problem:
        extra_lines.append(f"Problem: {note.problem}")

    tag_strings = build_zotero_tags(paper, note)
    item: dict[str, Any] = {
        "itemType": item_type,
        "title": paper.title,
        "creators": [split_author_name(a) for a in paper.authors] if paper.authors else [],
        "abstractNote": paper.abstract or "",
        "date": str(paper.year) if paper.year else "",
        "DOI": paper.doi or "",
        "url": paper.url or (f"https://arxiv.org/abs/{paper.arxiv_id}" if paper.arxiv_id else ""),
        "extra": "\n".join(extra_lines),
        "tags": [{"tag": t} for t in tag_strings],
    }

    if item_type == "preprint":
        item["repository"] = paper.venue or "arXiv"
        if paper.arxiv_id:
            item["archiveID"] = f"arXiv:{paper.arxiv_id}"
    else:
        item["publicationTitle"] = paper.venue or ("arXiv" if paper.arxiv_id else "")

    if collection_keys is not None and not connector_mode:
        item["collections"] = list(collection_keys)

    if connector_mode:
        item["id"] = paper.paper_id
        item["notes"] = [{"note": render_zotero_note_html(paper, note)}]
        item["attachments"] = []
        if paper.pdf_url:
            item["attachments"].append(
                {
                    "title": f"{paper.paper_id}.pdf",
                    "url": paper.pdf_url,
                    "mimeType": "application/pdf",
                }
            )

    return item


def export_zotero_rdf(
    papers_with_notes: list[tuple[Paper, ReadingNote | None]],
    out_path: str | Path,
    *,
    default_domain: str = "litagent",
) -> Path:
    """Export categorized papers, 2-level Collections, 4D tags, HTML notes, and PDFs to Zotero RDF."""
    ET.register_namespace("rdf", NS_RDF)
    ET.register_namespace("z", NS_Z)
    ET.register_namespace("dc", NS_DC)
    ET.register_namespace("dcterms", NS_DCTERMS)
    ET.register_namespace("bib", NS_BIB)
    ET.register_namespace("foaf", NS_FOAF)
    ET.register_namespace("link", NS_LINK)

    rdf = ET.Element(f"{{{NS_RDF}}}RDF")

    # Track 2-level collection tree: domain -> {id, problems: {problem: {id, items: [...]}}}
    collections: dict[str, dict[str, Any]] = {}
    col_counter = 0

    def ensure_collection(path_parts: list[str]) -> str:
        nonlocal col_counter
        dom = path_parts[0]
        if dom not in collections:
            col_counter += 1
            collections[dom] = {"id": f"#col_{col_counter}", "name": dom, "items": [], "children": {}}
        if len(path_parts) == 1:
            return collections[dom]["id"]
        prob = path_parts[1]
        children = collections[dom]["children"]
        if prob not in children:
            col_counter += 1
            children[prob] = {"id": f"#col_{col_counter}", "name": prob, "items": []}
        return children[prob]["id"]

    for idx, (paper, note) in enumerate(papers_with_notes, start=1):
        item_about = f"#item_{idx}"
        path_parts = collection_path(paper, note, default_domain=default_domain)
        ensure_collection(path_parts)
        if len(path_parts) == 1:
            collections[path_parts[0]]["items"].append(item_about)
        else:
            collections[path_parts[0]]["children"][path_parts[1]]["items"].append(item_about)

        art = ET.SubElement(rdf, f"{{{NS_BIB}}}Article", {f"{{{NS_RDF}}}about": item_about})
        ET.SubElement(art, f"{{{NS_Z}}}itemType").text = "journalArticle"
        ET.SubElement(art, f"{{{NS_DC}}}title").text = paper.title
        if paper.year:
            ET.SubElement(art, f"{{{NS_DC}}}date").text = str(paper.year)
        if paper.abstract:
            ET.SubElement(art, f"{{{NS_DCTERMS}}}abstract").text = paper.abstract

        if paper.venue or paper.doi:
            is_part = ET.SubElement(art, f"{{{NS_DCTERMS}}}isPartOf")
            journal = ET.SubElement(is_part, f"{{{NS_BIB}}}Journal")
            if paper.venue:
                ET.SubElement(journal, f"{{{NS_DC}}}title").text = paper.venue
            if paper.doi:
                ET.SubElement(journal, f"{{{NS_DC}}}identifier").text = f"DOI {paper.doi}"

        if paper.url:
            ident = ET.SubElement(art, f"{{{NS_DC}}}identifier")
            uri = ET.SubElement(ident, f"{{{NS_DCTERMS}}}URI")
            ET.SubElement(uri, f"{{{NS_RDF}}}value").text = paper.url

        if paper.authors:
            authors_el = ET.SubElement(art, f"{{{NS_BIB}}}authors")
            seq = ET.SubElement(authors_el, f"{{{NS_RDF}}}Seq")
            for author in paper.authors:
                li = ET.SubElement(seq, f"{{{NS_RDF}}}li")
                person = ET.SubElement(li, f"{{{NS_FOAF}}}Person")
                parsed = split_author_name(author)
                if "lastName" in parsed:
                    ET.SubElement(person, f"{{{NS_FOAF}}}surname").text = parsed["lastName"]
                    ET.SubElement(person, f"{{{NS_FOAF}}}givenName").text = parsed["firstName"]
                else:
                    ET.SubElement(person, f"{{{NS_FOAF}}}surname").text = parsed["name"]

        for tag in build_zotero_tags(paper, note):
            ET.SubElement(art, f"{{{NS_DC}}}subject").text = tag

        # Extra citation key & arXiv ID
        extra_bits = [f"Citation Key: {paper.paper_id}"]
        if paper.arxiv_id:
            extra_bits.append(f"arXiv: {paper.arxiv_id}")
        ET.SubElement(art, f"{{{NS_DC}}}description").text = "\n".join(extra_bits)

        # Child note
        note_about = f"#note_{idx}"
        ET.SubElement(art, f"{{{NS_DCTERMS}}}isReferencedBy", {f"{{{NS_RDF}}}resource": note_about})
        memo = ET.SubElement(rdf, f"{{{NS_BIB}}}Memo", {f"{{{NS_RDF}}}about": note_about})
        ET.SubElement(memo, f"{{{NS_RDF}}}value").text = render_zotero_note_html(paper, note)

        # Local PDF attachment (if present)
        if paper.local_pdf_path and Path(paper.local_pdf_path).is_file():
            att_about = f"#att_{idx}"
            ET.SubElement(art, f"{{{NS_LINK}}}link", {f"{{{NS_RDF}}}resource": att_about})
            att = ET.SubElement(rdf, f"{{{NS_Z}}}Attachment", {f"{{{NS_RDF}}}about": att_about})
            ET.SubElement(att, f"{{{NS_Z}}}itemType").text = "attachment"
            ET.SubElement(att, f"{{{NS_DC}}}title").text = f"{paper.paper_id}.pdf"
            ET.SubElement(att, f"{{{NS_LINK}}}type").text = "application/pdf"
            ET.SubElement(att, f"{{{NS_RDF}}}resource", {f"{{{NS_RDF}}}resource": Path(paper.local_pdf_path).resolve().as_uri()})

    # Emit 2-level Zotero Collection nodes
    for dom_info in collections.values():
        col_el = ET.SubElement(rdf, f"{{{NS_Z}}}Collection", {f"{{{NS_RDF}}}about": dom_info["id"]})
        ET.SubElement(col_el, f"{{{NS_DC}}}title").text = dom_info["name"]
        for item_ref in dom_info["items"]:
            ET.SubElement(col_el, f"{{{NS_DCTERMS}}}hasPart", {f"{{{NS_RDF}}}resource": item_ref})
        for child_info in dom_info["children"].values():
            ET.SubElement(col_el, f"{{{NS_DCTERMS}}}hasPart", {f"{{{NS_RDF}}}resource": child_info["id"]})
            child_el = ET.SubElement(rdf, f"{{{NS_Z}}}Collection", {f"{{{NS_RDF}}}about": child_info["id"]})
            ET.SubElement(child_el, f"{{{NS_DC}}}title").text = child_info["name"]
            for item_ref in child_info["items"]:
                ET.SubElement(child_el, f"{{{NS_DCTERMS}}}hasPart", {f"{{{NS_RDF}}}resource": item_ref})

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    ET.indent(rdf, space="  ")
    tree = ET.ElementTree(rdf)
    tree.write(out, encoding="utf-8", xml_declaration=True)
    return out
