import sqlite3
import time
from pathlib import Path

# cached Telegram file_ids stay valid for the same bot
TTL_SECONDS = 0
MAX_ROWS = 10000


class Cache:
    """Maps a source URL to what was already sent (a video's Telegram file_id)."""

    def __init__(self, path: Path, ttl_seconds: int = TTL_SECONDS):
        self.ttl_seconds = ttl_seconds
        # With cache disabled, do not create, open, query or modify a SQLite file.
        # An old cache is left untouched for an explicit operator cleanup.
        self._db = None
        if ttl_seconds <= 0:
            return
        self._db = sqlite3.connect(path)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS cache (url TEXT PRIMARY KEY, kind TEXT, value TEXT, meta TEXT, created INTEGER)"
        )
        self._prune()

    def _prune(self) -> None:
        if self._db is None:
            return
        self._db.execute("DELETE FROM cache WHERE created <= ?", (int(time.time()) - self.ttl_seconds,))
        self._db.execute("DELETE FROM cache WHERE url IN (SELECT url FROM cache ORDER BY created DESC, url LIMIT -1 OFFSET ?)", (MAX_ROWS,))
        self._db.commit()

    def get(self, url: str) -> tuple[str, str, str] | None:
        if self._db is None:
            return None
        row = self._db.execute(
            "SELECT kind, value, meta FROM cache WHERE url = ? AND created > ?", (url, int(time.time()) - self.ttl_seconds)
        ).fetchone()
        return row

    def put(self, url: str, kind: str, value: str, meta: str = "") -> None:
        if self._db is None:
            return
        self._db.execute(
            "INSERT OR REPLACE INTO cache VALUES (?, ?, ?, ?, ?)", (url, kind, value, meta, int(time.time()))
        )
        self._prune()
