"""The two HTTP apps.

``public_app`` is what the Ingress routes to: the page and the message API. ``internal_app`` is
a separate app on a separate port for metrics and admin, which the public side cannot reach.

Handlers that use the database are plain functions, so FastAPI runs them in a thread.
"""

import hmac
import json
import logging
import time
from dataclasses import asdict

from fastapi import FastAPI, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse

from . import __version__, page
from .clientip import resolve_client
from .config import Settings
from .metrics import Metrics
from .service import Guestbook, PostError
from .storage import RateLimited, Unavailable

log = logging.getLogger("guestbook.access")

MAX_BODY = 8192
_SECURITY_HEADERS = [
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"strict-origin-when-cross-origin"),
]


class Gateway:
    """Outermost layer of the public app: client address, headers, request count, access log."""

    def __init__(self, app, settings: Settings, metrics: Metrics) -> None:
        self.app = app
        self.settings = settings
        self.metrics = metrics

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        peer = (scope.get("client") or ("unknown", 0))[0]
        client = resolve_client(
            peer,
            scope["headers"],
            self.settings.trusted_proxies,
            self.settings.client_ip_header,
        )
        scope = dict(scope, client=(client, 0))
        started = time.monotonic()
        method, path = scope["method"], scope["path"]

        async def send_wrapper(message) -> None:
            if message["type"] == "http.response.start":
                status = message["status"]
                message["headers"] = [*message.get("headers", []), *_SECURITY_HEADERS]
                self.metrics.count(method, path, status)
                # Probes and the page's polling would drown the log.
                if path not in ("/health", "/ready") and not (method == "GET" and status == 304):
                    log.info(
                        "request",
                        extra={
                            "method": method,
                            "path": path[:200],  # never the query string
                            "status": status,
                            "ms": round((time.monotonic() - started) * 1000, 1),
                            "client": client,
                        },
                    )
            await send(message)

        await self.app(scope, receive, send_wrapper)


def _app() -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(Unavailable)
    def unavailable(_request: Request, error: Unavailable) -> JSONResponse:
        logging.getLogger("guestbook").warning(
            "database unavailable", extra={"error": type(error.__cause__).__name__}
        )
        return _error(503, "unavailable", "The guestbook is not available right now.", 2)

    return app


def _error(status: int, reason: str, detail: str, retry_after: int = 0) -> JSONResponse:
    headers = {"Retry-After": str(retry_after)} if retry_after else None
    return JSONResponse({"error": reason, "detail": detail}, status, headers=headers)


async def _read_body(request: Request) -> bytes | None:
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY:
            return None
    return body


def public_app(book: Guestbook, settings: Settings, metrics: Metrics):
    app = _app()
    html, policy = page.build()
    # Which replica answered, for the page footer.
    replica = {
        "X-Guestbook-Version": __version__,
        "X-Guestbook-Pod": settings.pod_name,
        "X-Guestbook-Node": settings.node_name,
    }

    @app.get("/")
    async def index() -> HTMLResponse:
        return HTMLResponse(
            html, headers={"Content-Security-Policy": policy, "Cache-Control": "no-cache"}
        )

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

    @app.get("/ready")
    def ready() -> JSONResponse:
        ok = book.storage.ready()
        return JSONResponse({"ready": ok}, 200 if ok else 503)

    @app.get("/api/messages")
    def messages(request: Request) -> Response:
        newest, count = book.storage.state()
        etag = f'"{newest}-{count}-{int(book.posting_enabled)}"'
        headers = {"ETag": etag, "Cache-Control": "no-cache", **replica}
        # A proxy that compresses may have turned the tag into a weak one (W/).
        if request.headers.get("if-none-match", "").removeprefix("W/") == etag:
            return Response(status_code=304, headers=headers)
        body = {
            "posting_enabled": book.posting_enabled,
            "messages": [asdict(m) for m in book.storage.recent()],
        }
        return JSONResponse(body, headers=headers)

    @app.post("/api/messages")
    async def post(request: Request) -> JSONResponse:
        # Requiring JSON stops another website from posting with a plain HTML form.
        kind = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if kind != "application/json":
            return _error(415, "invalid", "Send application/json.")
        body = await _read_body(request)
        if body is None:
            return _error(413, "invalid", "That request is too large.")
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            data = None
        if not isinstance(data, dict):
            return _error(400, "invalid", "Send a JSON object.")
        try:
            saved = await run_in_threadpool(
                book.post,
                data.get("name"),
                data.get("message"),
                data.get("invite_code"),
                request.client.host,
                data.get("request_id"),
            )
        except PostError as error:
            return _error(error.status, error.reason, error.detail, error.retry_after)
        return JSONResponse(asdict(saved), 201, headers=replica)

    return Gateway(app, settings, metrics)


def internal_app(book: Guestbook, settings: Settings, metrics: Metrics) -> FastAPI:
    app = _app()

    @app.get("/metrics")
    def show_metrics() -> Response:
        return Response(metrics.render(), media_type="text/plain; version=0.0.4; charset=utf-8")

    if not settings.admin_secret:  # the admin routes do not exist at all
        return app

    expected = f"Bearer {settings.admin_secret}".encode()

    @app.delete("/admin/messages/{message_id}")
    def delete(message_id: int, request: Request) -> Response:
        client = request.client.host if request.client else "unknown"
        given = request.headers.get("authorization", "").encode("latin-1", "replace")
        if not hmac.compare_digest(given, expected):
            logging.getLogger("guestbook").warning("admin auth failed", extra={"client": client})
            try:
                book.storage.hit(f"admin:{client}", 10)
            except RateLimited as limited:
                return _error(429, "rate_limited", "Too many attempts.", limited.wait)
            return _error(401, "unauthorized", "Wrong or missing admin secret.")
        if not 0 < message_id < 2**63 or not book.delete(message_id):
            return _error(404, "not_found", "No such message.")
        return Response(status_code=204)

    return app
