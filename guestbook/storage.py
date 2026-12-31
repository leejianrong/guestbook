"""SQLite storage. Plain Python: no web or UI imports."""

import sqlite3
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path


@dataclass(frozen=True)
class Message:
    id: int
    name: str
    message: str
    created_at: str  # ISO 8601, UTC


class Storage:
    def __init__(self, path: str) -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False, timeout=2)
        with self._lock, self._db:
            self._db.execute("PRAGMA journal_mode=WAL")
            # AUTOINCREMENT: the id of a deleted message is never given to a new one.
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS messages ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, "
                "message TEXT NOT NULL, created_at TEXT NOT NULL)"
            )

    def add(self, name: str, message: str) -> Message:
        created_at = datetime.now(UTC).isoformat(timespec="seconds")
        with self._lock, self._db:
            cursor = self._db.execute(
                "INSERT INTO messages (name, message, created_at) VALUES (?, ?, ?)",
                (name, message, created_at),
            )
        return Message(cursor.lastrowid, name, message, created_at)

    def recent(self, limit: int = 100) -> list[Message]:
        """Newest first."""
        with self._lock:
            rows = self._db.execute(
                "SELECT id, name, message, created_at FROM messages ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [Message(*row) for row in rows]

    def delete(self, message_id: int) -> bool:
        with self._lock, self._db:
            cursor = self._db.execute("DELETE FROM messages WHERE id = ?", (message_id,))
        return cursor.rowcount == 1

    def count(self) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]

    def ready(self) -> bool:
        try:
            with self._lock:
                self._db.execute("SELECT 1 FROM messages LIMIT 1").fetchall()
        except sqlite3.Error:
            return False
        return True

    def close(self) -> None:
        with self._lock:
            self._db.close()
