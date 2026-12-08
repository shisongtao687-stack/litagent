import logging
import hmac
import json
from .config import LOOPBACK
from urllib.parse import parse_qsl, unquote, urlsplit

from ..storage import LibraryStore
from . import schemas
from .errors import ApiError, BadRequestError, InternalServerError, MethodNotAllowedError, NotFoundError
from .services import LitAgentService


class Router:
    def __init__(self, config):
        self.config = config
        self.routes = {}

    def add(self, method, path, handler):
        self.routes.setdefault(tuple(path.split("/")), {})[method] = handler

    def check_host(self, request, port):
        base_hosts = set(LOOPBACK) if self.config.host.lower() in LOOPBACK else {self.config.host.lower()}
        base_hosts.update(h.lower() for h in self.config.allowed_hosts)
        allowed = set()
        for host in base_hosts:
            if host.startswith("[") and "]" in host:
                allowed.add(host)
                if ":" not in host.split("]", 1)[1]:
                    allowed.add(f"{host}:{port}")
                continue
            if ":" in host and host.count(":") == 1:
                allowed.add(host)
                continue
            name = f"[{host}]" if ":" in host else host
            allowed.update((name, f"{name}:{port}"))
        host_headers = request.get_all("Host", [])
        if len(host_headers) != 1 or host_headers[0].lower() not in allowed:
            raise BadRequestError("Invalid Host")
        return host_headers[0].lower()

    def _authorize(self, method, request, port):
        host_value = self.check_host(request, port)
        origins = request.get_all("Origin", [])
        if origins:
            configured = self.config.cors_origin
            same_origin = "http://" + host_value
            if len(origins) != 1 or (configured != "*" and origins[0] != (configured or same_origin)):
                raise BadRequestError("Origin not allowed")
        token = self.config.auth_token
        if token and method != "OPTIONS":
            auth = request.get_all("Authorization", [])
            if len(auth) != 1 or not hmac.compare_digest(auth[0].encode(), f"Bearer {token}".encode()):
                error = ApiError("Authorization required")
                error.status, error.code = 401, "unauthorized"
                raise error

    def dispatch(self, method, target, read_body=b"", *, request=None, port=None, encode=False):
        headers = {"Access-Control-Allow-Headers": "Content-Type, Authorization"}
        if self.config.cors_origin:
            headers["Access-Control-Allow-Origin"] = self.config.cors_origin

        def response(status, payload):
            if encode:
                payload = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
            return status, headers, payload

        try:
            if request is not None:
                self._authorize(method, request, port)
            try:
                url = urlsplit(target)
                parts = [unquote(part, errors="strict") for part in url.path.split("/")]
                pairs = parse_qsl(url.query, keep_blank_values=True, errors="strict")
            except ValueError as exc:
                raise BadRequestError("Invalid request target") from exc
            for pattern, handlers in self.routes.items():
                if len(pattern) != len(parts):
                    continue
                params = {}
                for key, value in zip(pattern, parts):
                    if key.startswith("{") and value:
                        params[key[1:-1]] = value
                    elif key != value:
                        break
                else:
                    break
            else:
                raise NotFoundError("Route not found")
            allowed = ", ".join(sorted({*handlers, "OPTIONS"}))
            headers.update({"Allow": allowed, "Access-Control-Allow-Methods": allowed})
            if method == "OPTIONS":
                return response(200, schemas.success(None))
            if method not in handlers:
                raise MethodNotAllowedError("Method not allowed")
            query = dict(pairs)
            if len(query) != len(pairs):
                raise BadRequestError("Duplicate query parameter")
            raw = read_body() if callable(read_body) else read_body
            body = schemas.parse_json(raw, self.config.max_body_bytes)
            data = handlers[method](params, query, body)
            return response(200, schemas.success(data))
        except ApiError as exc:
            return response(exc.status, exc.payload())
        except Exception:
            logging.exception("API request failed")
            error = InternalServerError("Internal server error")
            return response(error.status, error.payload())


def create_router(config, service=None):
    from .routes import register_all_routes

    router = Router(config)
    register_all_routes(router, service or LitAgentService(LibraryStore(config.lib_dir)))
    return router
