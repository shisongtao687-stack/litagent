from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
import urllib.parse
import uuid
from contextlib import contextmanager
from threading import Lock
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

if os.name == "nt":
    import msvcrt
else:
    import fcntl

from ..models import Paper, ReadingNote, normalize_arxiv_id, normalize_doi, normalize_title
from ..sources.http_client import get_json, request_bytes
from ..storage import LibraryStore
from .mapper import (
    collection_path,
    export_zotero_rdf,
    paper_to_zotero_item,
    render_zotero_note_html,
)


_WEB_LOCKS = {}
_WEB_LOCK_GUARD = Lock()


@contextmanager
def _zotero_web_lock(base: str, timeout: float = 30.0):
    """Serialize Zotero Web API check-then-write across threads and processes for `base`."""
    with _WEB_LOCK_GUARD:
        mem_lock = _WEB_LOCKS.setdefault(base, Lock())
    digest = hashlib.sha256(base.encode("utf-8")).hexdigest()[:24]
    lock_path = Path(tempfile.gettempdir()) / f".litagent_zotero_web_{digest}.lock"
    with mem_lock:
        fh = open(lock_path, "a+b")
        try:
            fh.seek(0)
            if os.fstat(fh.fileno()).st_size == 0:
                fh.write(b"0")
                fh.flush()
            deadline = time.monotonic() + timeout
            while True:
                try:
                    fh.seek(0)
                    if os.name == "nt":
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out waiting for Zotero sync lock: {lock_path}")
                    time.sleep(0.01)
            try:
                yield
            finally:
                try:
                    fh.seek(0)
                    if os.name == "nt":
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
        finally:
            fh.close()


def _extract_write_key(resp: dict[str, Any], label: str) -> str:
    if not isinstance(resp, dict) or resp.get("failed"):
        raise RuntimeError(f"Zotero {label} creation failed")
    key = str((resp.get("successful") or {}).get("0", {}).get("key") or "")
    if not key:
        raise RuntimeError(f"Zotero {label} creation failed")
    return key


def _pages(url, **kwargs):
    size = 100
    for start in range(0, 1000000, size):
        page = get_json(url, params={"limit": size, "start": start}, **kwargs)
        yield from page
        if len(page) < size:
            return
    raise ValueError("Zotero pagination limit exceeded")


@dataclass(frozen=True)
class ZoteroConfig:
    local_url: str = field(default_factory=lambda: os.environ.get("ZOTERO_LOCAL_URL", "http://127.0.0.1:23119").rstrip("/"))
    web_url: str = field(default_factory=lambda: os.environ.get("ZOTERO_WEB_URL", "https://api.zotero.org").rstrip("/"))
    api_key: str = field(default_factory=lambda: os.environ.get("ZOTERO_API_KEY", "").strip(), repr=False)
    user_id: str = field(default_factory=lambda: os.environ.get("ZOTERO_USER_ID", "").strip())
    timeout: int = 15

    @property
    def has_web_api(self) -> bool:
        return bool(self.api_key and self.user_id)


@dataclass
class ZoteroRecord:
    key: str
    citation_key: str
    title: str
    authors: list[str] = field(default_factory=list)
    year: int | None = None
    venue: str = ""
    doi: str | None = None
    arxiv_id: str | None = None
    url: str = ""
    abstract: str = ""
    domain: str = ""
    problem: str = ""
    technology: list[str] = field(default_factory=list)
    method: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    collections: list[str] = field(default_factory=list)
    notes_text: str = ""
    source: str = "zotero_local"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _strip_html(raw_html: str) -> str:
    text = re.sub(r"<[^>]+>", " ", raw_html or "")
    return re.sub(r"\s+", " ", text).strip()


def _parse_extra_field(extra: str, key: str) -> str:
    m = re.search(rf"^{re.escape(key)}\s*:\s*(.+)$", extra or "", flags=re.IGNORECASE | re.MULTILINE)
    return m.group(1).strip() if m else ""


def _parse_year(date_str: str) -> int | None:
    m = re.search(r"\b(19\d{2}|20\d{2})\b", date_str or "")
    return int(m.group(1)) if m else None


def _zotero_item_to_record(
    raw: dict[str, Any],
    *,
    collection_names: dict[str, str],
    notes_by_parent: dict[str, list[str]],
    source: str,
) -> ZoteroRecord:
    data = raw.get("data") or raw
    key = str(raw.get("key") or data.get("key") or "")
    extra = str(data.get("extra") or "")
    citation_key = str(data.get("citationKey") or "").strip() or _parse_extra_field(extra, "Citation Key") or key
    arxiv_raw = _parse_extra_field(extra, "arXiv") or str(data.get("archiveID") or "")
    arxiv_id = normalize_arxiv_id(arxiv_raw) if "arxiv" in arxiv_raw.lower() or re.match(r"^\d{4}\.\d{4,5}", arxiv_raw) else None

    authors: list[str] = []
    for c in data.get("creators") or []:
        if not isinstance(c, dict):
            continue
        if c.get("name"):
            authors.append(str(c["name"]).strip())
        else:
            full = " ".join(p for p in (c.get("firstName"), c.get("lastName")) if p).strip()
            if full:
                authors.append(full)

    raw_tags = [str(t.get("tag") if isinstance(t, dict) else t).strip() for t in (data.get("tags") or [])]
    raw_tags = [t for t in raw_tags if t]

    domain = _parse_extra_field(extra, "Domain")
    problem = _parse_extra_field(extra, "Problem")
    technology: list[str] = []
    method: list[str] = []
    for t in raw_tags:
        low = t.lower()
        if low.startswith("domain:") and not domain:
            domain = t.split(":", 1)[1].strip()
        elif low.startswith("problem:") and not problem:
            problem = t.split(":", 1)[1].strip()
        elif low.startswith("tech:"):
            technology.append(t.split(":", 1)[1].strip())
        elif low.startswith("method:"):
            method.append(t.split(":", 1)[1].strip())

    col_keys = data.get("collections") or []
    col_labels = [collection_names.get(ck, ck) for ck in col_keys]
    notes_text = "\n\n".join(notes_by_parent.get(key, []))

    return ZoteroRecord(
        key=key,
        citation_key=citation_key,
        title=str(data.get("title") or "").strip(),
        authors=authors,
        year=_parse_year(str(data.get("date") or "")),
        venue=str(data.get("publicationTitle") or data.get("repository") or data.get("proceedingsTitle") or "").strip(),
        doi=normalize_doi(data.get("DOI")),
        arxiv_id=arxiv_id,
        url=str(data.get("url") or "").strip(),
        abstract=str(data.get("abstractNote") or "").strip(),
        domain=domain,
        problem=problem,
        technology=list(dict.fromkeys(technology)),
        method=list(dict.fromkeys(method)),
        tags=raw_tags,
        collections=col_labels,
        notes_text=notes_text,
        source=source,
    )


def _paper_to_record(paper: Paper, note: ReadingNote | None) -> ZoteroRecord:
    tags = note.taxonomy_tags() + (note.tags if note else []) if note else []
    notes_parts: list[str] = []
    if note:
        if note.tldr:
            notes_parts.append(note.tldr)
        if note.key_findings:
            notes_parts.extend(note.key_findings)
    return ZoteroRecord(
        key=paper.paper_id,
        citation_key=paper.paper_id,
        title=paper.title,
        authors=list(paper.authors),
        year=paper.year,
        venue=paper.venue,
        doi=paper.doi,
        arxiv_id=paper.arxiv_id,
        url=paper.url,
        abstract=paper.abstract,
        domain=note.domain if note else "",
        problem=note.problem if note else "",
        technology=list(note.technology) if note else [],
        method=list(note.method) if note else [],
        tags=list(dict.fromkeys(tags)),
        collections=collection_path(paper, note) if note else [],
        notes_text="\n".join(notes_parts),
        source="local_library",
    )


class ZoteroClient:
    """Dual-channel Zotero client supporting Local Desktop (Connector/Local API), Web API v3, and RDF export."""

    def __init__(self, config: ZoteroConfig | None = None):
        self.config = config or ZoteroConfig()

    def _web_headers(self) -> dict[str, str]:
        return {
            "Zotero-API-Key": self.config.api_key,
            "Zotero-API-Version": "3",
            "Content-Type": "application/json",
        }

    def status(self) -> dict[str, Any]:
        connector_ok = False
        local_api_ok = False
        local_api_hint = ""
        web_api_ok = False

        try:
            raw, _ = request_bytes(f"{self.config.local_url}/connector/ping", timeout=3, retries=0)
            connector_ok = b"Zotero" in raw or len(raw) > 0
        except Exception:
            connector_ok = False

        if connector_ok:
            try:
                get_json(f"{self.config.local_url}/api/users/0/items", params={"limit": 1}, timeout=3, retries=0)
                local_api_ok = True
            except Exception:
                local_api_ok = False
                local_api_hint = (
                    "Zotero 桌面版已開啟，但尚未啟用本機 API 讀取：請在 Zotero「設定 → 進階」"
                    "勾選『允許此電腦上的其他應用程式與 Zotero 通訊』。"
                )

        if self.config.has_web_api:
            try:
                get_json(
                    f"{self.config.web_url}/users/{self.config.user_id}/items",
                    params={"limit": 1},
                    headers=self._web_headers(),
                    timeout=6,
                    retries=0,
                )
                web_api_ok = True
            except Exception:
                web_api_ok = False

        return {
            "local_connector_reachable": connector_ok,
            "local_api_readable": local_api_ok,
            "local_api_hint": local_api_hint,
            "web_api_configured": self.config.has_web_api,
            "web_api_reachable": web_api_ok,
            "local_url": self.config.local_url,
        }

    # --- Reading / Querying ---

    def _fetch_api_records(
        self,
        base_api_url: str,
        headers: dict[str, str],
        source: str,
        *,
        timeout: int | None = None,
        retries: int = 1,
        marked_parents: set[str] | None = None,
    ) -> list[ZoteroRecord]:
        t = timeout if timeout is not None else self.config.timeout
        cols_raw = _pages(f"{base_api_url}/collections", headers=headers, timeout=t, retries=retries)
        col_names: dict[str, str] = {}
        for c in cols_raw or []:
            cdata = c.get("data") or {}
            if cdata.get("key") and cdata.get("name"):
                col_names[str(cdata["key"])] = str(cdata["name"])

        items_raw = _pages(f"{base_api_url}/items", headers=headers, timeout=t, retries=retries)
        notes_by_parent: dict[str, list[str]] = {}
        top_items: list[dict[str, Any]] = []
        for entry in items_raw or []:
            data = entry.get("data") or {}
            itype = data.get("itemType")
            if itype == "note":
                parent = str(data.get("parentItem") or "")
                if marked_parents is not None and any(
                    tag.get("tag") == "litagent-note" for tag in data.get("tags", []) if isinstance(tag, dict)
                ):
                    marked_parents.add(parent)
                if parent:
                    notes_by_parent.setdefault(parent, []).append(_strip_html(str(data.get("note") or "")))
            elif itype != "attachment":
                top_items.append(entry)

        return [
            _zotero_item_to_record(entry, collection_names=col_names, notes_by_parent=notes_by_parent, source=source)
            for entry in top_items
        ]

    def load_all_records(self, fallback_store: LibraryStore | None = None) -> tuple[list[ZoteroRecord], str]:
        """Load records from Zotero Local API -> Zotero Web API -> optional local LibraryStore fallback."""
        try:
            recs = self._fetch_api_records(f"{self.config.local_url}/api/users/0", {}, "zotero_local", timeout=2, retries=0)
            return recs, "zotero_local"
        except Exception:
            pass

        if self.config.has_web_api:
            try:
                recs = self._fetch_api_records(
                    f"{self.config.web_url}/users/{self.config.user_id}",
                    self._web_headers(),
                    "zotero_web",
                )
                return recs, "zotero_web"
            except Exception:
                pass

        if fallback_store is not None:
            notes = fallback_store.list_notes()
            papers = fallback_store.list_papers(order_by="score")
            recs = [_paper_to_record(p, notes.get(p.paper_id)) for p in papers if p.status != "rejected"]
            return recs, "local_library"

        return [], "unavailable"

    def query(
        self,
        *,
        domain: str = "",
        problem: str = "",
        technology: str = "",
        method: str = "",
        q: str = "",
        collection: str = "",
        limit: int = 20,
        fallback_store: LibraryStore | None = None,
    ) -> dict[str, Any]:
        records, source = self.load_all_records(fallback_store=fallback_store)

        def _match(rec: ZoteroRecord) -> bool:
            if domain:
                d = domain.casefold()
                if d not in rec.domain.casefold() and not any(d in c.casefold() for c in rec.collections) and not any(d in t.casefold() for t in rec.tags):
                    return False
            if problem:
                pr = problem.casefold()
                if pr not in rec.problem.casefold() and not any(pr in c.casefold() for c in rec.collections) and not any(pr in t.casefold() for t in rec.tags):
                    return False
            if technology:
                te = technology.casefold()
                if not any(te in x.casefold() for x in rec.technology) and not any(te in t.casefold() for t in rec.tags):
                    return False
            if method:
                me = method.casefold()
                if not any(me in x.casefold() for x in rec.method) and not any(me in t.casefold() for t in rec.tags):
                    return False
            if collection:
                co = collection.casefold()
                if not any(co in c.casefold() for c in rec.collections):
                    return False
            if q:
                needle = q.casefold()
                hay = " ".join([
                    rec.citation_key,
                    rec.title,
                    rec.abstract,
                    rec.domain,
                    rec.problem,
                    " ".join(rec.technology),
                    " ".join(rec.method),
                    " ".join(rec.tags),
                    rec.notes_text,
                ]).casefold()
                if needle not in hay:
                    return False
            return True

        matched = [r for r in records if _match(r)][: max(1, limit)]
        return {
            "source": source,
            "total_in_source": len(records),
            "matched": len(matched),
            "items": [r.to_dict() for r in matched],
        }

    def resolve_key(self, identifier: str, fallback_store: LibraryStore | None = None) -> ZoteroRecord | None:
        """Resolve a citation key (`paper_id`, Zotero key, DOI, or arXiv ID) from Zotero or local library."""
        return self.resolution_snapshot(fallback_store)(identifier)

    def resolution_snapshot(self, fallback_store=None):
        records, _ = self.load_all_records()
        candidates = list(records)
        if fallback_store is not None:
            notes = fallback_store.list_notes()
            candidates.extend(_paper_to_record(p, notes.get(p.paper_id))
                              for p in fallback_store.list_papers(order_by="score"))

        exact, dois, arxiv, titles = {}, {}, {}, {}
        for record in candidates:
            for index, value in ((exact, record.key), (exact, record.citation_key),
                                 (dois, normalize_doi(record.doi)), (arxiv, normalize_arxiv_id(record.arxiv_id)),
                                 (titles, normalize_title(record.title))):
                if value:
                    index.setdefault(value, record)

        def resolve(key):
            key = key.strip()
            return (exact.get(key) or dois.get(normalize_doi(key)) or
                    arxiv.get(normalize_arxiv_id(key)) or titles.get(normalize_title(key)))
        return resolve

    # --- Writing / Syncing ---

    def _web_write_headers(self, write_token: str) -> dict[str, str]:
        headers = self._web_headers()
        headers["Zotero-Write-Token"] = write_token
        return headers

    def _fetch_web_collections_map(self, base: str) -> dict[tuple[str, str], str]:
        existing = _pages(f"{base}/collections", headers=self._web_headers(), timeout=self.config.timeout)
        by_parent_name: dict[tuple[str, str], str] = {}
        for c in existing or []:
            d = c.get("data") or {}
            parent = str(d.get("parentCollection") or "")
            name = str(d.get("name") or "")
            key = str(d.get("key") or "")
            if name and key:
                by_parent_name[(parent, name.casefold())] = key
        return by_parent_name

    def _ensure_web_collections(self, paths: list[list[str]]) -> dict[tuple[str, ...], str]:
        base = f"{self.config.web_url}/users/{self.config.user_id}"
        by_parent_name = self._fetch_web_collections_map(base)

        resolved: dict[tuple[str, ...], str] = {}
        for path in paths:
            parent_key = ""
            prefix: list[str] = []
            for segment in path:
                prefix.append(segment)
                lookup = (parent_key, segment.casefold())
                if lookup in by_parent_name:
                    col_key = by_parent_name[lookup]
                else:
                    payload = [{"name": segment, "parentCollection": parent_key or False}]
                    write_token = uuid.uuid4().hex
                    try:
                        raw, _ = request_bytes(
                            f"{base}/collections",
                            method="POST",
                            headers=self._web_write_headers(write_token),
                            data=json.dumps(payload).encode("utf-8"),
                            timeout=self.config.timeout,
                            retries=0,
                        )
                    except Exception:
                        # Uncertain write outcome: reconcile against remote state before failing.
                        by_parent_name = self._fetch_web_collections_map(base)
                        if lookup in by_parent_name:
                            col_key = by_parent_name[lookup]
                        else:
                            raise
                    else:
                        resp = json.loads(raw.decode("utf-8"))
                        col_key = _extract_write_key(resp, "collection")
                        by_parent_name[lookup] = col_key
                parent_key = col_key
                resolved[tuple(prefix)] = col_key
        return resolved

    def _sync_web_api(
        self,
        pairs: list[tuple[Paper, ReadingNote | None]],
        default_domain: str,
    ) -> dict[str, Any]:
        base = f"{self.config.web_url}/users/{self.config.user_id}"
        with _zotero_web_lock(base):
            return self._sync_web_locked(base, pairs, default_domain)

    def _sync_web_locked(self, base, pairs, default_domain):
        all_paths = [collection_path(p, n, default_domain=default_domain) for p, n in pairs]
        col_map = self._ensure_web_collections(all_paths)

        # Deduplicate against existing Zotero items by Citation Key or DOI
        marked = set()
        existing_records = self._fetch_api_records(base, self._web_headers(), "zotero_web", marked_parents=marked)
        existing_by_ck = {r.citation_key: r.key for r in existing_records if r.citation_key}
        existing_by_doi = {r.doi: r.key for r in existing_records if r.doi}

        created = 0
        skipped_existing = 0
        synced_ids: list[str] = []

        for paper, note in pairs:
            new_key = existing_by_ck.get(paper.paper_id) or (existing_by_doi.get(paper.doi) if paper.doi else None)
            if new_key:
                skipped_existing += 1
            else:
                path_parts = collection_path(paper, note, default_domain=default_domain)
                col_keys: list[str] = []
                for depth in range(1, len(path_parts) + 1):
                    ck = col_map.get(tuple(path_parts[:depth]))
                    if ck:
                        col_keys.append(ck)

                item_payload = paper_to_zotero_item(paper, note, collection_keys=col_keys, connector_mode=False)
                write_token = uuid.uuid4().hex
                try:
                    raw, _ = request_bytes(
                        f"{base}/items",
                        method="POST",
                        headers=self._web_write_headers(write_token),
                        data=json.dumps([item_payload], ensure_ascii=False).encode("utf-8"),
                        timeout=self.config.timeout,
                        retries=0,
                    )
                except Exception:
                    # Uncertain write outcome: read back remote state instead of blindly retrying POST.
                    refreshed_marked: set[str] = set()
                    refreshed = self._fetch_api_records(
                        base, self._web_headers(), "zotero_web", marked_parents=refreshed_marked
                    )
                    marked.update(refreshed_marked)
                    for rec in refreshed:
                        if rec.citation_key:
                            existing_by_ck[rec.citation_key] = rec.key
                        if rec.doi:
                            existing_by_doi[rec.doi] = rec.key
                    new_key = existing_by_ck.get(paper.paper_id) or (
                        existing_by_doi.get(paper.doi) if paper.doi else None
                    )
                    if not new_key:
                        raise
                    created += 1
                else:
                    resp = json.loads(raw.decode("utf-8"))
                    new_key = _extract_write_key(resp, "item")
                    created += 1
                    existing_by_ck[paper.paper_id] = new_key
                    if paper.doi:
                        existing_by_doi[paper.doi] = new_key
            if new_key not in marked:
                note_payload = {
                    "itemType": "note",
                    "parentItem": new_key,
                    "note": render_zotero_note_html(paper, note),
                    "tags": [{"tag": "litagent-note"}],
                }
                note_token = uuid.uuid4().hex
                try:
                    raw, _ = request_bytes(
                        f"{base}/items",
                        method="POST",
                        headers=self._web_write_headers(note_token),
                        data=json.dumps([note_payload], ensure_ascii=False).encode("utf-8"),
                        timeout=self.config.timeout,
                        retries=0,
                    )
                except Exception:
                    refreshed_marked = set()
                    self._fetch_api_records(
                        base, self._web_headers(), "zotero_web", marked_parents=refreshed_marked
                    )
                    if new_key in refreshed_marked:
                        marked.add(new_key)
                    else:
                        raise
                else:
                    _extract_write_key(json.loads(raw.decode("utf-8")), "note")
                    marked.add(new_key)
            synced_ids.append(paper.paper_id)


        return {
            "channel": "zotero_web",
            "created": created,
            "skipped_existing": skipped_existing,
            "synced_ids": synced_ids,
            "collections_mapped": len(col_map),
        }

    def _connector_api_version(self) -> str:
        try:
            _, headers = request_bytes(
                f"{self.config.local_url}/connector/ping",
                timeout=2,
                retries=0,
            )
            for k, v in headers.items():
                if k.lower() == "x-zotero-connector-api-version" and str(v).strip():
                    return str(v).strip()
        except Exception:
            pass
        return "3"

    def _push_local_connector(self, pairs: list[tuple[Paper, ReadingNote | None]]) -> dict[str, Any]:
        items = [paper_to_zotero_item(p, n, connector_mode=True) for p, n in pairs]
        api_version = self._connector_api_version()
        payload = {
            "sessionID": uuid.uuid4().hex[:12],
            "uri": "http://127.0.0.1:8765/",
            "items": items,
        }
        request_bytes(
            f"{self.config.local_url}/connector/saveItems",
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-Zotero-Connector-API-Version": api_version,
            },
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            timeout=self.config.timeout,
            retries=0,
        )
        return {
            "channel": "zotero_local_connector",
            "pushed": len(items),
            "synced_ids": [p.paper_id for p, _ in pairs],
        }

    def sync_library(
        self,
        store: LibraryStore,
        *,
        statuses: list[str] | None = None,
        mode: str = "auto",
        rdf_out: str | Path | None = None,
    ) -> dict[str, Any]:
        """Sync categorized papers from `LibraryStore` to Zotero (Web API, Local Connector, and/or RDF)."""
        target_statuses = statuses or ["read", "parsed", "fetched", "shortlisted"]
        papers = store.list_papers(statuses=target_statuses, order_by="score")
        notes = store.list_notes()
        pairs = [(p, notes.get(p.paper_id)) for p in papers]
        default_domain = store.get_meta("topic", "litagent") or "litagent"

        rdf_path = Path(rdf_out) if rdf_out else (store.root / "zotero_export.rdf")
        export_zotero_rdf(pairs, rdf_path, default_domain=default_domain)

        result: dict[str, Any] = {
            "total_selected": len(pairs),
            "rdf_path": str(rdf_path),
            "channel": "rdf_only",
        }
        if not pairs:
            return result

        chosen = mode.lower().strip()
        if chosen == "rdf":
            return result

        if chosen == "web" or (chosen == "auto" and self.config.has_web_api):
            web_res = self._sync_web_api(pairs, default_domain=default_domain)
            result.update(web_res)
            return result

        if chosen in ("local", "auto"):
            st = self.status()
            if st["local_connector_reachable"]:
                try:
                    local_res = self._push_local_connector(pairs)
                    result.update(local_res)
                    result["hint"] = (
                        "已直接推送至執行中的 Zotero 桌面版！若希望自動建立兩層樹狀資料夾並掛載本地 PDF，"
                        f"亦可在 Zotero 點擊『檔案 → 匯入』選擇 {rdf_path}。"
                    )
                    return result
                except Exception as exc:
                    result["local_connector_error"] = str(exc)

        result["hint"] = (
            f"已匯出完整 Zotero RDF（含兩層分類資料夾、四維標籤、精讀筆記與 PDF）：{rdf_path}。"
            "在 Zotero 桌面版點擊『檔案 → 匯入』即可一鍵匯入；或設定 ZOTERO_API_KEY + ZOTERO_USER_ID 啟用雲端全自動同步。"
        )
        return result
