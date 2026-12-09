from .campus import CAMPUS_PRESETS, detect_campus_network, launch_vpn
from .paywall_report import (
    build_author_request_email,
    build_paywalled_markdown,
    export_paywalled_report,
    ingest_zotero_storage_pdfs,
)
from .unpaywall import lookup_europe_pmc_pdf_urls, lookup_unpaywall_pdf_urls

__all__ = [
    "CAMPUS_PRESETS",
    "detect_campus_network",
    "launch_vpn",
    "lookup_europe_pmc_pdf_urls",
    "lookup_unpaywall_pdf_urls",
    "build_author_request_email",
    "build_paywalled_markdown",
    "export_paywalled_report",
    "ingest_zotero_storage_pdfs",
]
