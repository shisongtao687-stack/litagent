import json
import math

from ..models import ReadingNote, VALID_STATUSES
from .errors import BadRequestError, PayloadTooLargeError


def success(data):
    return {"ok": True, "data": data}


def parse_json(raw, max_bytes):
    if len(raw) > max_bytes:
        raise PayloadTooLargeError("Body exceeds configured limit")
    if not raw:
        return {}
    try:
        def unique(pairs):
            obj = dict(pairs)
            if len(obj) != len(pairs):
                raise ValueError("duplicate field")
            return obj

        def invalid(value):
            raise ValueError(value)

        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid)
        # Reject unpaired surrogates and floating-point overflow before persistence.
        json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, RecursionError) as exc:
        raise BadRequestError("Invalid UTF-8 JSON") from exc
    if not isinstance(obj, dict):
        raise BadRequestError("Expected a JSON object")
    return obj


def fields(obj, **types):
    for key, value in obj.items():
        if key not in types or type(value) not in types[key]:
            raise BadRequestError(f"Unknown field or invalid type: {key}")
        if isinstance(value, list) and any(type(item) is not str for item in value):
            raise BadRequestError(f"{key} must contain strings")
    return obj


def positive(obj, *keys):
    for key in keys:
        if key in obj and obj[key] < 1:
            raise BadRequestError(f"{key} must be positive")


def status(obj):
    fields(obj, status=(str,), reason=(str,), score=(int, float))
    if obj.get("status") not in VALID_STATUSES:
        raise BadRequestError("Invalid status")
    try:
        if "score" in obj:
            obj["score"] = float(obj["score"])
        finite = math.isfinite(obj.get("score", 0))
    except (ValueError, OverflowError):
        finite = False
    if not finite:
        raise BadRequestError("Invalid score")
    return obj


def sources(obj, allowed):
    if "sources" in obj:
        selected = obj["sources"]
        if not selected or set(selected) - allowed or len(selected) != len(set(selected)):
            raise BadRequestError("Invalid sources")


def search(obj):
    opts = fields(obj.copy(), query=(str,), sources=(list,), limit=(int,), limit_per_source=(int,),
                  year_from=(int,), year_to=(int,), oa_only=(bool,))
    if not opts.get("query", "").strip():
        raise BadRequestError("query is required")
    sources(opts, {"openalex", "semantic_scholar", "s2", "arxiv"})
    positive(opts, "limit", "limit_per_source", "year_from", "year_to")
    if "limit" in opts:
        if "limit_per_source" in opts:
            raise BadRequestError("Specify one limit")
        opts["limit_per_source"] = opts.pop("limit")
    if "year_from" in opts and "year_to" in opts and opts["year_from"] > opts["year_to"]:
        raise BadRequestError("Invalid year range")
    return opts


def snowball(obj):
    fields(obj, direction=(str,), limit=(int,), sources=(list,))
    sources(obj, {"openalex", "semantic_scholar", "s2"})
    positive(obj, "limit")
    if obj.get("direction", "both") not in ("both", "citations", "references"):
        raise BadRequestError("Invalid direction")
    return obj


def parse(obj):
    return fields(obj, render_figures=(bool,), packet=(bool,))


def note(obj, paper_id):
    types = {key: (str,) for key in ReadingNote.__dataclass_fields__}
    for key in ("technology", "method", "key_findings", "limitations", "notable_quotes", "tags"):
        types[key] = (list,)
    fields(obj, **{**types, "rating": (int,)})
    if obj.get("paper_id", paper_id) != paper_id or not 0 <= obj.get("rating", 0) <= 5:
        raise BadRequestError("Invalid note paper_id or rating")
    if not obj.keys() - {"paper_id", "reader_model", "created_at"}:
        raise BadRequestError("Missing note fields")
    return ReadingNote(**{**obj, "paper_id": paper_id})


def synthesis(obj):
    fields(obj, content=(str,))
    if "content" not in obj:
        raise BadRequestError("content is required")
    return obj["content"]
