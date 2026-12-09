from __future__ import annotations

import re

from ..zotero.client import ZoteroRecord

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def format_inline_numbers(numbers: list[int]) -> str:
    """Format 1-based citation numbers like `[1]`, `[1,2]`, `[1-3]`, `[1,3-5]`."""
    ordered = sorted(set(n for n in numbers if n >= 1))
    if not ordered:
        return ""
    ranges: list[str] = []
    start = prev = ordered[0]
    for num in ordered[1:]:
        if num == prev + 1:
            prev = num
            continue
        ranges.append(_fmt_range(start, prev))
        start = prev = num
    ranges.append(_fmt_range(start, prev))
    return "[" + ",".join(ranges) + "]"


def _fmt_range(start: int, end: int) -> str:
    if start == end:
        return str(start)
    if end == start + 1:
        return f"{start},{end}"
    return f"{start}-{end}"


def _format_author_gbt(name: str) -> str:
    cleaned = " ".join((name or "").split()).strip()
    if not cleaned:
        return ""
    if CJK_RE.search(cleaned):
        return cleaned
    if "," in cleaned:
        last, first = [p.strip() for p in cleaned.split(",", 1)]
        initials = "".join(part[0].upper() for part in first.replace("-", " ").split() if part)
        return f"{last.upper()} {initials}".strip()
    parts = cleaned.split(" ")
    if len(parts) == 1:
        return parts[0].upper()
    last = parts[-1].upper()
    initials = "".join(p[0].upper() for p in parts[:-1] if p)
    return f"{last} {initials}".strip()


def _format_author_ieee(name: str) -> str:
    cleaned = " ".join((name or "").split()).strip()
    if not cleaned:
        return ""
    if CJK_RE.search(cleaned):
        return cleaned
    if "," in cleaned:
        last, first = [p.strip() for p in cleaned.split(",", 1)]
        initials = " ".join(f"{part[0].upper()}." for part in first.replace("-", " ").split() if part)
        return f"{initials} {last}".strip()
    parts = cleaned.split(" ")
    if len(parts) == 1:
        return parts[0]
    last = parts[-1]
    initials = " ".join(f"{p[0].upper()}." for p in parts[:-1] if p)
    return f"{initials} {last}".strip()


def format_reference(index: int, record: ZoteroRecord, *, style: str = "gbt7714") -> str:
    """Format a numbered bibliography entry in GB/T 7714-2015 or IEEE style."""
    st = (style or "gbt7714").strip().lower()
    if st == "ieee":
        return _format_ieee(index, record)
    if st in ("gbt7714", "gb", "gb7714"):
        return _format_gbt7714(index, record)
    raise ValueError(f"Unsupported citation style: {style}. Use 'gbt7714' or 'ieee'.")


def _format_gbt7714(index: int, rec: ZoteroRecord) -> str:
    authors = [a for a in rec.authors if a.strip()]
    is_cjk = any(CJK_RE.search(a) for a in authors) or bool(CJK_RE.search(rec.title))
    if authors:
        shown = [_format_author_gbt(a) for a in authors[:3]]
        author_str = ", ".join(shown)
        if len(authors) > 3:
            author_str += "，等" if is_cjk else ", et al"
    else:
        author_str = "佚名" if is_cjk else "Anonymous"

    doc_type = "[EB/OL]" if (not rec.venue and rec.url) else "[J]"
    title = rec.title.rstrip(".")
    venue = rec.venue.strip() or ("arXiv" if rec.arxiv_id else "")
    year = str(rec.year) if rec.year else "n.d."

    parts = [f"[{index}] {author_str}. {title}{doc_type}."]
    if venue:
        parts.append(f"{venue}, {year}.")
    else:
        parts.append(f"{year}.")

    if rec.doi:
        parts.append(f"DOI: {rec.doi}.")
    elif rec.arxiv_id:
        parts.append(f"arXiv:{rec.arxiv_id}.")
    elif rec.url:
        parts.append(rec.url)
    return " ".join(parts)


def _format_ieee(index: int, rec: ZoteroRecord) -> str:
    authors = [a for a in rec.authors if a.strip()]
    if authors:
        if len(authors) > 3:
            author_str = ", ".join(_format_author_ieee(a) for a in authors[:3]) + ", et al."
        elif len(authors) == 2:
            author_str = f"{_format_author_ieee(authors[0])} and {_format_author_ieee(authors[1])}"
        elif len(authors) == 3:
            author_str = f"{_format_author_ieee(authors[0])}, {_format_author_ieee(authors[1])}, and {_format_author_ieee(authors[2])}"
        else:
            author_str = _format_author_ieee(authors[0])
    else:
        author_str = "Anonymous"

    title = rec.title.rstrip(".")
    venue = rec.venue.strip() or (f"arXiv:{rec.arxiv_id}" if rec.arxiv_id else "")
    year = str(rec.year) if rec.year else "n.d."

    segments = [f'[{index}] {author_str}, "{title},"']
    if venue:
        segments.append(f"{venue}, {year}")
    else:
        segments.append(year)
    entry = " ".join(segments)
    if rec.doi:
        entry += f", doi: {rec.doi}."
    elif rec.arxiv_id and "arXiv:" not in venue:
        entry += f", arXiv:{rec.arxiv_id}."
    else:
        entry += "."
    return entry
