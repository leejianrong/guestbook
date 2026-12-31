import dataclasses
import logging

import pytest
from fastapi.testclient import TestClient

from guestbook.config import Settings
from guestbook.logs import JsonFormatter
from guestbook.metrics import Metrics
from guestbook.service import Guestbook
from guestbook.storage import Storage
from guestbook.ui import UI
from guestbook.web import internal_app, public_app

CODE = "test-invite-7f3a"
ADMIN = "test-admin-secret-0123456789"


class App:
    def __init__(self, path, peer="203.0.113.9", **overrides) -> None:
        values = {"invite_code": CODE, "admin_secret": ADMIN, "db_path": str(path)}
        self.settings = dataclasses.replace(Settings(), **(values | overrides))
        self.storage = Storage(self.settings.db_path)
        self.book = Guestbook(
            self.storage,
            self.settings.invite_code,
            self.settings.posts_per_minute,
            self.settings.global_posts_per_minute,
        )
        metrics = Metrics(self.book)
        self.public = TestClient(
            public_app(self.book, UI(self.book, self.settings), self.settings, metrics),
            client=(peer, 5000),
        )
        self.internal = TestClient(internal_app(self.book, self.settings, metrics))

    def post(self, name="Ada", message="Hello", code=CODE, headers=None):
        body = {"name": name, "message": message, "invite_code": code}
        return self.public.post("/api/messages", json=body, headers=headers)


@pytest.fixture
def make_app(tmp_path):
    apps = []

    def make(**kwargs):
        app = App(tmp_path / "test.db", **kwargs)
        apps.append(app)
        return app

    yield make
    for app in apps:
        app.storage.close()


@pytest.fixture
def app(make_app):
    return make_app()


@pytest.fixture
def json_log(caplog):
    """Everything logged, formatted as it would be on stdout."""
    caplog.set_level(logging.DEBUG)
    caplog.handler.setFormatter(JsonFormatter())
    return caplog
