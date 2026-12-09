from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any


VALID_STATUSES = (
    "candidate",
    "shortlisted",
    "fetched",
    "parsed",
    "read",
    "rejected",
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def normalize_doi(doi: str | None) -> str | None:
    if not doi:
        return None
    cleaned = doi.strip()
    cleaned = re.sub(r"^https?://(dx\.)?doi\.org/", "", cleaned, flags=re.IGNORECASE)
    cleaned = cleaned.strip().rstrip(".")
    return cleaned.lower() or None


def normalize_arxiv_id(arxiv_id: str | None) -> str | None:
    if not arxiv_id:
        return None
    cleaned = arxiv_id.strip()
    cleaned = re.sub(r"^https?://arxiv\.org/(abs|pdf)/", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\.pdf$", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"^arxiv:", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"v\d+$", "", cleaned, flags=re.IGNORECASE)
    return cleaned.strip() or None


def normalize_title(title: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", title.lower())


def make_paper_id(
    title: str,
    year: int | None = None,
    authors: list[str] | None = None,
    doi: str | None = None,
    arxiv_id: str | None = None,
) -> str:
    """Create a readable, deterministic citation-style ID like `vaswani2017_a1b2c3`."""
    surname = "paper"
    if authors:
        first_author = authors[0].strip()
        if "," in first_author:
            candidate = first_author.split(",", 1)[0].strip()
        else:
            parts = first_author.split()
            candidate = parts[-1] if parts else "paper"
        ascii_slug = re.sub(r"[^a-z0-9]+", "", candidate.lower())
        if ascii_slug:
            surname = ascii_slug[:16]

    year_part = str(year) if year else "nd"
    seed = normalize_doi(doi) or normalize_arxiv_id(arxiv_id) or normalize_title(title)
    short_hash = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:6]
    return f"{surname}{year_part}_{short_hash}"


@dataclass
class Paper:
    paper_id: str
    title: str
    authors: list[str] = field(default_factory=list)
    year: int | None = None
    venue: str = ""
    abstract: str = ""
    doi: str | None = None
    arxiv_id: str | None = None
    openalex_id: str | None = None
    s2_id: str | None = None
    url: str = ""
    pdf_url: str = ""
    citation_count: int = 0
    is_open_access: bool = False
    sources: list[str] = field(default_factory=list)
    query_tags: list[str] = field(default_factory=list)
    status: str = "candidate"
    relevance_score: float = 0.0
    screen_reason: str = ""
    local_pdf_path: str = ""
    parsed_md_path: str = ""
    note_md_path: str = ""
    page_count: int = 0
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Paper":
        valid_keys = cls.__dataclass_fields__.keys()
        filtered = {k: v for k, v in data.items() if k in valid_keys}
        return cls(**filtered)

    def bibtex_key(self) -> str:
        return re.sub(r"[^a-zA-Z0-9_]+", "", self.paper_id)

    def to_bibtex(self) -> str:
        entry_type = "article" if self.venue else "misc"
        key = self.bibtex_key()
        author_str = " and ".join(self.authors) if self.authors else "Unknown"
        lines = [f"@{entry_type}{{{key},"]
        lines.append(f"  title = {{{_escape_bibtex(self.title)}}},")
        lines.append(f"  author = {{{_escape_bibtex(author_str)}}},")
        if self.year:
            lines.append(f"  year = {{{self.year}}},")
        if self.venue:
            field_name = "journal" if entry_type == "article" else "howpublished"
            lines.append(f"  {field_name} = {{{_escape_bibtex(self.venue)}}},")
        if self.doi:
            lines.append(f"  doi = {{{self.doi}}},")
        if self.arxiv_id:
            lines.append(f"  eprint = {{{self.arxiv_id}}},")
            lines.append("  archivePrefix = {arXiv},")
        if self.url:
            lines.append(f"  url = {{{self.url}}},")
        lines.append("}")
        return "\n".join(lines)


def _escape_bibtex(value: str) -> str:
    return value.replace("{", "\\{").replace("}", "\\}").replace("\n", " ").strip()


@dataclass
class ReadingNote:
    paper_id: str
    tldr: str = ""
    domain: str = ""
    problem: str = ""
    technology: list[str] = field(default_factory=list)
    method: list[str] = field(default_factory=list)
    research_problem: str = ""
    methodology: str = ""
    datasets_or_setup: str = ""
    key_findings: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    notable_quotes: list[str] = field(default_factory=list)
    relevance_to_topic: str = ""
    tags: list[str] = field(default_factory=list)
    rating: int = 0  # 1-5
    reader_model: str = "agent"
    created_at: str = field(default_factory=utc_now_iso)

    def taxonomy_tags(self) -> list[str]:
        """Generate structured 4-dimension Zotero tags (`domain:`, `problem:`, `tech:`, `method:`)."""
        out: list[str] = []
        if self.domain.strip():
            out.append(f"domain:{self.domain.strip()}")
        if self.problem.strip():
            out.append(f"problem:{self.problem.strip()}")
        for tech in self.technology:
            if str(tech).strip():
                out.append(f"tech:{str(tech).strip()}")
        for meth in self.method:
            if str(meth).strip():
                out.append(f"method:{str(meth).strip()}")
        return list(dict.fromkeys(out))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ReadingNote":
        valid_keys = cls.__dataclass_fields__.keys()
        filtered = {k: v for k, v in data.items() if k in valid_keys}
        return cls(**filtered)
