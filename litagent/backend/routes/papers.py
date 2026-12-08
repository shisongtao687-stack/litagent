from ...models import VALID_STATUSES
from .. import schemas
from ..errors import BadRequestError


MAX_LIMIT = 10_000
MAX_CHARS = 10_000_000


def integer(query, key, *, maximum):
    if key not in query:
        return None
    try:
        value = int(query[key])
    except ValueError as exc:
        raise BadRequestError(f"Invalid {key}") from exc
    if value < 1 or value > maximum:
        raise BadRequestError(f"{key} must be between 1 and {maximum}")
    return value


def register(router, service):
    def listing(params, query, body):
        statuses = query["status"].split(",") if "status" in query else None
        order = query.get("order", "score")
        if statuses and set(statuses) - set(VALID_STATUSES):
            raise BadRequestError("Invalid status filter")
        if order not in ("score", "citations", "year", "updated"):
            raise BadRequestError("Invalid order")
        return service.papers(statuses, order, integer(query, "limit", maximum=MAX_LIMIT), query.get("q", ""))

    def parsed(params, query, body):
        flag = query.get("body_only", "false")
        if flag not in ("true", "false"):
            raise BadRequestError("Invalid body_only")
        return service.parsed(params["paper_id"], flag == "true", integer(query, "max_chars", maximum=MAX_CHARS))

    base = "/api/papers/{paper_id}"
    router.add("GET", "/api/papers", listing)
    router.add("GET", base, lambda p, q, b: service.detail(**p))
    router.add("GET", base + "/parsed", parsed)
    router.add("PATCH", base + "/status", lambda p, q, b: service.update_status(**p, **schemas.status(b)))
    router.add("POST", base + "/packet", lambda p, q, b: service.packet(**p, **schemas.fields(b)))
    router.add("PUT", base + "/note", lambda p, q, b: service.save_note(**p, note=schemas.note(b, **p)))
