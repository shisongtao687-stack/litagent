from __future__ import annotations

from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parent / "static"

ALLOWED_STATIC: dict[str, tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/assets/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/assets/app.js": ("app.js", "application/javascript; charset=utf-8"),
}


def resolve_static_asset(path: str) -> tuple[bytes, str] | None:
    """Return `(content_bytes, content_type)` for an allowlisted static asset, or None."""
    clean = path.split("?", 1)[0]
    entry = ALLOWED_STATIC.get(clean)
    if entry is None:
        return None
    filename, content_type = entry
    file_path = (STATIC_DIR / filename).resolve()
    if not file_path.is_relative_to(STATIC_DIR) or not file_path.is_file():
        return None
    return file_path.read_bytes(), content_type
