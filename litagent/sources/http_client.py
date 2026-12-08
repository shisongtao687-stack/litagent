from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


class HttpError(RuntimeError):
    def __init__(self, status: int, url: str, body: str = ""):
        super().__init__(f"HTTP {status} for {url}: {body[:200]}")
        self.status = status
        self.url = url
        self.body = body


def build_user_agent() -> str:
    email = os.environ.get("LITAGENT_EMAIL", "").strip()
    if email:
        return f"litagent/0.1.0 (mailto:{email})"
    return "litagent/0.1.0 (+https://github.com/local/litagent)"


def request_bytes(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
    timeout: int = 30,
    retries: int = 2,
    backoff_sec: float = 1.5,
) -> tuple[bytes, dict[str, str]]:
    req_headers = {"User-Agent": build_user_agent()}
    if headers:
        req_headers.update(headers)

    last_err: Exception | None = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                return resp.read(), resp_headers
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            last_err = HttpError(e.code, url, body)
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                retry_after = e.headers.get("Retry-After") if e.headers else None
                try:
                    wait = float(retry_after) if retry_after else backoff_sec * (2**attempt)
                except ValueError:
                    wait = backoff_sec * (2**attempt)
                time.sleep(min(wait, 10.0))
                continue
            raise last_err from e
        except (urllib.error.URLError, TimeoutError) as e:
            last_err = e
            if attempt < retries:
                time.sleep(backoff_sec * (2**attempt))
                continue
            raise
    assert last_err is not None
    raise last_err


def get_json(
    url: str,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: int = 30,
    retries: int = 2,
) -> Any:
    if params:
        clean = {k: v for k, v in params.items() if v is not None and (v != "" or k == "openAccessPdf")}
        query = urllib.parse.urlencode(clean, safe=":,|-")
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}{query}"
    raw, _ = request_bytes(
        url,
        headers={"Accept": "application/json", **(headers or {})},
        timeout=timeout,
        retries=retries,
    )
    return json.loads(raw.decode("utf-8"))


def get_text(
    url: str,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: int = 30,
    retries: int = 2,
) -> str:
    if params:
        clean = {k: v for k, v in params.items() if v is not None and v != ""}
        query = urllib.parse.urlencode(clean)
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}{query}"
    raw, _ = request_bytes(url, headers=headers, timeout=timeout, retries=retries)
    return raw.decode("utf-8", errors="replace")
