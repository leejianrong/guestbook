"""Run a command with a throwaway PostgreSQL: ``with_postgres.py VARIABLE command...``.

If ``VARIABLE`` is already set, the command runs as it is. Otherwise a container is started on
a free local port, ``VARIABLE`` gets its connection string, and the container is removed
afterwards.
"""

import os
import signal
import subprocess
import sys
import time

IMAGE = (
    "docker.io/library/postgres:17-alpine"
    "@sha256:84962f84a57fd2e6333de040999ad81cb6497e10bbf428579955fec06c5db325"
)


def podman(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["podman", *args], capture_output=True, text=True, check=False)


def main() -> int:
    variable, *command = sys.argv[1:]
    if os.environ.get(variable):
        os.execvp(command[0], command)
    name = f"guestbook-db-{os.getpid()}"
    child: subprocess.Popen | None = None

    def forward(signum: int, _frame) -> None:
        if child:
            child.send_signal(signum)
        else:
            raise KeyboardInterrupt

    def ignore(_signum: int, _frame) -> None:
        # Ctrl+C reaches the command directly. Wait for it, then clean up.
        if not child:
            raise KeyboardInterrupt

    signal.signal(signal.SIGINT, ignore)
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, forward)
    try:
        started = podman(
            "run", "-d", "--name", name, "-p", "127.0.0.1::5432",
            # No password: it only listens on this machine and lives as long as the command.
            "-e", "POSTGRES_HOST_AUTH_METHOD=trust", "-e", "POSTGRES_USER=guestbook",
            "--tmpfs", "/var/lib/postgresql/data", IMAGE,
        )  # fmt: skip
        if started.returncode:
            print(f"Could not start PostgreSQL with podman:\n{started.stderr}", file=sys.stderr)
            return 1
        for _ in range(300):
            # -h: the server that runs only while the database is set up has no TCP.
            if not podman("exec", name, "pg_isready", "-h", "127.0.0.1", "-q").returncode:
                break
            time.sleep(0.1)
        else:
            print(podman("logs", name).stderr, file=sys.stderr)
            return 1
        port = podman("port", name, "5432").stdout.strip().rpartition(":")[2]
        url = f"postgresql://guestbook@127.0.0.1:{port}/guestbook"
        child = subprocess.Popen(command, env={**os.environ, variable: url})
        return child.wait()
    except KeyboardInterrupt:
        return 130
    finally:
        podman("rm", "--force", "--time", "2", "--volumes", name)


if __name__ == "__main__":
    sys.exit(main())
