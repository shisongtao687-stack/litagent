# Backend Modularization Task Ticket & Acceptance Criteria

- **Target Project**: `litagent` (`C:\Users\Ethan\.t3\scratch\2026-12-08-ai-agent-8c0afe3e`)
- **Assignee**: Codex (`gpt-6.2-astra`)
- **Goal**: Build a zero-extra-dependency, modular HTTP REST API backend under `litagent/backend/`, decomposed into small single-responsibility modules, wired into `litagent serve`, and backed by comprehensive unit + HTTP integration tests.

---

## 1. Architecture & Modular Decomposition Requirements

The backend MUST be decomposed into the following distinct modules (no monolithic `server.py` dumping all logic into one file):

1. `litagent/backend/__init__.py`
   - Clean public exports (`BackendConfig`, `create_router`, `create_server`, `LitAgentService`).
2. `litagent/backend/config.py`
   - `BackendConfig` dataclass (`host`, `port`, `lib_dir`, `cors_origin`, `max_body_bytes`).
   - Validation helpers (port range, non-empty `lib_dir`, `max_body_bytes > 0`).
3. `litagent/backend/errors.py`
   - Structured HTTP error hierarchy: `ApiError` base + `BadRequestError` (400), `NotFoundError` (404), `MethodNotAllowedError` (405), `ConflictError` (409), `PayloadTooLargeError` (413), `InternalServerError` (500).
   - Uniform JSON error payload: `{"ok": false, "error": {"code": "...", "message": "...", "details": ...}}`.
4. `litagent/backend/schemas.py`
   - Strict JSON request parsing & field validation helpers (with `max_body_bytes` enforcement).
   - Uniform JSON success envelope: `{"ok": true, "data": ...}`.
   - Validators for status update, search request, snowball request, parse request, reading note payload, and synthesis update.
5. `litagent/backend/services.py`
   - `LitAgentService` domain layer wrapping `LibraryStore` and `litagent`'s existing `sources`, `parser`, and `reader` functions.
   - Supports constructor dependency injection (optional callables for `search_fn`, `snowball_fn`, `fetch_fn`, `parse_fn`) so unit/integration tests run 100% offline and deterministically without hitting live external APIs.
6. `litagent/backend/router.py`
   - Zero-dependency HTTP router supporting exact paths and `{param}` segments (e.g., `/api/papers/{paper_id}`), method dispatch (`GET`, `POST`, `PUT`, `PATCH`, `DELETE`, `OPTIONS`), 404 vs 405 distinction, query parameter parsing, CORS headers, and centralized `ApiError` / unexpected exception handling.
7. `litagent/backend/routes/` (split by domain resource):
   - `litagent/backend/routes/__init__.py` — `register_all_routes(router, service)`
   - `litagent/backend/routes/health.py` —
     - `GET /api/health` → service liveness & version
     - `GET /api/status` → library path, topic, paper counts, `llm_api_configured`
   - `litagent/backend/routes/papers.py` —
     - `GET /api/papers` (query params: `status`, `order`, `limit`, `q` case-insensitive title/abstract substring filter)
     - `GET /api/papers/{paper_id}` (returns paper dict, note dict or null, `has_parsed`, `has_pdf`)
     - `PATCH /api/papers/{paper_id}/status` (validates against `VALID_STATUSES`, optional `reason`, `score`, refreshes exports)
     - `GET /api/papers/{paper_id}/parsed` (optional `body_only=true|false`, `max_chars`; 404 if not parsed)
     - `POST /api/papers/{paper_id}/packet` (generates reading packet via `write_reading_packet`, returns `packet_path` & `content`)
     - `PUT /api/papers/{paper_id}/note` (validates & saves `ReadingNote`, renders Markdown, refreshes `INDEX.md` + `papers.bib`)
   - `litagent/backend/routes/workflow.py` —
     - `POST /api/search` (runs search via injected/default `search_all`, upserts into library, exports, returns `papers`, `newly_added`, `warnings`)
     - `POST /api/papers/{paper_id}/snowball` (runs snowball via injected/default `snowball_paper`, upserts, returns results + warnings)
     - `POST /api/papers/{paper_id}/fetch` (fetches OA PDF via injected/default `fetch_paper_pdf`, updates status)
     - `POST /api/papers/{paper_id}/parse` (parses local PDF via injected/default `parse_pdf_to_markdown`, optional `render_figures` and `packet`)
     - `POST /api/export` (regenerates `INDEX.md` and `papers.bib`)
     - `GET /api/synthesis` & `PUT /api/synthesis` (reads/writes `SYNTHESIS.md` and updates `INDEX.md`)
8. `litagent/backend/server.py`
   - `ThreadingHTTPServer` integration (`create_server(config, service=None)`), request handler forwarding to `Router`, clean shutdown support.
9. CLI integration in `litagent/cli.py`:
   - Add `litagent serve [--lib <dir>] [--host 127.0.0.1] [--port 8765] [--cors-origin *]` subcommand.

---

## 2. Acceptance Criteria (驗收條件)

- **AC-1 (Zero New Runtime Dependencies)**: Backend uses Python standard library + existing `litagent` modules only. No new pip packages required in `pyproject.toml`.
- **AC-2 (Strict Modular Decomposition)**: All 9 planned backend files (`config.py`, `errors.py`, `schemas.py`, `services.py`, `router.py`, `routes/health.py`, `routes/papers.py`, `routes/workflow.py`, `server.py`) exist, have clear single responsibilities, and contain no circular imports.
- **AC-3 (Uniform API Contract & Error Semantics)**:
  - All JSON responses follow `{"ok": true, "data": ...}` or `{"ok": false, "error": {"code": ..., "message": ...}}`.
  - Properly differentiates `400 Bad Request`, `404 Not Found`, `405 Method Not Allowed`, and `413 Payload Too Large`.
  - Supports `OPTIONS` preflight and `Access-Control-Allow-Origin` CORS header.
- **AC-4 (Complete Endpoint Coverage)**: All endpoints listed in Section 1 work end-to-end against a real `LibraryStore` (SQLite + Markdown files) and update `INDEX.md` / `papers.bib` when mutating state.
- **AC-5 (CLI Compatibility)**: `litagent serve --help` works cleanly, and all existing CLI commands and behavior remain 100% intact.
- **AC-6 (Automated Test Coverage)**:
  - `tests/test_backend_unit.py` covers `config`, `errors`, `schemas`, `router`, and `LitAgentService`.
  - `tests/test_backend_api.py` runs real HTTP requests against `create_server` on `127.0.0.1:0` (ephemeral port), testing happy paths AND error paths (400/404/405/413/CORS), 100% offline via injected mocks for external network calls, with clean Windows temp-dir teardown (no SQLite file lock errors).
  - Running `python -m unittest discover -s tests -v` passes 100% (including existing `tests/test_litagent.py`).
- **AC-7 (Execution Receipt)**: Codex returns a concise execution receipt listing: created/modified files, module breakdown, test command output, and any caveats.
