from __future__ import annotations

import os
import urllib.parse

from ..models import normalize_doi
from ..sources.http_client import get_json

UNPAYWALL_API = "https://api.unpaywall.org/v2"
DEFAULT_UNPAYWALL_EMAIL = "litagent-oa@users.noreply.github.com"


def lookup_unpaywall_pdf_urls(
    doi: str,
    *,
    email: str = "",
    timeout: int = 10,
) -> list[str]:
    """Query the official Unpaywall API for legal Open Access PDF URLs for `doi`."""
    norm = normalize_doi(doi)
    if not norm:
        return []
    contact = email.strip() or os.environ.get("LITAGENT_EMAIL", "").strip() or DEFAULT_UNPAYWALL_EMAIL
    quoted = urllib.parse.quote(norm, safe="")
    try:
        data = get_json(
            f"{UNPAYWALL_API}/{quoted}",
            params={"email": contact},
            timeout=timeout,
            retries=1,
        )
    except Exception:
        return []
    if not isinstance(data, dict) or not data.get("is_oa"):
        return []

    urls: list[str] = []

    def _add(loc: object) -> None:
        if not isinstance(loc, dict):
            return
        pdf_url = str(loc.get("url_for_pdf") or "").strip()
        if pdf_url.startswith(("https://", "http://")) and pdf_url not in urls:
            urls.append(pdf_url)

    _add(data.get("best_oa_location"))
    for loc in data.get("oa_locations") or []:
        _add(loc)
    return urls
