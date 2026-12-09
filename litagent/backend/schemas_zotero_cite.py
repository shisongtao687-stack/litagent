import base64
import binascii

from ..models import VALID_STATUSES
from .errors import BadRequestError
from .schemas import fields


def zotero_sync(obj):
    fields(obj, mode=(str,), statuses=(list,))
    mode = obj.get("mode", "auto")
    if mode not in ("auto", "local", "web", "rdf"):
        raise BadRequestError("Invalid sync mode")
    statuses = obj.get("statuses")
    if statuses is not None and (not statuses or set(statuses) - set(VALID_STATUSES)
                                 or len(set(statuses)) != len(statuses)):
        raise BadRequestError("Invalid statuses")
    return {"mode": mode, "statuses": statuses}


def zotero_query_params(query):
    names = ("domain", "problem", "tech", "method", "collection", "q", "limit")
    opts = fields(query.copy(), **{name: (str,) for name in names})
    try:
        limit = int(opts.get("limit", "20"))
    except ValueError as exc:
        raise BadRequestError("Invalid limit") from exc
    if not 1 <= limit <= 10000:
        raise BadRequestError("limit must be between 1 and 10000")
    opts["limit"] = limit
    opts["technology"] = opts.pop("tech", "")
    return opts


def _style(obj):
    style = obj.get("style", "gbt7714")
    if style not in ("gbt7714", "ieee"):
        raise BadRequestError("Invalid citation style")
    return style


def _keys(obj, maximum):
    keys = obj.get("keys", [])
    if not 1 <= len(keys) <= maximum or any(not k.strip() for k in keys):
        raise BadRequestError("Invalid citation keys")
    return [key.strip() for key in keys]


def citation_format(obj):
    fields(obj, keys=(list,), style=(str,))
    return {"keys": _keys(obj, 100), "style": _style(obj)}


def _document(obj):
    heading = obj.get("heading", "參考文獻")
    if not heading.strip() or len(heading) > 120:
        raise BadRequestError("Invalid heading")
    try:
        data = base64.b64decode(obj.get("docx_base64", ""), validate=True)
    except (ValueError, binascii.Error) as exc:
        raise BadRequestError("Invalid Word .docx base64") from exc
    if not data.startswith(b"PK\x03\x04"):
        raise BadRequestError("Invalid Word .docx file")
    return {"docx_bytes": data, "heading": heading, "style": _style(obj)}


def citation_render(obj):
    fields(obj, docx_base64=(str,), heading=(str,), style=(str,))
    return _document(obj)


def citation_insert(obj):
    fields(obj, docx_base64=(str,), heading=(str,), style=(str,), keys=(list,), after=(str,))
    after = obj.get("after", "")
    if not after.strip() or len(after) > 500:
        raise BadRequestError("Invalid anchor text")
    return {**_document(obj), "after": after, "keys": _keys(obj, 50)}
