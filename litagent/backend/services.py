import math
import queue
import re
import threading
from tempfile import TemporaryDirectory
from pathlib import PureWindowsPath
from functools import wraps
from pathlib import Path

from .. import __version__
from ..access import build_paywalled_markdown, detect_campus_network
from ..parser import fetch_paper_pdf, parse_pdf_to_markdown
from ..reader import export_library, save_note_and_markdown, write_reading_packet
from ..reader.llm_client import has_llm_credentials
from ..sources import search_all, snowball_paper
from ..storage import LibraryStore
from ..zotero import ZoteroClient
from .services_cite import CitationBackendService
from .services_zotero import ZoteroBackendService
from .download import download, public_target
from .publication import contained, publication
from .errors import BadRequestError, ConflictError, NotFoundError

REFERENCES_MARKER = "## References Section (Extracted)"


class _SerialParseWorker:
    """Dedicated single-thread worker to isolate non-thread-safe PyMuPDF C calls."""

    def __init__(self):
        self._guard = threading.Lock()
        self._queue: queue.Queue | None = None
        self._thread: threading.Thread | None = None

    def _ensure_started(self) -> queue.Queue:
        with self._guard:
            if self._queue is None or self._thread is None or not self._thread.is_alive():
                q: queue.Queue = queue.Queue()

                def _loop():
                    while True:
                        fn, args, kwargs, done, box = q.get()
                        try:
                            box["value"] = fn(*args, **kwargs)
                        except BaseException as exc:
                            box["error"] = exc
                        finally:
                            done.set()

                t = threading.Thread(target=_loop, name="litagent-pymupdf-worker", daemon=True)
                t.start()
                self._queue = q
                self._thread = t
            return self._queue

    def submit(self, fn, *args, **kwargs):
        q = self._ensure_started()
        done = threading.Event()
        box: dict = {}
        q.put((fn, args, kwargs, done, box))
        done.wait()
        if "error" in box:
            raise box["error"]
        return box["value"]


_PARSE_WORKER = _SerialParseWorker()


def _read_body_bounded(path: Path, max_chars: int | None) -> str:
    """Stream Markdown body up to the references marker or `max_chars` in bounded chunks."""
    marker_len = len(REFERENCES_MARKER)
    chunks: list[str] = []
    carry = ""
    emitted = 0
    hit_marker = False

    with path.open(encoding="utf-8") as stream:
        while True:
            if max_chars is not None:
                needed = max_chars - emitted
                if needed <= 0:
                    break
                read_size = min(16384, needed + marker_len)
            else:
                read_size = 16384
            piece = stream.read(read_size)
            if not piece:
                if carry:
                    chunks.append(carry)
                break
            window = carry + piece
            pos = window.find(REFERENCES_MARKER)
            if pos != -1:
                chunks.append(window[:pos])
                hit_marker = True
                break
            keep = max(0, marker_len - 1)
            if len(window) > keep:
                flush = window[:-keep] if keep else window
                chunks.append(flush)
                emitted += len(flush)
                carry = window[-keep:] if keep else ""
            else:
                carry = window

    text = "".join(chunks)
    if hit_marker:
        text = text.rstrip()
    return text if max_chars is None else text[:max_chars]


def library_read(fn):
    @wraps(fn)
    def locked(self, *args, **kwargs):
        with self.store.transaction():
            return fn(self, *args, **kwargs)
    return locked


def safe_id(value):
    name = PureWindowsPath(value)
    if (not value or name.name != value or value.endswith((".", " ")) or name.is_reserved()
            or any(ord(c) < 32 or c in '<>:"/\\|?*' for c in value)):
        raise BadRequestError("Invalid paper ID")


def public_paper(paper):
    data = paper.to_dict()
    if not math.isfinite(data["relevance_score"]):
        data["relevance_score"] = None
    return data


class LitAgentService:
    def __init__(self, store: LibraryStore, *, search_fn=search_all, snowball_fn=snowball_paper,
                 fetch_fn=fetch_paper_pdf, parse_fn=parse_pdf_to_markdown, zotero_client=None):
        self.store = store
        self.search_fn = search_fn
        self.snowball_fn = snowball_fn
        self.fetch_fn = fetch_fn
        self.parse_fn = parse_fn
        self.zotero_client = zotero_client if zotero_client is not None else ZoteroClient()
        self.zotero_service = ZoteroBackendService(store, self.zotero_client)
        self.citation_service = CitationBackendService(store, self.zotero_client)

    def health(self):
        return {"status": "ok", "version": __version__}

    @library_read
    def status(self):
        counts = self.store.status_counts()
        return {"library": str(self.store.root), "topic": self.store.get_meta("topic"),
                "counts": counts, "total": sum(counts.values()), "llm_api_configured": has_llm_credentials()}

    def paper(self, paper_id):
        safe_id(paper_id)
        paper = self.store.get_paper(paper_id)
        if paper is None:
            raise NotFoundError("Paper not found")
        for path in (paper.local_pdf_path, paper.parsed_md_path, paper.note_md_path):
            if path:
                contained(self.store.root, path)
        return paper

    @library_read
    def papers(self, statuses=None, order="score", limit=None, q=""):
        papers = self.store.list_papers(statuses=statuses, order_by=order, limit=None if q else limit)
        term = q.casefold()
        matches = [public_paper(p) for p in papers if term in p.title.casefold() or term in p.abstract.casefold()]
        return {"papers": matches[:limit]}

    @library_read
    def detail(self, paper_id):
        paper = self.paper(paper_id)
        note = self.store.get_note(paper_id)
        return {"paper": public_paper(paper), "note": note.to_dict() if note else None,
                "has_pdf": bool(paper.local_pdf_path) and Path(paper.local_pdf_path).is_file(),
                "has_parsed": bool(paper.parsed_md_path) and Path(paper.parsed_md_path).is_file()}

    def update_status(self, paper_id, **options):
        with publication(self.store) as files:
            self.paper(paper_id)
            self.store.update_status([paper_id], **options)
            self._export(files)
            return self.detail(paper_id)

    @library_read
    def parsed(self, paper_id, body_only=False, max_chars=None):
        raw_path = self.paper(paper_id).parsed_md_path
        if not raw_path or not Path(raw_path).is_file():
            raise NotFoundError("Parsed paper not found")
        path = Path(raw_path)
        if body_only:
            content = _read_body_bounded(path, max_chars)
        else:
            with path.open(encoding="utf-8") as stream:
                content = stream.read(max_chars)
        return {"content": content}

    def packet(self, paper_id):
        with publication(self.store) as files:
            return self._packet(paper_id, files)

    def _packet(self, paper_id, files):
        paper = self.paper(paper_id)
        if not paper.parsed_md_path or not Path(paper.parsed_md_path).is_file():
            raise ConflictError("Parse paper first")
        path = write_reading_packet(paper, self.store, topic=self.store.get_meta("topic"), write_text=files.text)
        return {"packet_path": str(path), "content": path.read_text(encoding="utf-8")}

    def save_note(self, paper_id, note):
        with publication(self.store) as files:
            save_note_and_markdown(self.paper(paper_id), note, self.store, write_text=files.text)
            self._export(files)
            return self.detail(paper_id)

    def _save_results(self, papers, warnings, operation):
        messages = []
        for warning in warnings:
            source = re.match(r"^\[(openalex|semantic_scholar|s2|arxiv)\]", str(warning))
            prefix = source.group() + " " if source else ""
            messages.append(f"{prefix}{operation} failed")
        with publication(self.store) as files:
            saved = []
            for paper in papers:
                safe_id(paper.paper_id)
                existing = self.store.find_existing(paper)
                if existing:
                    paper.status = existing.status
                saved.append(self.store.upsert_paper(paper))
            self._export(files)
            return {"papers": [public_paper(p) for p, _ in saved], "newly_added": sum(new for _, new in saved),
                    "warnings": messages}

    def search(self, **options):
        papers, warnings = self.search_fn(**options)
        if options.get("oa_only"):
            papers = [p for p in papers if p.is_open_access or p.pdf_url]
        return self._save_results(papers, warnings, "search")

    def snowball(self, paper_id, **options):
        return self._save_results(*self.snowball_fn(self.paper(paper_id), **options), "snowball")

    def fetch(self, paper_id):
        paper = self.paper(paper_id)
        if paper.pdf_url:
            public_target(paper.pdf_url)
        with TemporaryDirectory(dir=self.store.root) as tmp:
            stage = Path(tmp)
            options = {"downloader": download} if self.fetch_fn is fetch_paper_pdf else {}
            cached = contained(self.store.root, self.store.raw_dir / f"{paper_id}.pdf")
            if options and cached.is_file() and cached.stat().st_size > 1024:
                source = cached
            else:
                result = self.fetch_fn(paper, stage, **options)
                if not result.ok:
                    reason = "no open-access PDF available" if (result.reason or "").startswith("no_open_access_pdf_url") else "PDF download failed"
                    raise ConflictError(reason)
                source = contained(stage, result.pdf_path)
            with publication(self.store) as files:
                target = self.store.raw_dir / source.name
                if source != target:
                    files.publish(target, source=source)
                current = self.paper(paper_id)
                current.local_pdf_path = str(target)
                current.status = "fetched"
                self.store.upsert_paper(current)
                self._export(files)
                return self.detail(paper_id)

    def parse(self, paper_id, render_figures=False, packet=False):
        paper = self.paper(paper_id)
        if not paper.local_pdf_path or not Path(paper.local_pdf_path).is_file():
            raise ConflictError("Fetch or ingest a PDF first")
        with TemporaryDirectory(dir=self.store.root) as tmp:
            stage = Path(tmp)
            figures = stage / "figures"
            figures.mkdir()
            result = _PARSE_WORKER.submit(
                self.parse_fn, paper, paper.local_pdf_path, stage, figures, render_figures=render_figures
            )
            md = contained(stage, result.md_path)
            target = self.store.parsed_dir / md.name
            with publication(self.store) as files:
                for figure in figures.rglob("*"):
                    if figure.is_file():
                        files.publish(self.store.figures_dir / figure.relative_to(figures), source=contained(stage, figure))
                content = md.read_text(encoding="utf-8").replace(str(figures), str(self.store.figures_dir))
                files.text(target, content)
                current = self.paper(paper_id)
                current.status = "parsed"
                current.parsed_md_path = str(target)
                self.store.upsert_paper(current)
                with self.store._connect() as conn:
                    conn.execute("UPDATE papers SET page_count=? WHERE paper_id=?", (result.page_count, paper_id))
                self._export(files)
                data = self.detail(paper_id)
                if packet:
                    data.update(self._packet(paper_id, files))
                return data

    def _export(self, files):
        index, bib = export_library(self.store, write_text=files.text)
        return {"index_path": str(index), "bib_path": str(bib)}

    def export(self):
        with publication(self.store) as files:
            return self._export(files)

    def synthesis(self, content=None):
        with publication(self.store) as files:
            path = contained(self.store.root, self.store.root / "SYNTHESIS.md")
            if content is not None:
                files.text(path, content.replace("\r\n", "\n").replace("\r", "\n"))
                self._export(files)
            if not path.is_file():
                raise NotFoundError("Synthesis not found")
            return {"content": path.read_text(encoding="utf-8")}

    def zotero_status(self):
        return self.zotero_service.status()

    def zotero_sync(self, mode="auto", statuses=None):
        return self.zotero_service.sync(mode, statuses)

    def zotero_query(self, **filters):
        return self.zotero_service.query(**filters)

    def campus_status(self, campus_domain="", vpn_server="", offline=False):
        return detect_campus_network(
            campus_domain=campus_domain,
            vpn_server=vpn_server,
            probe_public_ip=not offline,
        )

    def paywalled_report(self, ezproxy_prefix="", vpn_portal="", statuses=None):
        target_statuses = statuses or ["shortlisted", "candidate", "fetched"]
        with publication(self.store) as files:
            candidates = self.store.list_papers(statuses=target_statuses, order_by="score")
            missing = [p for p in candidates if not (p.local_pdf_path and Path(p.local_pdf_path).is_file())]
            markdown = build_paywalled_markdown(
                missing,
                lib_dir=self.store.root,
                ezproxy_prefix=ezproxy_prefix,
                vpn_portal=vpn_portal,
            )
            files.text(self.store.root / "PAYWALLED.md", markdown)
            return {
                "filename": "PAYWALLED.md",
                "count": len(missing),
                "paper_ids": [p.paper_id for p in missing],
                "markdown": markdown,
            }
