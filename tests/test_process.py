"""The real server as a process: the page over its event stream, and stopping it."""

import contextlib
import json
import os
import pty
import queue
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
from conftest import CODE

from guestbook.server import free_port

ROOT = Path(__file__).parent.parent


class Server:
    def __init__(self, tmp_path, **env):
        self.port = free_port("127.0.0.1", 0)
        self.internal = free_port("127.0.0.1", 0, taken=(self.port,))
        self.url = f"http://127.0.0.1:{self.port}"
        base = {"PATH": os.environ["PATH"], "DB_PATH": str(tmp_path / "p.db")}
        ports = {"PORT": str(self.port), "INTERNAL_PORT": str(self.internal)}
        self.log = tmp_path / "server.log"
        with self.log.open("w") as out:
            self.process = subprocess.Popen(
                [sys.executable, "-m", "guestbook"],
                cwd=ROOT,
                env=base | ports | {"INVITE_CODE": CODE} | env,
                stdout=out,
                stderr=subprocess.STDOUT,
            )
        wait_until_up(self.url)


def wait_until_up(url):
    for _ in range(100):
        try:
            if httpx.get(url + "/ready").status_code == 200:
                return
        except httpx.TransportError:
            time.sleep(0.1)
    raise AssertionError(f"{url} never became ready")


class Tab:
    """What the page's script does: hold an event stream open and post events."""

    def __init__(self, url):
        self.url = url
        self.sid = secrets.token_hex(16)
        self.messages: queue.Queue = queue.Queue()
        self.ended = threading.Event()
        threading.Thread(target=self._read, daemon=True).start()
        self.tree = self.next("init")["root"]

    def _read(self):
        key = secrets.token_hex(8)
        headers = {"Cookie": f"indah_sid_{key}={self.sid}"}
        try:
            # A test that kills the server cuts the stream short, which is expected.
            with (
                contextlib.suppress(httpx.HTTPError),
                httpx.stream(
                    "GET", f"{self.url}/api/stream?k={key}", headers=headers, timeout=30
                ) as response,
            ):
                for line in response.iter_lines():
                    if line.startswith("data: "):
                        self.messages.put(json.loads(line[6:]))
        finally:
            self.ended.set()

    def next(self, kind):
        while True:
            message = self.messages.get(timeout=5)
            if message["type"] == kind:
                return message

    def node(self, kind, label="", node=None):
        node = node or self.tree
        if node["type"] == kind and node.get("props", {}).get("label", "").startswith(label):
            return node
        for child in node.get("children") or []:
            found = self.node(kind, label, child)
            if found:
                return found
        return None

    def send(self, node, event, payload, headers=None):
        body = {"sid": self.sid, "component": node["id"], "event": event, "payload": payload}
        return httpx.post(self.url + "/api/event", json=body, headers=headers)

    def submit(self, name, message, code, headers=None):
        for kind, label, value in (
            ("textinput", "Your name", name),
            ("textarea", "Message", message),
            ("textinput", "Invite code", code),
        ):
            self.send(self.node(kind, label), "input", {"value": value}, headers)
        return self.send(self.node("button"), "click", {}, headers)

    def wait_for(self, text):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if text in json.dumps(self.next("patch")):
                return
        raise AssertionError(f"never saw {text!r}")


@pytest.fixture
def server(tmp_path):
    server = Server(tmp_path)
    yield server
    server.process.kill()
    server.process.wait()


def messages(server):
    return httpx.get(server.url + "/api/messages").json()["messages"]


def test_posts_appear_in_other_tabs(server):
    first, second = Tab(server.url), Tab(server.url)
    assert first.submit("Ada", "from the page", CODE).status_code == 200
    first.wait_for("from the page")
    second.wait_for("from the page")
    body = {"name": "Bob", "message": "from the api", "invite_code": CODE}
    assert httpx.post(server.url + "/api/messages", json=body).status_code == 201
    first.wait_for("from the api")
    second.wait_for("from the api")


def test_page_uses_the_same_rules(server):
    tab = Tab(server.url)
    tab.submit("Ada", "no code", "wrong")
    tab.wait_for("invite code is not right")
    assert messages(server) == []


def test_page_rate_limit_ignores_spoofed_addresses(server):
    """Also shows uvicorn is not trusting headers from 127.0.0.1 on its own."""
    tab = Tab(server.url)
    for i in range(6):
        tab.submit("Ada", f"m{i}", CODE, {"X-Forwarded-For": f"198.51.100.{i}"})
    tab.wait_for("Too many posts")
    assert len(messages(server)) == 5


def test_page_counts_the_address_of_each_click(tmp_path):
    """Behind a trusted proxy the limit follows who clicks, not who opened the tab."""
    server = Server(tmp_path, TRUSTED_PROXIES="127.0.0.1")
    try:
        tab = Tab(server.url)
        for i in range(6):
            tab.submit("Ada", f"m{i}", CODE, {"X-Forwarded-For": f"198.51.100.{i}"})
        tab.wait_for("m5")
        assert len(messages(server)) == 6
    finally:
        server.process.kill()
        server.process.wait()


def test_sigterm_with_open_streams_exits_promptly(server):
    tabs = [Tab(server.url), Tab(server.url)]
    started = time.monotonic()
    server.process.send_signal(signal.SIGTERM)
    assert server.process.wait(timeout=10) == 0
    assert time.monotonic() - started < 6  # DRAIN_SECONDS is 3
    for tab in tabs:
        tab.next("reconnect")
        assert tab.ended.wait(2)
    log = server.log.read_text()
    assert "Traceback" not in log
    assert CODE not in log
    assert all(json.loads(line) for line in log.splitlines())


def test_make_dev_stops_quietly_on_ctrl_c(tmp_path):
    pid, terminal = pty.fork()
    if pid == 0:
        os.chdir(ROOT)
        for name in ("MAKEFLAGS", "MAKELEVEL", "MFLAGS"):
            os.environ.pop(name, None)
        os.environ["DB_PATH"] = str(tmp_path / "dev.db")
        os.execvp("make", ["make", "dev"])
    output = b""

    def read_until(marker):
        nonlocal output
        while marker not in output:
            output += os.read(terminal, 4096)

    try:
        read_until(b'"starting"')
        url = re.search(rb"Guestbook: (\S+)/", output).group(1).decode()
        wait_until_up(url)
        tab = Tab(url)
        os.write(terminal, b"\x03")
        try:
            read_until(b"never printed")
        except OSError:  # the terminal closed: everything on it has exited
            pass
        os.waitpid(pid, 0)
    finally:
        os.close(terminal)
    assert tab.ended.wait(2)
    after = output.split(b"^C", 1)[1]
    for noise in (b"Error", b"Traceback", b"make:"):
        assert noise not in after, after
    with pytest.raises(httpx.TransportError):
        httpx.get(url + "/health")
    with pytest.raises(ProcessLookupError):  # nothing left in its process group
        os.killpg(pid, 0)
