# Task Ticket: Modular Zotero & Word (`.docx`) Citation HTTP Backend (`v0.2`)

- **Workspace**: `C:\Users\Ethan\.t3\scratch\2026-12-08-ai-agent-8c0afe3e`
- **Assignee**: Codex (`gpt-6.2-astra`)
- **Goal**: Decompose and implement the Zotero 4D-classification & Word (`.docx`) citation HTTP API backend cleanly into small single-responsibility modules under `litagent/backend/`, fully tested offline (unit + real HTTP integration), with zero regressions to the existing 38 tests.

---

## 1. Modular File Breakdown (Required Decomposition)

Split the implementation into the following distinct, single-responsibility modules (no monolithic file):

1. **`litagent/backend/schemas_zotero_cite.py`**
   - Strict JSON & query validators (reusing `schemas.fields`, `BadRequestError`, `VALID_STATUSES`):
     - `zotero_sync(obj)` → validates optional `mode` (`"auto" | "local" | "web" | "rdf"`, default `"auto"`), optional `statuses` (non-empty list of valid statuses, no duplicates).
     - `zotero_query_params(query)` → validates optional `domain`, `problem`, `tech`, `method`, `collection`, `q`, and `limit` (`1..10000`, default `20`).
     - `citation_format(obj)` → validates required non-empty `keys` (`list[str]`, length `1..100`), optional `style` (`"gbt7714" | "ieee"`, default `"gbt7714"`).
     - `citation_render(obj)` → validates required `docx_base64` (`str`, valid base64 decoding to a `.docx` ZIP header `b"PK\x03\x04"`), optional `style` (`"gbt7714" | "ieee"`, default `"gbt7714"`), optional `heading` (`str`, non-empty, <= 120 chars, default `"參考文獻"`). Returns decoded `docx_bytes` + options.
     - `citation_insert(obj)` → validates `docx_base64`, required non-empty `after` (`str`, <= 500 chars), required non-empty `keys` (`list[str]`, length `1..50`), optional `style`, optional `heading`. Returns decoded `docx_bytes` + options.
2. **`litagent/backend/services_zotero.py`**
   - `ZoteroBackendService(store: LibraryStore, zotero_client: ZoteroClient | None = None)`:
     - `status()` → returns sanitized Zotero status (`local_connector_reachable`, `local_api_readable`, `local_api_hint`, `web_api_configured`, `web_api_reachable`); never leaks secrets or raw stack traces.
     - `sync(mode="auto", statuses=None)` → runs `zotero_client.sync_library(...)` with atomic RDF publication inside `store.root` (never leaks raw external URLs/keys in error fields; sanitizes any connector error string). Returns `{channel, total_selected, rdf_filename, created?, skipped_existing?, pushed?, synced_ids?, hint?}`.
     - `query(domain="", problem="", technology="", method="", collection="", q="", limit=20)` → queries `zotero_client.query(..., fallback_store=self.store)`, returning `{source, total_in_source, matched, items}`.
     - `export_rdf()` → verifies `zotero_export.rdf` is contained inside `store.root` (auto-exports if missing), returns `{filename: "zotero_export.rdf", content: <utf-8 xml string>}`.
3. **`litagent/backend/services_cite.py`**
   - `CitationBackendService(store: LibraryStore, zotero_client: ZoteroClient | None = None)`:
     - `format_entries(keys, style="gbt7714")` → resolves keys via `zotero_client.resolve_key(k, fallback_store=self.store)`. If ZERO keys resolve, raises `NotFoundError("No matching citation keys found")`. Otherwise returns `{style, inline, references: [{number, key, title, formatted}], missing_keys}`.
     - `render_docx(docx_bytes, style="gbt7714", heading="參考文獻")` → processes `.docx` inside an isolated `TemporaryDirectory` using `render_citations_docx`, catches corrupt `.docx` (`BadZipFile`/`ValueError`/`OSError`) and converts to `BadRequestError("Invalid Word .docx file")`, returns `{style, citation_count, references, missing_keys, docx_base64}`.
     - `insert_docx(docx_bytes, after, keys, style="gbt7714", heading="參考文獻")` → verifies at least one key resolves (raises `NotFoundError` if none resolve), processes inside `TemporaryDirectory` using `insert_citation_after`, converts missing anchor text to `BadRequestError("Anchor text not found in document")` and corrupt `.docx` to `BadRequestError("Invalid Word .docx file")`, returns `{style, citation_count, references, missing_keys, docx_base64}`.
4. **`litagent/backend/routes/zotero.py`**
   - Cleanly wires all 4 Zotero endpoints using `schemas_zotero_cite` and `ZoteroBackendService`:
     - `GET /api/zotero/status`
     - `POST /api/zotero/sync`
     - `GET /api/zotero/query`
     - `GET /api/zotero/rdf`
5. **`litagent/backend/routes/citations.py`**
   - Cleanly wires all 3 Word `.docx` citation endpoints using `schemas_zotero_cite` and `CitationBackendService`:
     - `POST /api/citations/format`
     - `POST /api/citations/render`
     - `POST /api/citations/insert`
6. **`litagent/backend/routes/__init__.py` & `litagent/backend/services.py` & `litagent/backend/__init__.py`**
   - Register `citations` alongside `health`, `papers`, `workflow`, `zotero`.
   - Attach `zotero_service` and `citation_service` cleanly to `LitAgentService` (sharing `self.store` and `self.zotero_client`, zero circular imports), and export `ZoteroBackendService` and `CitationBackendService` from `litagent/backend/__init__.py`.

---

## 2. Interface Contract (Request / Response Schemas)

All endpoints follow the existing uniform JSON envelope:
- Success: `HTTP 200`, `{"ok": true, "data": ...}`
- Error: `HTTP 400 | 401 | 404 | 405 | 409 | 413 | 500`, `{"ok": false, "error": {"code": "...", "message": "...", "details": ...}}`

| Method & Path | Request | Response `data` | Error Cases |
|---|---|---|---|
| `GET /api/zotero/status` | — | `{local_connector_reachable, local_api_readable, local_api_hint, web_api_configured, web_api_reachable}` | `401` (if token required) |
| `POST /api/zotero/sync` | `{mode?, statuses?}` | `{channel, total_selected, rdf_filename, ...}` | `400` invalid mode/statuses |
| `GET /api/zotero/query` | `?domain=&problem=&tech=&method=&collection=&q=&limit=` | `{source, total_in_source, matched, items}` | `400` invalid/out-of-range limit |
| `GET /api/zotero/rdf` | — | `{filename, content}` | `400` path containment error |
| `POST /api/citations/format` | `{keys: [...], style?}` | `{style, inline, references, missing_keys}` | `400` invalid keys/style; `404` none resolved |
| `POST /api/citations/render` | `{docx_base64, style?, heading?}` | `{style, citation_count, references, missing_keys, docx_base64}` | `400` invalid base64/docx/style; `413` body > `max_body_bytes` |
| `POST /api/citations/insert` | `{docx_base64, after, keys: [...], style?, heading?}` | `{style, citation_count, references, missing_keys, docx_base64}` | `400` invalid docx or anchor not found; `404` none resolved; `413` too large |

---

## 3. Acceptance Criteria (驗收條件)

- **AC-1 (Zero New Runtime Dependencies)**: Uses only Python stdlib + existing project dependencies (`pymupdf`, `python-docx`). No new packages added to `pyproject.toml`.
- **AC-2 (Strict Modular Decomposition)**: All 5 new/refactored backend files (`schemas_zotero_cite.py`, `services_zotero.py`, `services_cite.py`, `routes/zotero.py`, `routes/citations.py`) exist with clear single responsibilities and zero circular imports.
- **AC-3 (API Contract & Error Semantics)**: Every endpoint returns strict UTF-8 JSON matching the uniform envelope; invalid base64, corrupt `.docx`, missing anchor phrase, unknown style, invalid statuses, and oversized payloads return structured `400` / `404` / `405` / `413` (never `500` or leaked secrets/paths).
- **AC-4 (Word `.docx` End-to-End Fidelity)**: Calling `POST /api/citations/render` and `POST /api/citations/insert` over real HTTP returns valid base64 `.docx` bytes that decode cleanly via `python-docx`, containing genuine OOXML superscript runs (`w:vertAlign="superscript"`), accurate sequential renumbering across repeated `insert` calls, and formatted GB/T 7714 & IEEE end-of-document References.
- **AC-5 (Concurrency & Safety)**: Zotero RDF sync coordinates writes cleanly via `publication(store)` / path containment checks; external Zotero calls run outside DB write locks; all existing security controls (Host, Origin, Bearer token, request deadline, body cap) apply uniformly to all 7 endpoints.
- **AC-6 (Comprehensive Offline Test Suite)**:
  - `tests/test_zotero_cite_backend_unit.py` covers `schemas_zotero_cite`, `ZoteroBackendService`, and `CitationBackendService` (100% offline, fast).
  - `tests/test_zotero_cite_backend_api.py` runs real HTTP integration tests against `create_server` on `127.0.0.1:0` covering all 7 endpoints, happy paths, corrupt `.docx` (400), missing anchor (400), unresolved keys (404), method not allowed (405), payload too large (413), and clean Windows teardown.
  - All existing 38 tests continue passing (`python -m unittest discover -s tests -v` 100% green).
- **AC-7 (Execution Receipt)**: Codex returns a concise structured execution receipt listing created/modified files, implemented endpoints, verification command outputs, and any edge cases or follow-up notes.
