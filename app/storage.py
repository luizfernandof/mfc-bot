"""Tiny SQLite-backed key/value storage.

Used for:
- MFC access/refresh tokens (refresh tokens are rotated on every use);
- pending per-chat actions (confirmations / category selection);
- processed Telegram update ids (idempotency cache).
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any


class Storage:
    def __init__(self, path: str) -> None:
        self.path = path
        if path != ":memory:":
            directory = os.path.dirname(os.path.abspath(path))
            os.makedirs(directory, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        if path != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS kv (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS processed_updates (
                    update_id TEXT PRIMARY KEY,
                    response TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            self._conn.commit()

    # --- key/value -----------------------------------------------------
    def get(self, key: str) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM kv WHERE key = ?", (key,)
            ).fetchone()
        return row[0] if row else None

    def set(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO kv (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )
            self._conn.commit()

    def delete(self, key: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM kv WHERE key = ?", (key,))
            self._conn.commit()

    def get_json(self, key: str) -> Any | None:
        raw = self.get(key)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return None

    def set_json(self, key: str, value: Any) -> None:
        self.set(key, json.dumps(value, ensure_ascii=False))

    # --- update idempotency --------------------------------------------
    def get_processed_response(self, update_id: str | int) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT response FROM processed_updates WHERE update_id = ?",
                (str(update_id),),
            ).fetchone()
        return row[0] if row else None

    def save_processed_response(self, update_id: str | int, response: str) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO processed_updates (update_id, response, created_at)
                VALUES (?, ?, ?)
                """,
                (
                    str(update_id),
                    response,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()
