"""The two HTTP apps.

``public_app`` is what the Ingress routes to: the page and the message API. ``internal_app`` is
a separate app on a separate port for metrics and admin, which the public side cannot reach.
"""

import hmac
import json
import logging
import time
from contextlib import asynccontextmanager
from dataclasses import asdict

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from .clientip import current_client, resolve_client
from .config import Settings
from .metrics import Metrics
from .service import Guestbook, PostError, RateLimiter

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
        token = current_client.set(client)
        started = time.monotonic()
        method, path = scope["method"], scope["path"]

        async def send_wrapper(message) -> None:
            if message["type"] == "http.response.start":
                status = message["status"]
                message["headers"] = [*message.get("headers", []), *_SECURITY_HEADERS]
                self.metrics.count(method, path, status)
                if path not in ("/health", "/ready"):  # probes would drown the log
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

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            current_client.reset(token)


def _app(**kwargs) -> FastAPI:
    return FastAPI(docs_url=None, redoc_url=None, openapi_url=None, **kwargs)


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


def public_app(book: Guestbook, ui, settings: Settings, metrics: Metrics):
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        # The server drains on SIGTERM before it gets here (see server.py). This covers any
        # other way of stopping, and does nothing when the drain is already over.
        await ui.drain()

    app = _app(lifespan=lifespan)

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

    @app.get("/ready")
    async def ready() -> JSONResponse:
        ok = book.storage.ready() and not ui.draining
        return JSONResponse({"ready": ok}, 200 if ok else 503)

    @app.get("/api/messages")
    async def messages() -> dict:
        return {
            "posting_enabled": book.posting_enabled,
            "messages": [asdict(m) for m in book.recent()],
        }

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
            saved = book.post(
                data.get("name"),
                data.get("message"),
                data.get("invite_code"),
                current_client.get(),
            )
        except PostError as error:
            return _error(error.status, error.reason, error.detail, error.retry_after)
        return JSONResponse(asdict(saved), 201)

    app.mount("/", ui.app)  # last, so the routes above win
    return Gateway(app, settings, metrics)


def internal_app(book: Guestbook, settings: Settings, metrics: Metrics) -> FastAPI:
    app = _app()

    @app.get("/metrics")
    async def show_metrics() -> Response:
        return Response(metrics.render(), media_type="text/plain; version=0.0.4; charset=utf-8")

    if not settings.admin_secret:  # the admin routes do not exist at all
        return app

    expected = f"Bearer {settings.admin_secret}".encode()
    failures = RateLimiter(10)

    @app.delete("/admin/messages/{message_id}")
    async def delete(message_id: int, request: Request) -> Response:
        client = request.client.host if request.client else "unknown"
        given = request.headers.get("authorization", "").encode("latin-1", "replace")
        if not hmac.compare_digest(given, expected):
            wait = failures.take(client)
            logging.getLogger("guestbook").warning("admin auth failed", extra={"client": client})
            if wait:
                return _error(429, "rate_limited", "Too many attempts.", wait)
            return _error(401, "unauthorized", "Wrong or missing admin secret.")
        if not 0 < message_id < 2**63 or not book.delete(message_id):
            return _error(404, "not_found", "No such message.")
        return Response(status_code=204)

    return app
