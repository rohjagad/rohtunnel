"""HTTP server glue: request parsing, structured access logs, security headers."""

from __future__ import annotations

import logging
import re
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from .app import App
from .config import Config
from .web import HTTPProblem, Request, Response

log = logging.getLogger("rohtunnel.http")

REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _safe_request_id(value: str | None) -> str:
    if value and REQUEST_ID_RE.match(value):
        return value
    return uuid.uuid4().hex


class Handler(BaseHTTPRequestHandler):
    server_version = "rohtunnel"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 30

    @property
    def app(self) -> App:
        return self.server.app  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: object) -> None:
        # Access lines are emitted as structured JSON in _emit; never log the
        # raw request line because URLs can later contain order tokens.
        return

    def _read_body(self, max_bytes: int) -> bytes:
        transfer_encoding = self.headers.get("Transfer-Encoding", "").lower()
        if transfer_encoding and transfer_encoding != "identity":
            raise HTTPProblem(501, "Chunked request bodies are not supported")
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            if self.command in {"POST", "PUT", "PATCH"}:
                raise HTTPProblem(411, "Content-Length is required")
            return b""
        try:
            length = int(raw_length)
        except ValueError as exc:
            raise HTTPProblem(400, "Invalid Content-Length") from exc
        if length < 0:
            raise HTTPProblem(400, "Invalid Content-Length")
        if length > max_bytes:
            self.close_connection = True
            raise HTTPProblem(413, "Request body too large")
        if length == 0:
            return b""
        chunks: list[bytes] = []
        remaining = length
        while remaining > 0:
            chunk = self.rfile.read(min(remaining, 65536))
            if not chunk:
                raise HTTPProblem(400, "Request body ended early")
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    def _emit(
        self,
        response: Response,
        *,
        request_id: str,
        method: str,
        path: str,
        client_ip: str,
        started: float,
    ) -> None:
        body = response.body
        headers = list(response.headers)
        headers.extend(
            [
                ("Content-Type", response.content_type),
                ("Content-Length", str(len(body))),
                ("X-Content-Type-Options", "nosniff"),
                ("Referrer-Policy", "no-referrer"),
                ("X-Frame-Options", "DENY"),
                ("Cache-Control", "no-store"),
                ("X-Request-Id", request_id),
            ]
        )
        if response.content_type.startswith("text/html"):
            headers.append(
                (
                    "Content-Security-Policy",
                    "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; "
                    "base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
                )
            )
        if self.close_connection:
            headers.append(("Connection", "close"))
        try:
            self.send_response(response.status)
            for name, value in headers:
                self.send_header(name, value)
            self.end_headers()
            if method != "HEAD" and body:
                self.wfile.write(body)
        except OSError:
            log.debug("client disconnected during response", extra={"fields": {"request_id": request_id}})
        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        log.info(
            "request",
            extra={
                "fields": {
                    "request_id": request_id,
                    "method": method,
                    "path": path,
                    "status": response.status,
                    "duration_ms": duration_ms,
                    "client_ip": client_ip,
                    "bytes": len(body),
                }
            },
        )

    def _handle(self) -> None:
        started = time.perf_counter()
        request_id = _safe_request_id(self.headers.get("X-Request-Id"))
        method = self.command.upper()
        target = self.path
        path = urlsplit(target).path or "/"
        client_ip = self.client_address[0] if self.client_address else "unknown"

        try:
            body = self._read_body(self.app.config.max_body_bytes)
        except HTTPProblem as exc:
            response = Response.text(exc.message + "\n", status=exc.status)
            self._emit(
                response,
                request_id=request_id,
                method=method,
                path=path,
                client_ip=client_ip,
                started=started,
            )
            return

        request = Request.from_raw(
            method=method,
            target=target,
            headers=self.headers.items(),
            body=body,
            client_ip=client_ip,
            request_id=request_id,
        )
        try:
            response = self.app.dispatch(request)
        except HTTPProblem as exc:
            response = Response.text(exc.message + "\n", status=exc.status)
        except Exception:  # noqa: BLE001 - never leak internals to the client
            log.exception(
                "unhandled request error",
                extra={
                    "fields": {
                        "request_id": request_id,
                        "method": method,
                        "path": path,
                        "client_ip": client_ip,
                    }
                },
            )
            response = Response.text("Internal server error\n", status=500)

        self._emit(
            response,
            request_id=request_id,
            method=method,
            path=path,
            client_ip=client_ip,
            started=started,
        )

    def do_GET(self) -> None:  # noqa: N802 - stdlib naming
        self._handle()

    def do_HEAD(self) -> None:  # noqa: N802
        self._handle()

    def do_POST(self) -> None:  # noqa: N802
        self._handle()

    def do_PUT(self) -> None:  # noqa: N802
        self._handle()

    def do_PATCH(self) -> None:  # noqa: N802
        self._handle()

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], app: App):
        super().__init__(address, Handler)
        self.app = app


def create_server(config: Config) -> Server:
    return Server((config.bind, config.port), App(config))


def serve(config: Config) -> None:
    config.validate_for_serve()
    server = create_server(config)
    host, port = server.server_address[:2]
    log.info(
        "RohTunnel listening",
        extra={"fields": {"host": host, "port": port, "env": config.env, "base_url": config.base_url}},
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log.info("shutdown requested")
    finally:
        server.server_close()
