from __future__ import annotations

import threading
import contextlib
import json
import sqlite3
from pathlib import Path
from typing import Iterable, Iterator

from .models import Paper, ReadingNote, normalize_arxiv_id, normalize_doi, normalize_title, utc_now_iso


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS papers (
    paper_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    norm_title TEXT NOT NULL,
    authors_json TEXT NOT NULL DEFAULT '[]',
    year INTEGER,
    venue TEXT NOT NULL DEFAULT '',
    abstract TEXT NOT NULL DEFAULT '',
    doi TEXT,
    arxiv_id TEXT,
    openalex_id TEXT,
    s2_id TEXT,
    url TEXT NOT NULL DEFAULT '',
    pdf_url TEXT NOT NULL DEFAULT '',
    citation_count INTEGER NOT NULL DEFAULT 0,
    is_open_access INTEGER NOT NULL DEFAULT 0,
    sources_json TEXT NOT NULL DEFAULT '[]',
    query_tags_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'candidate',
    relevance_score REAL NOT NULL DEFAULT 0.0,
    screen_reason TEXT NOT NULL DEFAULT '',
    local_pdf_path TEXT NOT NULL DEFAULT '',
    parsed_md_path TEXT NOT NULL DEFAULT '',
    note_md_path TEXT NOT NULL DEFAULT '',
    page_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_papers_doi ON papers(doi);
CREATE INDEX IF NOT EXISTS idx_papers_arxiv ON papers(arxiv_id);
CREATE INDEX IF NOT EXISTS idx_papers_norm_title ON papers(norm_title);
CREATE INDEX IF NOT EXISTS idx_papers_status ON papers(status);

CREATE TABLE IF NOT EXISTS notes (
    paper_id TEXT PRIMARY KEY,
    note_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(paper_id) REFERENCES papers(paper_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

STATUS_RANK = {
    "rejected": -1,
    "candidate": 0,
    "shortlisted": 1,
    "fetched": 2,
    "parsed": 3,
    "read": 4,
}


class LibraryStore:
    """SQLite-backed paper catalog + structured Markdown workspace."""

    def __init__(self, root: str | Path):
        self._session = threading.local()
        self.root = Path(root).resolve()
        self.raw_dir = self.root / "raw"
        self.parsed_dir = self.root / "parsed"
        self.figures_dir = self.parsed_dir / "figures"
        self.notes_dir = self.root / "notes"
        self.db_path = self.root / "library.db"
        self._ensure_layout()

    def _ensure_layout(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.raw_dir.mkdir(exist_ok=True)
        self.parsed_dir.mkdir(exist_ok=True)
        self.figures_dir.mkdir(exist_ok=True)
        self.notes_dir.mkdir(exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        active = getattr(self._session, "connection", None)
        if active is not None:
            yield active
            return
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextlib.contextmanager
    def transaction(self):
        """Serialize cooperating library operations across threads and processes."""
        if getattr(self._session, "connection", None) is not None:
            yield
            return
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._session.connection = conn
            try:
                yield
            finally:
                self._session.connection = None

    def set_meta(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO meta(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def get_meta(self, key: str, default: str = "") -> str:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else default

    def _row_to_paper(self, row: sqlite3.Row) -> Paper:
        return Paper(
            paper_id=row["paper_id"],
            title=row["title"],
            authors=json.loads(row["authors_json"] or "[]"),
            year=row["year"],
            venue=row["venue"],
            abstract=row["abstract"],
            doi=row["doi"],
            arxiv_id=row["arxiv_id"],
            openalex_id=row["openalex_id"],
            s2_id=row["s2_id"],
            url=row["url"],
            pdf_url=row["pdf_url"],
            citation_count=row["citation_count"],
            is_open_access=bool(row["is_open_access"]),
            sources=json.loads(row["sources_json"] or "[]"),
            query_tags=json.loads(row["query_tags_json"] or "[]"),
            status=row["status"],
            relevance_score=row["relevance_score"],
            screen_reason=row["screen_reason"],
            local_pdf_path=row["local_pdf_path"],
            parsed_md_path=row["parsed_md_path"],
            note_md_path=row["note_md_path"],
            page_count=row["page_count"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def find_existing(self, paper: Paper) -> Paper | None:
        doi = normalize_doi(paper.doi)
        arxiv_id = normalize_arxiv_id(paper.arxiv_id)
        norm_title = normalize_title(paper.title)
        with self._connect() as conn:
            if doi:
                row = conn.execute("SELECT * FROM papers WHERE doi = ?", (doi,)).fetchone()
                if row:
                    return self._row_to_paper(row)
            if arxiv_id:
                row = conn.execute("SELECT * FROM papers WHERE arxiv_id = ?", (arxiv_id,)).fetchone()
                if row:
                    return self._row_to_paper(row)
            row = conn.execute("SELECT * FROM papers WHERE paper_id = ?", (paper.paper_id,)).fetchone()
            if row:
                return self._row_to_paper(row)
            if norm_title:
                row = conn.execute("SELECT * FROM papers WHERE norm_title = ?", (norm_title,)).fetchone()
                if row:
                    return self._row_to_paper(row)
        return None

    def upsert_paper(self, paper: Paper) -> tuple[Paper, bool]:
        """Insert or merge paper metadata. Returns (saved_paper, is_new)."""
        paper.doi = normalize_doi(paper.doi)
        paper.arxiv_id = normalize_arxiv_id(paper.arxiv_id)
        existing = self.find_existing(paper)
        now = utc_now_iso()

        if existing:
            merged = self._merge_papers(existing, paper)
            merged.updated_at = now
            self._write_paper_row(merged)
            return merged, False

        paper.created_at = paper.created_at or now
        paper.updated_at = now
        self._write_paper_row(paper)
        return paper, True

    def _merge_papers(self, base: Paper, incoming: Paper) -> Paper:
        merged = Paper(**base.to_dict())
        if len(incoming.abstract) > len(merged.abstract):
            merged.abstract = incoming.abstract
        if len(incoming.authors) > len(merged.authors):
            merged.authors = incoming.authors
        if not merged.year and incoming.year:
            merged.year = incoming.year
        if not merged.venue and incoming.venue:
            merged.venue = incoming.venue
        if not merged.doi and incoming.doi:
            merged.doi = incoming.doi
        if not merged.arxiv_id and incoming.arxiv_id:
            merged.arxiv_id = incoming.arxiv_id
        if not merged.openalex_id and incoming.openalex_id:
            merged.openalex_id = incoming.openalex_id
        if not merged.s2_id and incoming.s2_id:
            merged.s2_id = incoming.s2_id
        if not merged.url and incoming.url:
            merged.url = incoming.url
        if not merged.pdf_url and incoming.pdf_url:
            merged.pdf_url = incoming.pdf_url
        merged.citation_count = max(merged.citation_count, incoming.citation_count)
        merged.is_open_access = merged.is_open_access or incoming.is_open_access
        merged.sources = sorted(set(merged.sources) | set(incoming.sources))
        merged.query_tags = sorted(set(merged.query_tags) | set(incoming.query_tags))
        if incoming.relevance_score > merged.relevance_score:
            merged.relevance_score = incoming.relevance_score
        if incoming.screen_reason and not merged.screen_reason:
            merged.screen_reason = incoming.screen_reason
        if incoming.local_pdf_path:
            merged.local_pdf_path = incoming.local_pdf_path
        if incoming.parsed_md_path:
            merged.parsed_md_path = incoming.parsed_md_path
        if incoming.note_md_path:
            merged.note_md_path = incoming.note_md_path
        if incoming.page_count > merged.page_count:
            merged.page_count = incoming.page_count
        # Never regress status automatically on search re-upsert
        if STATUS_RANK.get(incoming.status, 0) > STATUS_RANK.get(merged.status, 0):
            merged.status = incoming.status
        return merged

    def _write_paper_row(self, paper: Paper) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO papers (
                    paper_id, title, norm_title, authors_json, year, venue, abstract,
                    doi, arxiv_id, openalex_id, s2_id, url, pdf_url, citation_count,
                    is_open_access, sources_json, query_tags_json, status,
                    relevance_score, screen_reason, local_pdf_path, parsed_md_path,
                    note_md_path, page_count, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(paper_id) DO UPDATE SET
                    title = excluded.title,
                    norm_title = excluded.norm_title,
                    authors_json = excluded.authors_json,
                    year = excluded.year,
                    venue = excluded.venue,
                    abstract = excluded.abstract,
                    doi = excluded.doi,
                    arxiv_id = excluded.arxiv_id,
                    openalex_id = excluded.openalex_id,
                    s2_id = excluded.s2_id,
                    url = excluded.url,
                    pdf_url = excluded.pdf_url,
                    citation_count = excluded.citation_count,
                    is_open_access = excluded.is_open_access,
                    sources_json = excluded.sources_json,
                    query_tags_json = excluded.query_tags_json,
                    status = excluded.status,
                    relevance_score = excluded.relevance_score,
                    screen_reason = excluded.screen_reason,
                    local_pdf_path = excluded.local_pdf_path,
                    parsed_md_path = excluded.parsed_md_path,
                    note_md_path = excluded.note_md_path,
                    page_count = excluded.page_count,
                    updated_at = excluded.updated_at
                """,
                (
                    paper.paper_id,
                    paper.title,
                    normalize_title(paper.title),
                    json.dumps(paper.authors, ensure_ascii=False),
                    paper.year,
                    paper.venue,
                    paper.abstract,
                    paper.doi,
                    paper.arxiv_id,
                    paper.openalex_id,
                    paper.s2_id,
                    paper.url,
                    paper.pdf_url,
                    paper.citation_count,
                    1 if paper.is_open_access else 0,
                    json.dumps(paper.sources, ensure_ascii=False),
                    json.dumps(paper.query_tags, ensure_ascii=False),
                    paper.status,
                    paper.relevance_score,
                    paper.screen_reason,
                    paper.local_pdf_path,
                    paper.parsed_md_path,
                    paper.note_md_path,
                    paper.page_count,
                    paper.created_at,
                    paper.updated_at,
                ),
            )

    def get_paper(self, paper_id: str) -> Paper | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM papers WHERE paper_id = ?", (paper_id,)).fetchone()
            return self._row_to_paper(row) if row else None

    def update_status(
        self,
        paper_ids: Iterable[str],
        status: str,
        reason: str | None = None,
        score: float | None = None,
    ) -> int:
        now = utc_now_iso()
        updated = 0
        with self._connect() as conn:
            for pid in paper_ids:
                fields = ["status = ?", "updated_at = ?"]
                params: list[object] = [status, now]
                if reason is not None:
                    fields.append("screen_reason = ?")
                    params.append(reason)
                if score is not None:
                    fields.append("relevance_score = ?")
                    params.append(score)
                params.append(pid)
                cur = conn.execute(
                    f"UPDATE papers SET {', '.join(fields)} WHERE paper_id = ?",
                    params,
                )
                updated += cur.rowcount
        return updated

    def list_papers(
        self,
        statuses: list[str] | None = None,
        limit: int | None = None,
        order_by: str = "score",
    ) -> list[Paper]:
        sql = "SELECT * FROM papers"
        params: list[object] = []
        if statuses:
            placeholders = ",".join("?" for _ in statuses)
            sql += f" WHERE status IN ({placeholders})"
            params.extend(statuses)

        if order_by == "citations":
            sql += " ORDER BY citation_count DESC, year DESC"
        elif order_by == "year":
            sql += " ORDER BY year DESC, citation_count DESC"
        elif order_by == "updated":
            sql += " ORDER BY updated_at DESC"
        else:
            sql += " ORDER BY relevance_score DESC, citation_count DESC, year DESC"

        if limit:
            sql += " LIMIT ?"
            params.append(limit)

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [self._row_to_paper(r) for r in rows]

    def status_counts(self) -> dict[str, int]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) as cnt FROM papers GROUP BY status"
            ).fetchall()
            return {r["status"]: r["cnt"] for r in rows}

    def save_note(self, note: ReadingNote) -> None:
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO notes(paper_id, note_json, updated_at) VALUES(?, ?, ?)
                ON CONFLICT(paper_id) DO UPDATE SET
                    note_json = excluded.note_json,
                    updated_at = excluded.updated_at
                """,
                (note.paper_id, json.dumps(note.to_dict(), ensure_ascii=False), now),
            )

    def get_note(self, paper_id: str) -> ReadingNote | None:
        with self._connect() as conn:
            row = conn.execute("SELECT note_json FROM notes WHERE paper_id = ?", (paper_id,)).fetchone()
            if not row:
                return None
            return ReadingNote.from_dict(json.loads(row["note_json"]))

    def list_notes(self) -> dict[str, ReadingNote]:
        with self._connect() as conn:
            rows = conn.execute("SELECT paper_id, note_json FROM notes").fetchall()
            return {
                r["paper_id"]: ReadingNote.from_dict(json.loads(r["note_json"]))
                for r in rows
            }
