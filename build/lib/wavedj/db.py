"""SQLite storage with simple versioned migrations.

One shared connection guarded by a lock. All queries are tiny, so calling them
directly from async handlers is fine on this hardware.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable

MIGRATIONS: list[str] = [
    # v1
    """
    CREATE TABLE tracks(
        id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL,
        relpath TEXT NOT NULL,
        folder TEXT NOT NULL,
        title TEXT,
        artist TEXT,
        duration REAL,
        mtime REAL,
        size INTEGER,
        UNIQUE(kind, relpath)
    );
    CREATE INDEX tracks_folder ON tracks(kind, folder);

    CREATE TABLE playlists(
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        kind TEXT NOT NULL,
        type TEXT NOT NULL DEFAULT 'manual',
        auto_folder TEXT,
        shuffle INTEGER NOT NULL DEFAULT 0,
        repeat INTEGER NOT NULL DEFAULT 1
    );

    CREATE TABLE playlist_items(
        id INTEGER PRIMARY KEY,
        playlist_id INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
        track_id INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
        position INTEGER NOT NULL
    );
    CREATE INDEX playlist_items_pl ON playlist_items(playlist_id, position);

    CREATE TABLE ann_rules(
        playlist_id INTEGER PRIMARY KEY REFERENCES playlists(id) ON DELETE CASCADE,
        enabled INTEGER NOT NULL DEFAULT 1,
        every_n INTEGER NOT NULL DEFAULT 4,
        in_a_row INTEGER NOT NULL DEFAULT 1
    );

    CREATE TABLE sets(
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        music_playlist_id INTEGER REFERENCES playlists(id) ON DELETE SET NULL,
        announcement_playlist_id INTEGER REFERENCES playlists(id) ON DELETE SET NULL
    );

    CREATE TABLE schedules(
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL DEFAULT '',
        enabled INTEGER NOT NULL DEFAULT 1,
        days_mask INTEGER NOT NULL DEFAULT 127,
        date TEXT,
        time TEXT NOT NULL,
        action TEXT NOT NULL,
        set_id INTEGER REFERENCES sets(id) ON DELETE SET NULL,
        volume INTEGER,
        fade_s REAL NOT NULL DEFAULT 0,
        last_fired TEXT
    );

    CREATE TABLE settings(
        key TEXT PRIMARY KEY,
        value TEXT
    );
    """,
]


class DB:
    def __init__(self, path: Path | str):
        self.path = str(path)
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
        self.migrate()

    def migrate(self) -> None:
        with self.lock:
            version = self.conn.execute("PRAGMA user_version").fetchone()[0]
            for i, sql in enumerate(MIGRATIONS[version:], start=version + 1):
                self.conn.executescript("BEGIN;" + sql + f"PRAGMA user_version={i};COMMIT;")

    # --- generic helpers -------------------------------------------------
    def all(self, sql: str, params: Iterable[Any] = ()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, tuple(params)).fetchall()]

    def one(self, sql: str, params: Iterable[Any] = ()) -> dict | None:
        with self.lock:
            r = self.conn.execute(sql, tuple(params)).fetchone()
            return dict(r) if r else None

    def scalar(self, sql: str, params: Iterable[Any] = ()) -> Any:
        with self.lock:
            r = self.conn.execute(sql, tuple(params)).fetchone()
            return r[0] if r else None

    def execute(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self.lock:
            return self.conn.execute(sql, tuple(params))

    def executemany(self, sql: str, seq: Iterable[Iterable[Any]]) -> None:
        with self.lock:
            self.conn.executemany(sql, seq)

    def transaction(self):
        return _Tx(self)

    # --- settings (JSON values) -----------------------------------------
    def get_setting(self, key: str, default: Any = None) -> Any:
        v = self.scalar("SELECT value FROM settings WHERE key=?", (key,))
        if v is None:
            return default
        try:
            return json.loads(v)
        except ValueError:
            return default

    def set_setting(self, key: str, value: Any) -> None:
        self.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value)),
        )

    def close(self) -> None:
        with self.lock:
            self.conn.close()


class _Tx:
    def __init__(self, db: DB):
        self.db = db

    def __enter__(self):
        self.db.lock.acquire()
        self.db.conn.execute("BEGIN")
        return self.db

    def __exit__(self, exc_type, exc, tb):
        try:
            self.db.conn.execute("ROLLBACK" if exc_type else "COMMIT")
        finally:
            self.db.lock.release()
        return False
