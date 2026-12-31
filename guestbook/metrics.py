"""Prometheus metrics. Served on the internal port only.

Counters are per process: add them up across replicas. ``guestbook_messages`` is read from the
shared database, so every replica reports the same number: do not add it up.
"""

from prometheus_client import CollectorRegistry, Counter, generate_latest
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily

from .service import Guestbook
from .storage import Unavailable

# Anything else is counted as "other", so a scanner cannot create new series.
KNOWN_PATHS = {"/", "/health", "/ready", "/api/messages"}
KNOWN_METHODS = {"GET", "HEAD", "POST", "PUT", "DELETE", "OPTIONS"}


class _BookCollector:
    def __init__(self, book: Guestbook) -> None:
        self.book = book

    def collect(self):
        try:
            yield GaugeMetricFamily(
                "guestbook_messages",
                "Messages stored (whole database: do not sum across replicas)",
                value=self.book.storage.state()[1],
            )
        except Unavailable:  # the other metrics still matter while the database is down
            pass
        yield CounterMetricFamily(
            "guestbook_messages_posted",
            "Messages accepted by this process",
            value=self.book.posted,
        )
        rejected = CounterMetricFamily(
            "guestbook_posts_rejected", "Posts refused by this process", labels=["reason"]
        )
        for reason, count in list(self.book.rejected.items()):
            rejected.add_metric([reason], count)
        yield rejected


class Metrics:
    def __init__(self, book: Guestbook) -> None:
        self.registry = CollectorRegistry()
        self.requests = Counter(
            "guestbook_http_requests",
            "HTTP requests on this process's public port",
            ["method", "path", "status"],
            registry=self.registry,
        )
        self.registry.register(_BookCollector(book))

    def count(self, method: str, path: str, status: int) -> None:
        self.requests.labels(
            method if method in KNOWN_METHODS else "other",
            path if path in KNOWN_PATHS else "other",
            str(status),
        ).inc()

    def render(self) -> bytes:
        return generate_latest(self.registry)
