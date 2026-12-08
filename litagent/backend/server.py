import io
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .errors import ApiError, BadRequestError, PayloadTooLargeError
from .publication import wait_for_publications
from .router import create_router
from .static_files import resolve_static_asset


class _DeadlineRawReader(io.RawIOBase):
    """RawIOBase reader enforcing a total monotonic deadline across headers and body."""

    def __init__(self, sock: socket.socket, timeout: float, abort_event: threading.Event):
        self._sock = sock
        self._timeout = timeout
        self._abort_event = abort_event
        self._deadline: float | None = None

    def start_deadline(self) -> None:
        self._deadline = time.monotonic() + self._timeout
        self._sock.settimeout(self._timeout)

    def clear_deadline(self) -> None:
        self._deadline = None
        self._sock.settimeout(self._timeout)

    def readable(self) -> bool:
        return True

    def readinto(self, b):
        while True:
            if self._abort_event.is_set():
                raise ConnectionAbortedError("Server shutting down")
            if self._deadline is not None:
                remaining = self._deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("timed out")
                slice_timeout = min(remaining, 0.05)
            else:
                slice_timeout = min(self._timeout, 0.05)
            self._sock.settimeout(slice_timeout)
            try:
                return self._sock.recv_into(b)
            except (TimeoutError, socket.timeout):
                if self._abort_event.is_set():
                    raise ConnectionAbortedError("Server shutting down")
                if self._deadline is None or time.monotonic() >= self._deadline:
                    raise TimeoutError("timed out")


def create_server(config, service=None):
    router = create_router(config, service)

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.connection = self.request
            self._reader = _DeadlineRawReader(self.connection, config.request_timeout, self.server.abort_readers)
            self.rfile = io.BufferedReader(self._reader)
            self.wfile = self.connection.makefile("wb", self.wbufsize)

        def handle(self):
            try:
                super().handle()
            except (ConnectionError, TimeoutError, socket.timeout, OSError):
                self.close_connection = True

        def handle_one_request(self):
            self._reader.start_deadline()
            self.server.mark_reading(self.connection)
            try:
                super().handle_one_request()
            finally:
                self.server.unmark_reading(self.connection)
                self._reader.clear_deadline()

        def read_body(self):
            try:
                lengths = self.headers.get_all("Content-Length", [])
                if self.headers.get("Transfer-Encoding") or len(lengths) > 1:
                    raise BadRequestError("Unsupported body framing")
                length = lengths[0] if lengths else "0"
                if not length.isascii() or not length.isdigit():
                    raise BadRequestError("Invalid Content-Length")
                digits = length.lstrip("0") or "0"
                if len(digits) > len(str(config.max_body_bytes)) or int(digits) > config.max_body_bytes:
                    raise PayloadTooLargeError("Body exceeds configured limit")
                total = int(digits)
                if total == 0:
                    return b""
                chunks = []
                remaining = total
                while remaining > 0:
                    chunk = self.rfile.read(min(remaining, 16384))
                    if not chunk:
                        raise BadRequestError("Incomplete request")
                    chunks.append(chunk)
                    remaining -= len(chunk)
                return b"".join(chunks)
            finally:
                # Request framing/body read finished; do not abort mid-write during shutdown.
                self.server.unmark_reading(self.connection)
                self._reader.clear_deadline()

        def handle_api(self):
            if self.command in ("GET", "HEAD") and not self.path.startswith("/api/"):
                asset = resolve_static_asset(self.path)
                if asset is not None:
                    self.server.unmark_reading(self.connection)
                    self._reader.clear_deadline()
                    try:
                        router.check_host(self.headers, self.server.server_port)
                    except ApiError as exc:
                        self.reply(exc.status, {}, json.dumps(exc.payload(), ensure_ascii=False).encode("utf-8"))
                        return
                    raw, content_type = asset
                    self.reply_bytes(200, {"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"}, raw, content_type)
                    return
            status, headers, raw = router.dispatch(
                self.command,
                self.path,
                self.read_body,
                request=self.headers,
                port=self.server.server_port,
                encode=True,
            )
            self.reply(status, headers, raw)

        def send_error(self, code, message=None, explain=None):
            self.close_connection = True
            if self.request_version == "HTTP/0.9":
                self.request_version = "HTTP/1.0"
            payload = {"ok": False, "error": {"code": "http_error", "message": "Malformed or unsupported HTTP request"}}
            self.reply(code, {}, json.dumps(payload, allow_nan=False).encode())

        def reply_bytes(self, status, headers, raw, content_type):
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(raw)

        def reply(self, status, headers, raw):
            self.reply_bytes(status, headers, raw, "application/json; charset=utf-8")

        def __getattr__(self, name):
            if name.startswith("do_"):
                return self.handle_api
            raise AttributeError(name)

    class Server(ThreadingHTTPServer):
        address_family = socket.AF_INET6 if ":" in config.host else socket.AF_INET
        daemon_threads = True

        def __init__(self, *args):
            self.slots = threading.BoundedSemaphore(config.max_connections)
            self.active: set[socket.socket] = set()
            self.reading: set[socket.socket] = set()
            self.workers: set[threading.Thread] = set()
            self.abort_readers = threading.Event()
            self.guard = threading.Lock()
            super().__init__(*args)

        def mark_reading(self, client: socket.socket) -> None:
            with self.guard:
                self.reading.add(client)

        def unmark_reading(self, client: socket.socket) -> None:
            with self.guard:
                self.reading.discard(client)

        def process_request(self, request, client_address):
            if not self.slots.acquire(blocking=False):
                self.shutdown_request(request)
                return
            request.settimeout(config.request_timeout)
            with self.guard:
                self.active.add(request)
                self.reading.add(request)
            try:
                t = threading.Thread(target=self.process_request_thread, args=(request, client_address), daemon=True)
                with self.guard:
                    self.workers.add(t)
                t.start()
            except BaseException:
                self.release(request)
                raise

        def release(self, request):
            current = threading.current_thread()
            with self.guard:
                self.active.discard(request)
                self.reading.discard(request)
                self.workers.discard(current)
            self.slots.release()

        def process_request_thread(self, request, client_address):
            try:
                super().process_request_thread(request, client_address)
            finally:
                self.release(request)

        def _abort_sockets(self, sockets) -> None:
            for client in list(sockets):
                try:
                    client.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    client.close()
                except OSError:
                    pass

        def abort_reading(self) -> None:
            self.abort_readers.set()
            with self.guard:
                targets = list(self.reading)
            self._abort_sockets(targets)

        def close_clients(self) -> None:
            with self.guard:
                targets = list(self.active)
            self._abort_sockets(targets)

        def drain_workers(self) -> None:
            deadline = time.monotonic() + config.shutdown_timeout
            while True:
                with self.guard:
                    pending = [t for t in self.workers if t is not threading.current_thread() and t.is_alive()]
                if not pending:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                pending[0].join(timeout=min(remaining, 0.1))
            remaining = max(0.0, deadline - time.monotonic())
            wait_for_publications(config.lib_dir, timeout=remaining)

        def shutdown(self):
            super().shutdown()
            # Abort stalled/incomplete readers immediately, then let in-flight writes finish cleanly.
            self.abort_reading()
            self.drain_workers()
            self.close_clients()

        def server_close(self):
            self.abort_reading()
            self.drain_workers()
            self.close_clients()
            super().server_close()

    return Server((config.host, config.port), Handler)
