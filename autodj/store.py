"""Playlists, announcement rules and sets (data access only)."""
from __future__ import annotations

from .config import KINDS
from .db import DB
from .library import Library, LibraryError, clean_folder

PLAYLIST_COLS = "id, name, kind, type, auto_folder, shuffle, repeat"


class StoreError(ValueError):
    pass


class Store:
    def __init__(self, db: DB, library: Library):
        self.db = db
        self.library = library

    # --- playlists -------------------------------------------------------
    def playlists(self, kind: str | None = None) -> list[dict]:
        sql = f"SELECT {PLAYLIST_COLS} FROM playlists"
        params: list = []
        if kind:
            sql += " WHERE kind=?"
            params.append(kind)
        sql += " ORDER BY name COLLATE NOCASE"
        rows = self.db.all(sql, params)
        for r in rows:
            self._decorate(r)
            r["count"] = len(self.track_ids(r["id"], r))
        return rows

    def playlist(self, pid: int | None) -> dict | None:
        if pid is None:
            return None
        r = self.db.one(f"SELECT {PLAYLIST_COLS} FROM playlists WHERE id=?", (pid,))
        if r:
            self._decorate(r)
        return r

    def _decorate(self, r: dict) -> None:
        r["shuffle"] = bool(r["shuffle"])
        r["repeat"] = bool(r["repeat"])
        if r["kind"] == "announcement":
            r["rule"] = self.rule(r["id"])

    def create_playlist(self, name: str, kind: str, type_: str = "manual", auto_folder: str | None = None,
                        shuffle: bool = False, repeat: bool = True) -> int:
        name = (name or "").strip()
        if not name:
            raise StoreError("name required")
        if kind not in KINDS:
            raise StoreError("invalid kind")
        if type_ not in ("manual", "auto"):
            raise StoreError("invalid type")
        folder = clean_folder(auto_folder) if type_ == "auto" else None
        cur = self.db.execute(
            "INSERT INTO playlists(name, kind, type, auto_folder, shuffle, repeat) VALUES(?,?,?,?,?,?)",
            (name, kind, type_, folder, int(shuffle), int(repeat)),
        )
        pid = cur.lastrowid
        if kind == "announcement":
            self.db.execute("INSERT INTO ann_rules(playlist_id) VALUES(?)", (pid,))
        return pid

    def update_playlist(self, pid: int, **fields) -> None:
        pl = self.playlist(pid)
        if not pl:
            raise StoreError("playlist not found")
        sets, params = [], []
        if "name" in fields and fields["name"] is not None:
            name = fields["name"].strip()
            if not name:
                raise StoreError("name required")
            sets.append("name=?")
            params.append(name)
        if "auto_folder" in fields and fields["auto_folder"] is not None and pl["type"] == "auto":
            sets.append("auto_folder=?")
            params.append(clean_folder(fields["auto_folder"]))
        for key in ("shuffle", "repeat"):
            if key in fields and fields[key] is not None:
                sets.append(f"{key}=?")
                params.append(int(bool(fields[key])))
        if sets:
            self.db.execute(f"UPDATE playlists SET {', '.join(sets)} WHERE id=?", (*params, pid))

    def delete_playlist(self, pid: int) -> None:
        self.db.execute("DELETE FROM playlists WHERE id=?", (pid,))

    def track_ids(self, pid: int, pl: dict | None = None) -> list[int]:
        pl = pl or self.playlist(pid)
        if not pl:
            return []
        if pl["type"] == "auto":
            folder = pl["auto_folder"] or ""
            try:
                tracks = self.library.tracks(pl["kind"], folder if folder else None, recursive=True)
            except LibraryError:
                return []
            return [t["id"] for t in tracks]
        rows = self.db.all(
            "SELECT track_id FROM playlist_items WHERE playlist_id=? ORDER BY position, id", (pid,)
        )
        return [r["track_id"] for r in rows]

    def playlist_tracks(self, pid: int) -> list[dict]:
        ids = self.track_ids(pid)
        by_id = self.library.tracks_by_ids(ids)
        return [by_id[i] for i in ids if i in by_id]

    def _check_manual(self, pid: int) -> dict:
        pl = self.playlist(pid)
        if not pl:
            raise StoreError("playlist not found")
        if pl["type"] != "manual":
            raise StoreError("auto playlists follow their folder and cannot be edited")
        return pl

    def _valid_track_ids(self, pl: dict, track_ids: list[int]) -> list[int]:
        found = self.library.tracks_by_ids(track_ids)
        bad = [i for i in track_ids if i not in found or found[i]["kind"] != pl["kind"]]
        if bad:
            raise StoreError("some tracks do not exist or are the wrong kind")
        return track_ids

    def set_items(self, pid: int, track_ids: list[int]) -> None:
        pl = self._check_manual(pid)
        track_ids = self._valid_track_ids(pl, track_ids)
        with self.db.transaction() as db:
            db.conn.execute("DELETE FROM playlist_items WHERE playlist_id=?", (pid,))
            db.conn.executemany(
                "INSERT INTO playlist_items(playlist_id, track_id, position) VALUES(?,?,?)",
                [(pid, t, i) for i, t in enumerate(track_ids)],
            )

    def add_items(self, pid: int, track_ids: list[int]) -> None:
        pl = self._check_manual(pid)
        track_ids = self._valid_track_ids(pl, track_ids)
        start = self.db.scalar("SELECT COALESCE(MAX(position)+1, 0) FROM playlist_items WHERE playlist_id=?", (pid,))
        self.db.executemany(
            "INSERT INTO playlist_items(playlist_id, track_id, position) VALUES(?,?,?)",
            [(pid, t, start + i) for i, t in enumerate(track_ids)],
        )

    # --- announcement rules -------------------------------------------------
    def rule(self, pid: int) -> dict:
        r = self.db.one("SELECT enabled, every_n, in_a_row FROM ann_rules WHERE playlist_id=?", (pid,))
        if not r:
            self.db.execute("INSERT OR IGNORE INTO ann_rules(playlist_id) VALUES(?)", (pid,))
            r = {"enabled": 1, "every_n": 4, "in_a_row": 1}
        return {"enabled": bool(r["enabled"]), "every_n": int(r["every_n"]), "in_a_row": int(r["in_a_row"])}

    def set_rule(self, pid: int, enabled: bool | None = None, every_n: int | None = None,
                 in_a_row: int | None = None) -> dict:
        pl = self.playlist(pid)
        if not pl or pl["kind"] != "announcement":
            raise StoreError("announcement playlist not found")
        cur = self.rule(pid)
        if enabled is not None:
            cur["enabled"] = bool(enabled)
        if every_n is not None:
            if not 1 <= int(every_n) <= 1000:
                raise StoreError("every X songs must be between 1 and 1000")
            cur["every_n"] = int(every_n)
        if in_a_row is not None:
            if not 1 <= int(in_a_row) <= 50:
                raise StoreError("in a row must be between 1 and 50")
            cur["in_a_row"] = int(in_a_row)
        self.db.execute(
            "UPDATE ann_rules SET enabled=?, every_n=?, in_a_row=? WHERE playlist_id=?",
            (int(cur["enabled"]), cur["every_n"], cur["in_a_row"], pid),
        )
        return cur

    # --- sets ------------------------------------------------------------------
    def sets(self) -> list[dict]:
        return self.db.all(
            "SELECT id, name, music_playlist_id, announcement_playlist_id FROM sets ORDER BY name COLLATE NOCASE"
        )

    def set(self, sid: int | None) -> dict | None:
        if sid is None:
            return None
        return self.db.one(
            "SELECT id, name, music_playlist_id, announcement_playlist_id FROM sets WHERE id=?", (sid,)
        )

    def _check_set_playlists(self, music_pid, ann_pid) -> None:
        if music_pid is not None:
            p = self.playlist(music_pid)
            if not p or p["kind"] != "music":
                raise StoreError("music playlist not found")
        if ann_pid is not None:
            p = self.playlist(ann_pid)
            if not p or p["kind"] != "announcement":
                raise StoreError("announcement playlist not found")

    def create_set(self, name: str, music_pid: int | None, ann_pid: int | None) -> int:
        name = (name or "").strip()
        if not name:
            raise StoreError("name required")
        self._check_set_playlists(music_pid, ann_pid)
        cur = self.db.execute(
            "INSERT INTO sets(name, music_playlist_id, announcement_playlist_id) VALUES(?,?,?)",
            (name, music_pid, ann_pid),
        )
        return cur.lastrowid

    def update_set(self, sid: int, name: str, music_pid: int | None, ann_pid: int | None) -> None:
        if not self.set(sid):
            raise StoreError("set not found")
        name = (name or "").strip()
        if not name:
            raise StoreError("name required")
        self._check_set_playlists(music_pid, ann_pid)
        self.db.execute(
            "UPDATE sets SET name=?, music_playlist_id=?, announcement_playlist_id=? WHERE id=?",
            (name, music_pid, ann_pid, sid),
        )

    def delete_set(self, sid: int) -> None:
        self.db.execute("DELETE FROM sets WHERE id=?", (sid,))
