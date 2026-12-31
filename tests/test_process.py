"""Real server processes sharing one database, and stopping them."""

import json
import os
import pty
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from conftest import CODE

from guestbook.server import free_port

ROOT = Path(__file__).parent.parent


class Server:
    def __init__(self, tmp_path, url, name, **env):
        self.port = free_port("127.0.0.1", 0)
        self.internal = free_port("127.0.0.1", 0, taken=(self.port,))
        self.url = f"http://127.0.0.1:{self.port}"
        base = {"PATH": os.environ["PATH"], "DATABASE_URL": url, "POD_NAME": name}
        ports = {"PORT": str(self.port), "INTERNAL_PORT": str(self.internal)}
        self.log = tmp_path / f"{name}.log"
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


@pytest.fixture
def servers(tmp_path, db_url):
    started = []

    def make(name="pod-a", **env):
        started.append(Server(tmp_path, db_url, name, **env))
        return started[-1]

    yield make
    for server in started:
        server.process.kill()
        server.process.wait()


def post(server, message, **headers):
    body = {"name": "Ada", "message": message, "invite_code": CODE}
    return httpx.post(server.url + "/api/messages", json=body, headers=headers)


def test_two_processes_share_messages_and_limits(servers):
    a, b = servers("pod-a"), servers("pod-b")
    codes = [post((a, b)[i % 2], f"m{i}").status_code for i in range(6)]
    assert codes == [201] * 5 + [429]
    for server, pod in ((a, "pod-a"), (b, "pod-b")):
        listed = httpx.get(server.url + "/api/messages")
        assert listed.headers["x-guestbook-pod"] == pod
        assert len(listed.json()["messages"]) == 5


def test_uvicorn_does_not_trust_forwarded_headers_by_itself(servers):
    server = servers()
    codes = [
        post(server, "m", **{"X-Forwarded-For": f"198.51.100.{i}"}).status_code for i in range(6)
    ]
    assert codes[-1] == 429


def test_sigterm_exits_cleanly_and_logs_no_secrets(servers, db_url):
    server = servers()
    with httpx.Client(base_url=server.url) as client:  # leaves an idle connection open
        client.get("/api/messages")
        post(server, "hello")
        server.process.send_signal(signal.SIGTERM)
        assert server.process.wait(timeout=8) == 0
    log = server.log.read_text()
    assert "Traceback" not in log
    assert CODE not in log and db_url not in log
    assert all(json.loads(line) for line in log.splitlines())


@pytest.mark.skipif(not shutil.which("podman"), reason="needs podman")
def test_make_dev_stops_quietly_on_ctrl_c_and_removes_its_database():
    pid, terminal = pty.fork()
    if pid == 0:
        os.chdir(ROOT)
        for name in ("MAKEFLAGS", "MAKELEVEL", "MFLAGS", "DATABASE_URL"):
            os.environ.pop(name, None)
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
        containers = database_containers()
        os.write(terminal, b"\x03")
        try:
            read_until(b"never printed")
        except OSError:  # the terminal closed: everything on it has exited
            pass
        os.waitpid(pid, 0)
    finally:
        os.close(terminal)
    assert output.split(b"^C", 1)[1].strip() == b""
    with pytest.raises(httpx.TransportError):
        httpx.get(url + "/health")
    with pytest.raises(ProcessLookupError):  # nothing left in its process group
        os.killpg(pid, 0)
    [started] = containers - database_containers()
    assert started.startswith("guestbook-db-")


def database_containers():
    names = subprocess.run(
        ["podman", "ps", "-a", "--format", "{{.Names}}"], capture_output=True, text=True
    ).stdout.split()
    return {name for name in names if name.startswith("guestbook-db-")}
