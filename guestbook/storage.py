"""PostgreSQL storage, shared by every replica. Plain Python: no web or UI imports."""

import math
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime

import psycopg
from psycopg_pool import ConnectionPool

# Replicas start at the same moment, and "IF NOT EXISTS" alone can still collide, so creating
# the tables happens behind a database lock.
_SCHEMA = (
    "SELECT pg_advisory_xact_lock(hashtextextended('guestbook:schema', 0))",
    "CREATE TABLE IF NOT EXISTS messages ("
    "id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, name text NOT NULL, "
    "message text NOT NULL, request_id text UNIQUE, "
    "created_at timestamptz NOT NULL DEFAULT now())",
    "CREATE TABLE IF NOT EXISTS rate_hits (key text NOT NULL, at timestamptz NOT NULL)",
    "CREATE INDEX IF NOT EXISTS rate_hits_key_at ON rate_hits (key, at)",
    "CREATE INDEX IF NOT EXISTS rate_hits_at ON rate_hits (at)",
)
_COLUMNS = "id, name, message, created_at"


class Unavailable(Exception):
    """The database cannot be reached, or did not answer in time."""


class RateLimited(Exception):
    def __init__(self, wait: int) -> None:
        super().__init__(f"retry in {wait} seconds")
        self.wait = wait


@dataclass(frozen=True)
class Message:
    id: int
    name: str
    message: str
    created_at: str  # ISO 8601, UTC


def _message(row: tuple[int, str, str, datetime]) -> Message:
    return Message(*row[:3], row[3].astimezone(UTC).isoformat(timespec="seconds"))


class Storage:
    def __init__(self, url: str = "", pool_size: int = 8) -> None:
        """``url`` is a connection string. Empty means the standard ``PG*`` variables."""
        self._schema_ready = False
        self._schema_lock = threading.Lock()
        self._pool = ConnectionPool(
            url,
            min_size=1,
            max_size=pool_size,
            timeout=3,
            reconnect_timeout=10,  # keeps the retry delay short after a database restart
            check=ConnectionPool.check_connection,  # drop connections a restart has killed
            kwargs={
                "connect_timeout": 3,
                "options": "-c statement_timeout=5000 -c lock_timeout=3000",
                "tcp_user_timeout": 5000,  # a lost node must not hang a request
            },
            open=False,
        )
        self._pool.open(wait=False)  # start even when the database is not there yet

    @contextmanager
    def _transaction(self) -> Iterator[psycopg.Connection]:
        try:
            if not self._schema_ready:
                self._create_schema()
            with self._pool.connection() as conn:  # commits, or rolls back on an exception
                yield conn
        except psycopg.errors.UndefinedTable as error:  # the database was replaced
            self._schema_ready = False
            raise Unavailable from error
        except psycopg.OperationalError as error:  # includes pool and statement timeouts
            raise Unavailable from error

    def _create_schema(self) -> None:
        with self._schema_lock:
            if self._schema_ready:
                return
            with self._pool.connection() as conn:
                for statement in _SCHEMA:
                    conn.execute(statement)
            self._schema_ready = True

    @staticmethod
    def _lock(conn: psycopg.Connection, key: str) -> None:
        """Until the transaction ends, only one replica at a time counts for ``key``."""
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (key,))

    @staticmethod
    def _count_hit(conn: psycopg.Connection, key: str, limit: int, window: float) -> None:
        """Record a hit for ``key``, or raise ``RateLimited``. Call ``_lock(key)`` first."""
        # Clear a few expired rows each time, whoever's they are, so the table stays small.
        conn.execute(
            "DELETE FROM rate_hits WHERE ctid IN (SELECT ctid FROM rate_hits "
            "WHERE at <= clock_timestamp() - make_interval(secs => %s) "
            "LIMIT 100 FOR UPDATE SKIP LOCKED)",
            (window,),
        )
        count, wait = conn.execute(
            "SELECT count(*), extract(epoch FROM "
            "min(at) + make_interval(secs => %s) - clock_timestamp()) FROM rate_hits "
            "WHERE key = %s AND at > clock_timestamp() - make_interval(secs => %s)",
            (window, key, window),
        ).fetchone()
        if count >= limit:
            raise RateLimited(max(1, math.ceil(wait)))
        conn.execute("INSERT INTO rate_hits VALUES (%s, clock_timestamp())", (key,))

    def hit(self, key: str, limit: int, window: float = 60) -> None:
        with self._transaction() as conn:
            self._lock(conn, key)
            self._count_hit(conn, key, limit, window)

    def add(
        self,
        name: str,
        message: str,
        request_id: str | None,
        limit: int,
        window: float = 60,
    ) -> tuple[Message, bool]:
        """Save a message, counting it against the limit for everyone.

        The same ``request_id`` twice saves once: returns ``(message, False)`` the second time,
        so a browser can safely send again when it never saw the answer.
        """
        with self._transaction() as conn:
            self._lock(conn, "all")  # also serialises repeats of one request_id
            if request_id:
                row = conn.execute(
                    f"SELECT {_COLUMNS} FROM messages WHERE request_id = %s",  # noqa: S608
                    (request_id,),
                ).fetchone()
                if row:
                    return _message(row), False
            self._count_hit(conn, "all", limit, window)
            row = conn.execute(
                "INSERT INTO messages (name, message, request_id) VALUES (%s, %s, %s) "  # noqa: S608
                f"RETURNING {_COLUMNS}",
                (name, message, request_id),
            ).fetchone()
        return _message(row), True

    def recent(self, limit: int = 100) -> list[Message]:
        """Newest first."""
        with self._transaction() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM messages ORDER BY id DESC LIMIT %s",  # noqa: S608
                (limit,),
            ).fetchall()
        return [_message(row) for row in rows]

    def delete(self, message_id: int) -> bool:
        with self._transaction() as conn:
            return conn.execute("DELETE FROM messages WHERE id = %s", (message_id,)).rowcount == 1

    def state(self) -> tuple[int, int]:
        """``(newest id, count)``. Changes whenever a message is added or deleted."""
        with self._transaction() as conn:
            return conn.execute("SELECT coalesce(max(id), 0), count(*) FROM messages").fetchone()

    def ready(self) -> bool:
        try:
            with self._transaction() as conn:
                conn.execute("SELECT 1 FROM messages, rate_hits LIMIT 1")
        except Unavailable:
            return False
        return True

    def close(self) -> None:
        self._pool.close()
