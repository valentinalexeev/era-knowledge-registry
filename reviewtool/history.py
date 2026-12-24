"""What this person has opened and decided before, kept on this computer only.

It holds the plain text of skills, because a comparison needs it. The file is readable by its owner alone.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from pathlib import Path


class History:
    def __init__(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = folder / "history.sqlite"
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS skills(content_hash BLOB PRIMARY KEY, title TEXT, body TEXT, first_opened INTEGER);
            -- item_id holds the content hash for suspend, revoke and lift.
            CREATE TABLE IF NOT EXISTS decisions(
                item_id BLOB, account TEXT, decision TEXT, at INTEGER, seconds_open INTEGER, acknowledged INTEGER);
            """
        )

    def _run(self, sql: str, *args) -> list[tuple]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def remember(self, content_hash: bytes, title: str, body: str) -> None:
        self._run("INSERT OR IGNORE INTO skills VALUES(?,?,?,?)", content_hash, title, body, int(time.time()))

    def title(self, content_hash: bytes) -> str | None:
        found = self._run("SELECT title FROM skills WHERE content_hash=?", content_hash)
        return found[0][0] if found else None

    def others(self, content_hash: bytes) -> list[tuple[bytes, str, str]]:
        return self._run("SELECT content_hash, title, body FROM skills WHERE content_hash<>?", content_hash)

    def decided(self, item_id: bytes, account: str, decision: str, seconds_open: float, acknowledged: int) -> None:
        self._run("INSERT INTO decisions VALUES(?,?,?,?,?,?)", item_id, account, decision, int(time.time()), int(seconds_open), acknowledged)
