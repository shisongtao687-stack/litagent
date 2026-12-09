from __future__ import annotations

import os
import urllib.parse

from ..models import normalize_doi
from ..sources.http_client import get_json

UNPAYWALL_API = "https://api.unpaywall.org/v2"
EUROPE_PMC_API = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
DEFAULT_UNPAYWALL_EMAIL = "litagent-oa@users.noreply.github.com"


def lookup_europe_pmc_pdf_urls(doi: str, *, timeout: int = 10) -> list[str]:
    """Query the official Europe PMC REST API for legal Open Access PMC PDF URLs."""
    norm = normalize_doi(doi)
    if not norm:
        return []
    try:
        data = get_json(
            EUROPE_PMC_API,
            params={"query": f'DOI:"{norm}"', "format": "json", "resultType": "core"},
            timeout=timeout,
            retries=1,
        )
    except Exception:
        return []
    results = ((data or {}).get("resultList") or {}).get("result") or []
    urls: list[str] = []
    for item in results:
        if not isinstance(item, dict):
            continue
        pmcid = str(item.get("pmcid") or "").strip()
        is_oa = str(item.get("isOpenAccess") or "").upper() == "Y"
        for entry in (item.get("fullTextUrlList") or {}).get("fullTextUrl") or []:
            if not isinstance(entry, dict):
                continue
            style = str(entry.get("documentStyle") or "").lower()
            avail = str(entry.get("availabilityCode") or "").upper()
            url = str(entry.get("url") or "").strip()
            if style == "pdf" and avail in ("OA", "F") and url.startswith(("https://", "http://")):
                if url not in urls:
                    urls.append(url)
        if pmcid and is_oa:
            pmc_pdf = f"https://europepmc.org/backend/ptpmcrender.fcgi?accid={pmcid}&blobtype=pdf"
            if pmc_pdf not in urls:
                urls.append(pmc_pdf)
    return urls


def lookup_unpaywall_pdf_urls(
    doi: str,
    *,
    email: str = "",
    timeout: int = 10,
) -> list[str]:
    """Query official legal Open Access APIs (Unpaywall + Europe PMC) for PDF URLs."""
    norm = normalize_doi(doi)
    if not norm:
        return []
    contact = email.strip() or os.environ.get("LITAGENT_EMAIL", "").strip() or DEFAULT_UNPAYWALL_EMAIL
    quoted = urllib.parse.quote(norm, safe="")
    urls: list[str] = []
    try:
        data = get_json(
            f"{UNPAYWALL_API}/{quoted}",
            params={"email": contact},
            timeout=timeout,
            retries=1,
        )
    except Exception:
        data = None

    if isinstance(data, dict) and data.get("is_oa"):
        def _add(loc: object) -> None:
            if not isinstance(loc, dict):
                return
            pdf_url = str(loc.get("url_for_pdf") or "").strip()
            if pdf_url.startswith(("https://", "http://")) and pdf_url not in urls:
                urls.append(pdf_url)

        _add(data.get("best_oa_location"))
        for loc in data.get("oa_locations") or []:
            _add(loc)

    for url in lookup_europe_pmc_pdf_urls(norm, timeout=timeout):
        if url not in urls:
            urls.append(url)
    return urls
