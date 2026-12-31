import dataclasses
import logging
import os

import psycopg
import pytest
from fastapi.testclient import TestClient

from guestbook.config import Settings
from guestbook.logs import JsonFormatter
from guestbook.metrics import Metrics
from guestbook.service import Guestbook
from guestbook.storage import Storage
from guestbook.web import internal_app, public_app

CODE = "test-invite-7f3a"
ADMIN = "test-admin-secret-0123456789"
NO_DATABASE = "postgresql://nobody@127.0.0.1:1/none"  # nothing listens on port 1


@pytest.fixture
def db_url():
    """An emptied database. ``make test`` provides one; without it these tests are skipped."""
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        if os.environ.get("CI"):
            pytest.fail("TEST_DATABASE_URL is not set")
        pytest.skip("needs PostgreSQL: run make test")
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS messages, rate_hits")
    return url


class App:
    """One replica."""

    def __init__(self, url, peer="203.0.113.9", **overrides) -> None:
        values = {"invite_code": CODE, "admin_secret": ADMIN, "database_url": url}
        self.settings = dataclasses.replace(Settings(), **(values | overrides))
        self.storage = Storage(self.settings.database_url)
        self.book = Guestbook(
            self.storage,
            self.settings.invite_code,
            self.settings.posts_per_minute,
            self.settings.global_posts_per_minute,
        )
        metrics = Metrics(self.book)
        self.public = TestClient(public_app(self.book, self.settings, metrics), client=(peer, 5000))
        self.internal = TestClient(internal_app(self.book, self.settings, metrics))

    def post(self, name="Ada", message="Hello", code=CODE, headers=None, **extra):
        body = {"name": name, "message": message, "invite_code": code, **extra}
        return self.public.post("/api/messages", json=body, headers=headers)

    def count(self):
        return self.storage.state()[1]


def _factory(url):
    apps = []

    def make(**kwargs):
        apps.append(App(url, **kwargs))
        return apps[-1]

    yield make
    for app in apps:
        app.storage.close()


@pytest.fixture
def make_app(db_url):
    yield from _factory(db_url)


@pytest.fixture
def make_app_without_database():
    yield from _factory(NO_DATABASE)


@pytest.fixture
def app(make_app):
    return make_app()


@pytest.fixture
def json_log(caplog):
    """Everything logged, formatted as it would be on stdout."""
    caplog.set_level(logging.DEBUG)
    caplog.handler.setFormatter(JsonFormatter())
    return caplog
