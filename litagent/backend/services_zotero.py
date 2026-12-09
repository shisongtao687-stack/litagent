from pathlib import Path
from tempfile import TemporaryDirectory

from ..storage import LibraryStore
from ..zotero import ZoteroClient
from .errors import BadRequestError, InternalServerError
from .publication import contained_target, open_regular_nofollow, publication


class ZoteroBackendService:
    filename = "zotero_export.rdf"

    def __init__(self, store: LibraryStore, zotero_client: ZoteroClient | None = None):
        self.store = store
        self.client = zotero_client if zotero_client is not None else ZoteroClient()

    def status(self):
        try:
            status = self.client.status()
        except Exception:
            raise InternalServerError("Zotero status unavailable") from None
        flags = ("local_connector_reachable", "local_api_readable", "web_api_configured", "web_api_reachable")
        result = {name: bool(status.get(name)) for name in flags}
        result["local_api_hint"] = "請檢查 Zotero 的本機 API 設定。" if status.get("local_api_hint") else ""
        return result

    def _target(self):
        return contained_target(self.store.root, self.store.root / self.filename)

    def _read_existing_rdf(self, target: Path) -> str | None:
        fh = open_regular_nofollow(target, error_message="Invalid RDF target")
        if fh is None:
            return None
        with fh:
            return fh.read().decode("utf-8")

    def _generate(self, directory, mode, statuses):
        staged = Path(directory) / self.filename
        try:
            result = self.client.sync_library(self.store, mode=mode, statuses=statuses, rdf_out=staged)
        except Exception:
            raise InternalServerError("Zotero sync failed") from None
        return staged, result

    def sync(self, mode="auto", statuses=None):
        target = self._target()
        # Early rejection before running remote sync if target is already an invalid link/directory.
        existing = open_regular_nofollow(target, error_message="Invalid RDF target")
        if existing is not None:
            existing.close()
        with TemporaryDirectory(dir=self.store.root) as directory:
            staged, result = self._generate(directory, mode, statuses)
            with publication(self.store) as files:
                files.publish(self._target(), source=staged)
        keys = ("channel", "total_selected", "created", "skipped_existing", "pushed", "synced_ids")
        public = {key: result[key] for key in keys if key in result}
        public["rdf_filename"] = self.filename
        if result.get("local_connector_error"):
            public["hint"] = "Zotero 桌面版推送失敗，可匯入 RDF 檔。"
        elif result.get("hint"):
            public["hint"] = "可在 Zotero 匯入 RDF 檔。"
        return public

    def query(self, domain="", problem="", technology="", method="", collection="", q="", limit=20):
        return self.client.query(domain=domain, problem=problem, technology=technology, method=method,
                                 collection=collection, q=q, limit=limit, fallback_store=self.store)

    def export_rdf(self):
        with publication(self.store):
            content = self._read_existing_rdf(self._target())
            if content is not None:
                return {"filename": self.filename, "content": content}
        with TemporaryDirectory(dir=self.store.root) as directory:
            staged, _ = self._generate(directory, "rdf", None)
            with publication(self.store) as files:
                target = self._target()
                content = self._read_existing_rdf(target)
                if content is None:
                    files.publish(target, source=staged)
                    content = staged.read_text(encoding="utf-8")
                return {"filename": self.filename, "content": content}
