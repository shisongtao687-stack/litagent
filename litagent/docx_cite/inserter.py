from __future__ import annotations

from copy import deepcopy
from bisect import bisect_left
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt
from docx.text.paragraph import Paragraph

from ..zotero.client import ZoteroRecord
from .formatter import format_inline_numbers, format_reference

PLACEHOLDER_RE = re.compile(r"\[\[cite:([^\[\]\0]+)\]\]")
MANIFEST_PREFIX = "LITAGENT_CITE_V1:"
BOOKMARK_PREFIX = "_litcite_"
MAX_CITATION_KEYS = 1000
REF_BOOKMARK_NAME = "_litagent_references_start"

ResolverFn = Callable[[str], ZoteroRecord | None]


@dataclass
class CitationResult:
    output_path: str
    style: str
    citation_count: int
    references: list[dict[str, object]] = field(default_factory=list)
    missing_keys: list[str] = field(default_factory=list)


def _load_manifest(doc: Document) -> dict[str, list[str]]:
    raw = (doc.core_properties.comments or "").strip()
    idx = raw.find(MANIFEST_PREFIX)
    if idx == -1:
        return {}
    try:
        data = json.loads(raw[idx + len(MANIFEST_PREFIX) :].splitlines()[0])
        if isinstance(data, dict):
            return {str(k): [str(x) for x in v] for k, v in data.items() if isinstance(v, list)}
    except Exception:
        pass
    return {}


def _save_manifest(doc: Document, manifest: dict[str, list[str]]) -> None:
    existing = (doc.core_properties.comments or "").strip()
    kept_lines = [ln for ln in existing.splitlines() if not ln.startswith(MANIFEST_PREFIX)]
    kept_lines.append(MANIFEST_PREFIX + json.dumps(manifest, ensure_ascii=False, separators=(",", ":")))
    # A multi-citation manifest can exceed python-docx's 255-character setter
    # limit. Keep the same dc:description XML so existing files still round-trip.
    doc.core_properties._element.get_or_add_description().text = "\n".join(kept_lines)


def _next_bookmark_id(doc: Document) -> int:
    max_id = 100
    for el in doc.element.iter(qn("w:bookmarkStart")):
        val = el.get(qn("w:id"))
        if val and val.isdigit():
            max_id = max(max_id, int(val))
    return max_id + 1


def _make_superscript_run_xml(text: str, template_rPr=None) -> OxmlElement:
    r = OxmlElement("w:r")
    rPr = OxmlElement("w:rPr")
    has_fonts = False
    if template_rPr is not None:
        # Preserve font family/size from surrounding run if present
        for tag in ("w:rFonts", "w:sz", "w:szCs"):
            child = template_rPr.find(qn(tag))
            if child is not None:
                rPr.append(deepcopy(child))
                if tag == "w:rFonts":
                    has_fonts = True
    if not has_fonts:
        rFonts = OxmlElement("w:rFonts")
        rFonts.set(qn("w:ascii"), "Times New Roman")
        rFonts.set(qn("w:hAnsi"), "Times New Roman")
        rFonts.set(qn("w:cs"), "Times New Roman")
        rPr.append(rFonts)
    vert = OxmlElement("w:vertAlign")
    vert.set(qn("w:val"), "superscript")
    rPr.append(vert)
    r.append(rPr)
    t = OxmlElement("w:t")
    t.text = text
    r.append(t)
    return r


def _wrap_with_bookmark(run_el: OxmlElement, bm_id: int, bm_name: str) -> list[OxmlElement]:
    start = OxmlElement("w:bookmarkStart")
    start.set(qn("w:id"), str(bm_id))
    start.set(qn("w:name"), bm_name)
    end = OxmlElement("w:bookmarkEnd")
    end.set(qn("w:id"), str(bm_id))
    return [start, run_el, end]


def _iter_all_paragraphs(doc: Document):
    # Physical XML visits each merged cell once, including nested tables.
    for element in doc.element.body.iter(qn("w:p")):
        yield Paragraph(element, doc)


def _has_legacy_hanging_indent(element) -> bool:
    ppr = element.find(qn("w:pPr"))
    if ppr is None:
        return False
    ind = ppr.find(qn("w:ind"))
    return ind is not None and ind.get(qn("w:hanging")) == "420"


def _iter_paragraph_bookmarks(p_el):
    skip_tags = (qn("w:drawing"), qn("w:pict"), qn("w:p"), qn("w:tbl"))
    for child in p_el:
        if child.tag == qn("w:bookmarkStart"):
            yield child
        elif child.tag not in skip_tags:
            yield from _iter_paragraph_bookmarks(child)


def _strip_existing_references_section(doc, manifest=None):
    body = doc.element.body
    children = list(body)
    for i, element in enumerate(children):
        marker = next((bm for bm in element.iter(qn("w:bookmarkStart")) if bm.get(qn("w:name")) in
                       (REF_BOOKMARK_NAME, "_litcite_refs_start")), None)
        if marker is None:
            continue
        end_id = marker.get(qn("w:id"))
        for j in range(i, len(children)):
            if any(bm.get(qn("w:id")) == end_id for bm in children[j].iter(qn("w:bookmarkEnd"))):
                break
        else:
            j = i
        if j == i:
            # Legacy single-paragraph start marker: bound removal strictly by the distinct
            # citation keys recorded in the document manifest so a user appendix with the next
            # number and matching hanging indent is never deleted.
            max_entries = len({k for keys in (manifest or {}).values() for k in keys if k})
            if max_entries == 0:
                return None
            while (j - i) < max_entries and j + 1 < len(children):
                entry = children[j + 1]
                if entry.tag != qn("w:p") or not _has_legacy_hanging_indent(entry):
                    break
                if not Paragraph(entry, doc).text.startswith(f"[{j-i+1}] "):
                    break
                j += 1
        following = children[j + 1] if j + 1 < len(children) else None
        for item in children[i:j+1]:
            body.remove(item)
        return following


def _layout(paragraph, manifest=None, *, mask_managed=False):
    parts = []
    spans = []
    managed_ranges = []
    container_ranges = []
    offset = 0
    active_managed: dict[str, int] = {}
    skip_tags = (
        qn("w:pPr"),
        qn("w:rPr"),
        qn("w:del"),
        qn("w:moveFrom"),
        qn("w:drawing"),
        qn("w:pict"),
        qn("w:p"),
        qn("w:tbl"),
        qn("w:instrText"),
        qn("w:fldChar"),
    )

    def _visit(parent, container):
        nonlocal offset
        for child in parent:
            tag = child.tag
            if tag in skip_tags:
                continue
            if tag == qn("w:bookmarkStart"):
                bm_name = child.get(qn("w:name"))
                bm_id = child.get(qn("w:id"))
                if manifest is not None and bm_name in manifest and bm_id is not None:
                    active_managed[bm_id] = offset
                continue
            if tag == qn("w:bookmarkEnd"):
                bm_id = child.get(qn("w:id"))
                if bm_id in active_managed:
                    bm_start = active_managed.pop(bm_id)
                    if offset > bm_start:
                        managed_ranges.append((bm_start, offset))
                continue
            if tag == qn("w:r"):
                managed = bool(active_managed)
                for node in child:
                    if node.tag == qn("w:t"):
                        value = node.text or ""
                    elif node.tag == qn("w:tab"):
                        value = "\t"
                    elif node.tag in (qn("w:br"), qn("w:cr")):
                        value = "\n"
                    else:
                        continue
                    if value:
                        parts.append("\0" * len(value) if (mask_managed and managed) else value)
                        spans.append((offset, offset + len(value), node, managed, container))
                        offset += len(value)
                continue
            # Inline wrapper containers (e.g., w:hyperlink, w:sdt, w:smartTag, w:ins)
            c_start = offset
            sub_container = container if container is not None else child
            _visit(child, sub_container)
            if container is None and offset > c_start:
                container_ranges.append((c_start, offset, child))

    _visit(paragraph._p, None)
    for bm_start in active_managed.values():
        if offset > bm_start:
            managed_ranges.append((bm_start, offset))
    return "".join(parts), spans, managed_ranges, container_ranges


def _splice(spans, start, end, nodes, *, container_end_el=None):
    if start == end and container_end_el is not None:
        position = container_end_el
        for child in nodes:
            position.addnext(child)
            position = child
        return
    # Work right-to-left so original offsets before this slice stay valid.
    index = bisect_left(spans, end, key=lambda span: span[1])
    pivot = spans[index][2]
    run = pivot.getparent()
    tail = OxmlElement("w:r")
    if run.rPr is not None:
        tail.append(deepcopy(run.rPr))
    for child in list(run)[run.index(pivot)+1:]:
        tail.append(child)
    for i in range(index, -1, -1):
        left, right, node, _, _ = spans[i]
        if right <= start and node is not pivot:
            break
        if node.tag == qn("w:t"):
            value = node.text or ""
            if node is pivot and value[end-left:]:
                suffix = deepcopy(node)
                suffix.text = value[end-left:]
                suffix.set(qn("xml:space"), "preserve")
                tail.insert(1 if tail.rPr is not None else 0, suffix)
            node.text = value[:max(0, start-left)]
            node.set(qn("xml:space"), "preserve")
        elif start < right and left < end:
            node.getparent().remove(node)
    if nodes[1].rPr is not None and run.rPr is not None:
        for tag in ("w:rFonts", "w:sz", "w:szCs"):
            prop = run.rPr.find(qn(tag))
            if prop is not None:
                existing = nodes[1].rPr.find(qn(tag))
                if existing is not None:
                    nodes[1].rPr.remove(existing)
                nodes[1].rPr.insert(0, deepcopy(prop))
    has_tail_content = any(ch.tag != qn("w:rPr") for ch in tail)
    position = run
    if start == end and not has_tail_content:
        # Inserting immediately after an existing citation must leave its bookmark closed.
        while True:
            after = position.getnext()
            if after is not None and after.tag == qn("w:bookmarkEnd"):
                position = after
            else:
                break
    to_insert = [*nodes, tail] if has_tail_content else list(nodes)
    for child in to_insert:
        position.addnext(child)
        position = child


def _compile_document_citations(doc, resolver, *, style="gbt7714", heading="參考文獻",
                                insertion=None):
    manifest = _load_manifest(doc)
    following = _strip_existing_references_section(doc, manifest=manifest)
    bm_id = _next_bookmark_id(doc)
    ordered_refs = []
    missing_keys = {}
    key_to_num = {}
    new_manifest = {}
    inserted = False
    occurrences = 0

    def slot(keys):
        nonlocal bm_id
        name = f"{BOOKMARK_PREFIX}{bm_id}"
        manifest[name] = keys
        nodes = _wrap_with_bookmark(_make_superscript_run_xml(""), bm_id, name)
        bm_id += 1
        return nodes

    for paragraph in _iter_all_paragraphs(doc):
        if insertion and not inserted:
            text, spans, managed_ranges, container_ranges = _layout(paragraph, manifest, mask_managed=False)
            anchor, keys = insertion
            pos = text.find(anchor)
            if pos >= 0:
                end = pos + len(anchor)
                for bm_start, bm_end in managed_ranges:
                    if bm_start < end < bm_end:
                        raise ValueError("Anchor text splits an existing citation")
                container_end_el = None
                for c_start, c_end, c_el in container_ranges:
                    if c_start < end < c_end:
                        raise ValueError("Anchor text splits an inline container")
                    if end == c_end:
                        container_end_el = c_el
                _splice(spans, end, end, slot(keys), container_end_el=container_end_el)
                inserted = True
        text, spans, _, container_ranges = _layout(paragraph, manifest, mask_managed=True)
        matches = []
        for match in PLACEHOLDER_RE.finditer(text):
            if occurrences + len(matches) >= MAX_CITATION_KEYS:
                raise ValueError("Document citation limit exceeded")
            matches.append(match)
        for match in reversed(matches):
            if match.group(1).count(",") >= MAX_CITATION_KEYS:
                raise ValueError("Document citation limit exceeded")
            m_start, m_end = match.start(), match.end()
            for c_start, c_end, _ in container_ranges:
                if (m_start < c_start < m_end) or (m_start < c_end < m_end):
                    raise ValueError("Citation placeholder crosses an inline container boundary")
            keys = [k.strip() for k in match.group(1).split(",") if k.strip()]
            _splice(spans, m_start, m_end, slot(keys))
        for marker in _iter_paragraph_bookmarks(paragraph._p):
            name = marker.get(qn("w:name"))
            if name not in manifest:
                continue
            keys = manifest[name]
            occurrences += max(1, len(keys))
            if occurrences > MAX_CITATION_KEYS:
                raise ValueError("Document citation limit exceeded")
            run = marker.getnext()
            if run is None or run.tag != qn("w:r"):
                continue
            nums = []
            for key in keys:
                if key not in key_to_num:
                    record = resolver(key)
                    if record is None:
                        missing_keys[key] = None
                        continue
                    number = len(ordered_refs) + 1
                    ordered_refs.append((number, key, record))
                    key_to_num[key] = number
                nums.append(key_to_num[key])
            value = format_inline_numbers(nums) if nums else "[[cite:" + ",".join(keys) + "]]"
            run.text = value
            new_manifest[name] = keys
    if insertion and not inserted:
        raise ValueError("Anchor text not found in document:")

    # Append end-of-document References section if any citations were resolved
    if ordered_refs:
        h_para = doc.add_heading(heading, level=1)
        bm_start = OxmlElement("w:bookmarkStart")
        bm_start.set(qn("w:id"), str(bm_id))
        bm_start.set(qn("w:name"), REF_BOOKMARK_NAME)
        bm_end = OxmlElement("w:bookmarkEnd")
        bm_end.set(qn("w:id"), str(bm_id))
        h_para._p.insert_element_before(bm_start, "w:r")
        if following is not None:
            following.addprevious(h_para._p)


        for num, _, rec in ordered_refs:
            entry_text = format_reference(num, rec, style=style)
            ref_p = doc.add_paragraph()
            ref_p.paragraph_format.left_indent = Pt(21)
            ref_p.paragraph_format.first_line_indent = Pt(-21)
            ref_p.paragraph_format.space_after = Pt(4)
            run = ref_p.add_run(entry_text)
            run.font.size = Pt(10.5)
            if following is not None:
                following.addprevious(ref_p._p)

        ref_p._p.append(bm_end)

    _save_manifest(doc, new_manifest)
    return ordered_refs, list(missing_keys)


def render_citations_docx(
    input_docx: str | Path,
    output_docx: str | Path,
    resolver: ResolverFn,
    *,
    style: str = "gbt7714",
    heading: str = "參考文獻",
) -> CitationResult:
    """Compile all `[[cite:key1,key2]]` placeholders in a `.docx` into superscript `[1]` + References."""
    src = Path(input_docx)
    if not src.is_file():
        raise FileNotFoundError(f"Word document not found: {src}")
    doc = Document(str(src))
    ordered_refs, missing = _compile_document_citations(doc, resolver, style=style, heading=heading)

    out = Path(output_docx)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out))
    return CitationResult(
        output_path=str(out),
        style=style,
        citation_count=len(ordered_refs),
        references=[
            {
                "number": num,
                "key": key,
                "title": rec.title,
                "formatted": format_reference(num, rec, style=style),
            }
            for num, key, rec in ordered_refs
        ],
        missing_keys=missing,
    )


def insert_citation_after(
    input_docx: str | Path,
    after_text: str,
    keys: list[str],
    resolver: ResolverFn,
    *,
    output_docx: str | Path | None = None,
    style: str = "gbt7714",
    heading: str = "參考文獻",
) -> CitationResult:
    """Insert a superscript `[N]` citation right after `after_text` and renumber the whole document."""
    src = Path(input_docx)
    if not src.is_file():
        raise FileNotFoundError(f"Word document not found: {src}")
    if not after_text:
        raise ValueError("after_text must be non-empty")
    clean_keys = [k.strip() for k in keys if k.strip()]
    if not clean_keys:
        raise ValueError("At least one citation key is required")

    doc = Document(str(src))
    ordered_refs, missing = _compile_document_citations(
        doc, resolver, style=style, heading=heading, insertion=(after_text, clean_keys))
    out = Path(output_docx) if output_docx else src
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out))
    return CitationResult(
        output_path=str(out),
        style=style,
        citation_count=len(ordered_refs),
        references=[
            {
                "number": num,
                "key": key,
                "title": rec.title,
                "formatted": format_reference(num, rec, style=style),
            }
            for num, key, rec in ordered_refs
        ],
        missing_keys=missing,
    )
