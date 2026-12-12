"""Durable operation log backed by SQLite.

The server never stores document snapshots: a room is the ordered list of
ops it has accepted. Replaying that log rebuilds the document, and it is
also what powers the history time-travel view.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS ops (
    room TEXT    NOT NULL,
    seq  INTEGER NOT NULL,
    ts   REAL    NOT NULL,
    site TEXT    NOT NULL,
    op   TEXT    NOT NULL,
    PRIMARY KEY (room, seq)
);
CREATE TABLE IF NOT EXISTS rooms (
    room    TEXT PRIMARY KEY,
    lang    TEXT NOT NULL DEFAULT 'python',
    created REAL NOT NULL
);
"""


@dataclass(slots=True)
class LogEntry:
    seq: int
    ts: float
    site: str
    op: dict[str, Any]

    def to_json(self) -> dict[str, Any]:
        return {"seq": self.seq, "ts": self.ts, "site": self.site, "op": self.op}


class Storage:
    def __init__(self, path: str = ":memory:") -> None:
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        with self._lock:
            if path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(SCHEMA)

    # sync implementations -------------------------------------------------
    def _load(self, room: str) -> tuple[str, list[LogEntry]]:
        with self._lock:
            row = self._conn.execute("SELECT lang FROM rooms WHERE room=?", (room,)).fetchone()
            if row is None:
                self._conn.execute(
                    "INSERT INTO rooms(room, created) VALUES (?, ?)", (room, time.time())
                )
                self._conn.commit()
                lang = "python"
            else:
                lang = row[0]
            rows = self._conn.execute(
                "SELECT seq, ts, site, op FROM ops WHERE room=? ORDER BY seq", (room,)
            ).fetchall()
        return lang, [LogEntry(s, t, site, json.loads(op)) for s, t, site, op in rows]

    def _append(self, room: str, entries: list[LogEntry]) -> None:
        with self._lock:
            self._conn.executemany(
                "INSERT INTO ops(room, seq, ts, site, op) VALUES (?, ?, ?, ?, ?)",
                [(room, e.seq, e.ts, e.site, json.dumps(e.op)) for e in entries],
            )
            self._conn.commit()

    def _set_lang(self, room: str, lang: str) -> None:
        with self._lock:
            self._conn.execute("UPDATE rooms SET lang=? WHERE room=?", (lang, room))
            self._conn.commit()

    # async facade (keeps the event loop free while SQLite does I/O) -------
    async def load(self, room: str) -> tuple[str, list[LogEntry]]:
        return await asyncio.to_thread(self._load, room)

    async def append(self, room: str, entries: list[LogEntry]) -> None:
        if entries:
            await asyncio.to_thread(self._append, room, entries)

    async def set_lang(self, room: str, lang: str) -> None:
        await asyncio.to_thread(self._set_lang, room, lang)

    def close(self) -> None:
        with self._lock:
            self._conn.close()
