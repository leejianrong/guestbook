"""Runs the public and internal apps in one process and shuts them down cleanly."""

import argparse
import asyncio
import contextlib
import dataclasses
import logging
import signal
import socket

import uvicorn

from . import __version__, logs
from .config import Settings
from .metrics import Metrics
from .service import Guestbook
from .storage import Storage
from .web import internal_app, public_app

log = logging.getLogger("guestbook")


class _Server(uvicorn.Server):
    def capture_signals(self):
        # With two servers in one process, each would replace the other's signal handler.
        return contextlib.nullcontext()


def _server(app, host: str, port: int) -> _Server:
    return _Server(
        uvicorn.Config(
            app,
            host=host,
            port=port,
            log_config=None,
            access_log=False,  # the app writes its own, without query strings
            proxy_headers=False,  # uvicorn would otherwise trust headers from 127.0.0.1
            server_header=False,
            # Longer than Traefik's 90 s, so the proxy never reuses a connection we just closed.
            timeout_keep_alive=95,
            timeout_graceful_shutdown=10,  # finish requests in flight
        )
    )


async def serve(settings: Settings) -> None:
    storage = Storage(settings.database_url)
    book = Guestbook(
        storage,
        settings.invite_code,
        settings.posts_per_minute,
        settings.global_posts_per_minute,
    )
    metrics = Metrics(book)
    servers = [
        _server(public_app(book, settings, metrics), settings.host, settings.port),
        _server(internal_app(book, settings, metrics), settings.host, settings.internal_port),
    ]
    loop = asyncio.get_running_loop()

    def on_signal(sig: int) -> None:
        if sig == signal.SIGINT:  # Ctrl+C at a terminal should be quiet; errors still show
            logging.disable(logging.INFO)
        again = servers[0].should_exit  # a second signal: do not wait
        log.info("stopping")
        for server in servers:
            server.should_exit = True
            server.force_exit = again

    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, on_signal, sig)

    log.info(
        "starting",
        extra={
            "version": __version__,
            "port": settings.port,
            "internal_port": settings.internal_port,
            "posting_enabled": book.posting_enabled,
            "admin_enabled": bool(settings.admin_secret),
            "trusted_proxies": [str(n) for n in settings.trusted_proxies],
        },
    )

    async def run(server: _Server) -> None:
        try:
            await server.serve()
        finally:  # one server stopping (or failing to start) stops the other
            for other in servers:
                other.should_exit = True

    try:
        await asyncio.gather(*(run(server) for server in servers))
    finally:
        storage.close()
        log.info("stopped")


def free_port(host: str, preferred: int, taken: tuple[int, ...] = ()) -> int:
    """``preferred`` if it can be bound, else a port the system picks."""
    for port in (preferred, 0):
        if port in taken:
            continue
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, port))
            except OSError:
                continue
            return sock.getsockname()[1]
    raise OSError("no free port")


def main() -> None:
    parser = argparse.ArgumentParser(prog="guestbook")
    parser.add_argument("--dev", action="store_true", help="pick free ports and print the URL")
    args = parser.parse_args()
    settings = Settings.from_env()
    logs.setup()
    if args.dev:
        port = free_port(settings.host, settings.port)
        internal = free_port(settings.host, settings.internal_port, taken=(port,))
        settings = dataclasses.replace(settings, port=port, internal_port=internal)
        print(f"Guestbook: http://{settings.host}:{port}/")
        print(f"Internal (metrics, admin): http://{settings.host}:{internal}/metrics")
        if not settings.invite_code:
            print("INVITE_CODE is not set, so posting is switched off.")
        print("Press Ctrl+C to stop.", flush=True)
    asyncio.run(serve(settings))
