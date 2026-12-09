import urllib.parse

from ...models import VALID_STATUSES
from ..errors import BadRequestError
from ..schemas import fields


def _https_optional(value: str, name: str) -> str:
    text = value.strip()
    if not text:
        return ""
    parsed = urllib.parse.urlsplit(text)
    if parsed.scheme != "https" or not parsed.netloc:
        raise BadRequestError(f"{name} must be an https:// URL")
    return text


def _campus_status_params(query):
    opts = fields(query.copy(), domain=(str,), vpn_server=(str,), offline=(str,))
    raw_offline = opts.get("offline", "false").strip().lower()
    if raw_offline in ("true", "1"):
        offline = True
    elif raw_offline in ("false", "0", ""):
        offline = False
    else:
        raise BadRequestError("Invalid offline parameter")
    return {
        "campus_domain": opts.get("domain", ""),
        "vpn_server": opts.get("vpn_server", ""),
        "offline": offline,
    }


def _paywalled_body(obj):
    fields(obj, ezproxy_prefix=(str,), vpn_portal=(str,), statuses=(list,))
    statuses = obj.get("statuses")
    if statuses is not None and (
        not statuses
        or any(not isinstance(s, str) for s in statuses)
        or set(statuses) - set(VALID_STATUSES)
        or len(set(statuses)) != len(statuses)
    ):
        raise BadRequestError("Invalid statuses")
    return {
        "ezproxy_prefix": _https_optional(obj.get("ezproxy_prefix", ""), "ezproxy_prefix"),
        "vpn_portal": _https_optional(obj.get("vpn_portal", ""), "vpn_portal"),
        "statuses": statuses,
    }


def register(router, service):
    router.add("GET", "/api/campus/status", lambda p, q, b: service.campus_status(**_campus_status_params(q)))
    router.add("POST", "/api/campus/paywalled", lambda p, q, b: service.paywalled_report(**_paywalled_body(b)))
