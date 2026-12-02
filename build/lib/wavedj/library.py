"""Media library: folder scanning, metadata, file watching, uploads.

Layout on disk:  <media>/music/<folder...>/<file>  and  <media>/announcements/...
A track's ``folder`` is its directory relative to the kind root ("" = root).
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import unicodedata
from pathlib import Path
from typing import Awaitable, Callable

from .config import KINDS, Config
from .db import DB

log = logging.getLogger("wavedj.library")

AUDIO_EXTS = {".mp3", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".flac", ".wav"}
TRACK_COLS = "id, kind, relpath, folder, title, artist, duration"


class LibraryError(ValueError):
    pass


def sanitize_name(name: str, *, allow_dot: bool = True) -> str:
    """Make a single path component safe for disk and Samba."""
    name = unicodedata.normalize("NFC", name).strip()
    name = name.replace("\\", "/").split("/")[-1]
    name = re.sub(r'[\x00-\x1f<>:"|?*]', "", name)
    name = name.strip(" .") if not allow_dot else name.strip(" ")
    if name in ("", ".", ".."):
        raise LibraryError("invalid name")
    return name[:180]


def clean_folder(folder: str | None) -> str:
    """Normalize a relative folder path ("a/b"). Rejects traversal."""
    if not folder:
        return ""
    parts = []
    for p in folder.replace("\\", "/").split("/"):
        p = p.strip()
        if p in ("", "."):
            continue
        if p == ".." or p.startswith("."):
            raise LibraryError("invalid folder")
        parts.append(sanitize_name(p, allow_dot=False))
    return "/".join(parts)


def read_metadata(path: Path) -> tuple[str | None, str | None, float | None]:
    """Title, artist and duration in seconds (None where unknown). Uses tinytag (MIT)."""
    try:
        from tinytag import TinyTag

        tag = TinyTag.get(str(path))
        title = (tag.title or "").strip() or None
        artist = (tag.artist or "").strip() or None
        dur = float(tag.duration) if tag.duration else None
        return title, artist, dur
    except Exception as e:  # corrupt / partially uploaded / unsupported file
        log.debug("metadata failed for %s: %s", path, e)
        return None, None, None


class Library:
    def __init__(self, cfg: Config, db: DB):
        self.cfg = cfg
        self.db = db
        self._on_change: list[Callable[[set[str]], Awaitable[None]]] = []
        self._scan_lock = asyncio.Lock()
        self._watch_restart = asyncio.Event()

    # --- storage health --------------------------------------------------------
    def storage_online(self) -> bool:
        """True when the media storage is present (its marker file exists)."""
        return self.cfg.marker.exists()

    def _external_configured(self) -> bool:
        try:
            for line in self.cfg.fstab_path.read_text().splitlines():
                parts = line.split()
                if len(parts) >= 2 and not line.lstrip().startswith("#") and parts[1] == str(self.cfg.media_dir):
                    return True
        except OSError:
            pass
        return False

    def ensure_marker(self) -> None:
        """On startup: mark the media folder as valid storage unless a configured
        USB drive / share is simply not mounted (offline)."""
        media = self.cfg.media_dir
        if not self.storage_online():
            if os.path.ismount(media) or not self._external_configured():
                try:
                    self.cfg.marker.write_text("waveDJ media storage - do not delete\n")
                except OSError as e:
                    log.warning("could not write storage marker: %s", e)
        if self.storage_online():
            for kind in KINDS:
                try:
                    self.root(kind).mkdir(parents=True, exist_ok=True)
                except OSError as e:
                    log.warning("cannot create %s: %s (check folder ownership)", self.root(kind), e)

    def pick_tmp_dir(self) -> Path:
        """Choose where uploads are spooled: the media drive's .tmp when it is
        online and writable (large uploads stay off the small eMMC), else
        data_dir/tmp. Applied through tempfile.tempdir, which uploads use."""
        import tempfile

        candidates = []
        if self.storage_online():
            candidates.append(self.cfg.media_dir / ".tmp")
        candidates.append(self.cfg.data_dir / "tmp")
        for d in candidates:
            try:
                d.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=d):
                    pass
            except OSError as e:
                log.warning("cannot use %s for uploads: %s", d, e)
                continue
            tempfile.tempdir = str(d)
            return d
        tempfile.tempdir = None
        return Path(tempfile.gettempdir())

    def _require_online(self) -> None:
        if not self.storage_online():
            raise LibraryError("Storage is offline - check the USB drive or network share (Settings > Storage)")

    # --- paths -------------------------------------------------------------
    def root(self, kind: str) -> Path:
        if kind not in KINDS:
            raise LibraryError("unknown kind")
        return self.cfg.kind_root(kind)

    def resolve(self, kind: str, rel: str) -> Path:
        root = self.root(kind).resolve()
        p = (root / rel).resolve()
        if p != root and root not in p.parents:
            raise LibraryError("path outside library")
        return p

    def track_path(self, track_id: int) -> Path | None:
        t = self.db.one("SELECT kind, relpath FROM tracks WHERE id=?", (track_id,))
        if not t:
            return None
        return self.resolve(t["kind"], t["relpath"])

    def on_change(self, cb: Callable[[set[str]], Awaitable[None]]) -> None:
        self._on_change.append(cb)

    async def _notify(self, kinds: set[str]) -> None:
        for cb in self._on_change:
            try:
                await cb(kinds)
            except Exception:
                log.exception("library change callback failed")

    # --- scanning ------------------------------------------------------------
    def scan_kind_sync(self, kind: str) -> bool:
        """Sync DB with disk for one kind. Returns True if anything changed."""
        root = self.root(kind)
        if not self.storage_online() or not root.is_dir():
            # Drive or share offline: never prune, or playlists would lose their tracks.
            return False
        existing = {
            r["relpath"]: r
            for r in self.db.all("SELECT id, relpath, mtime, size FROM tracks WHERE kind=?", (kind,))
        }
        seen: set[str] = set()
        changed = False
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            for fn in sorted(filenames):
                if fn.startswith(".") or Path(fn).suffix.lower() not in AUDIO_EXTS:
                    continue
                full = Path(dirpath) / fn
                try:
                    st = full.stat()
                except OSError:
                    continue
                rel = full.relative_to(root).as_posix()
                seen.add(rel)
                old = existing.get(rel)
                if old and old["mtime"] == st.st_mtime and old["size"] == st.st_size:
                    continue
                title, artist, dur = read_metadata(full)
                if not title:
                    title = Path(fn).stem
                folder = Path(rel).parent.as_posix()
                folder = "" if folder == "." else folder
                if old:
                    self.db.execute(
                        "UPDATE tracks SET title=?, artist=?, duration=?, mtime=?, size=?, folder=? WHERE id=?",
                        (title, artist, dur, st.st_mtime, st.st_size, folder, old["id"]),
                    )
                else:
                    self.db.execute(
                        "INSERT INTO tracks(kind, relpath, folder, title, artist, duration, mtime, size)"
                        " VALUES(?,?,?,?,?,?,?,?)",
                        (kind, rel, folder, title, artist, dur, st.st_mtime, st.st_size),
                    )
                changed = True
        gone = [r["id"] for rel, r in existing.items() if rel not in seen]
        if gone:
            self.db.executemany("DELETE FROM tracks WHERE id=?", [(i,) for i in gone])
            changed = True
        return changed

    async def scan(self, kinds: set[str] | None = None, notify: bool = True) -> set[str]:
        kinds = set(kinds or KINDS)
        changed: set[str] = set()
        async with self._scan_lock:
            for kind in sorted(kinds):
                if await asyncio.to_thread(self.scan_kind_sync, kind):
                    changed.add(kind)
        if changed and notify:
            await self._notify(changed)
        return changed

    def restart_watch(self) -> None:
        """Re-attach the file watcher, e.g. after a drive was mounted over the media folder."""
        self._watch_restart.set()

    async def watch(self) -> None:
        """Rescan when files change (uploads via web or Samba)."""
        from watchfiles import awatch

        roots = {kind: self.root(kind) for kind in KINDS}
        while True:
            self._watch_restart.clear()
            if not self.storage_online() or not all(r.is_dir() for r in roots.values()):
                try:
                    await asyncio.wait_for(self._watch_restart.wait(), timeout=10)
                except asyncio.TimeoutError:
                    pass
                continue
            try:
                async for changes in awatch(*[str(r) for r in roots.values()], debounce=1500, step=200,
                                            stop_event=self._watch_restart):
                    kinds = set()
                    for _, path in changes:
                        for kind, r in roots.items():
                            if path.startswith(str(r)):
                                kinds.add(kind)
                    if kinds:
                        await self.scan(kinds)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("watcher failed; restarting in 5s")
                await asyncio.sleep(5)

    # --- queries -------------------------------------------------------------
    def tracks(self, kind: str, folder: str | None = None, q: str | None = None, recursive: bool = False) -> list[dict]:
        sql = f"SELECT {TRACK_COLS} FROM tracks WHERE kind=?"
        params: list = [kind]
        if folder is not None:
            folder = clean_folder(folder)
            if recursive and folder:
                sql += " AND (folder=? OR folder LIKE ? ESCAPE '\\')"
                params += [folder, _like_prefix(folder) + "/%"]
            elif not recursive:
                sql += " AND folder=?"
                params.append(folder)
        if q:
            sql += " AND (title LIKE ? OR artist LIKE ? OR relpath LIKE ?)"
            like = f"%{q}%"
            params += [like, like, like]
        sql += " ORDER BY folder, relpath COLLATE NOCASE"
        return self.db.all(sql, params)

    def track(self, track_id: int) -> dict | None:
        return self.db.one(f"SELECT {TRACK_COLS} FROM tracks WHERE id=?", (track_id,))

    def tracks_by_ids(self, ids: list[int]) -> dict[int, dict]:
        out: dict[int, dict] = {}
        ids = list(dict.fromkeys(ids))
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            q = ",".join("?" * len(chunk))
            for r in self.db.all(f"SELECT {TRACK_COLS} FROM tracks WHERE id IN ({q})", chunk):
                out[r["id"]] = r
        return out

    def folders(self, kind: str) -> list[dict]:
        root = self.root(kind)
        counts = {
            r["folder"]: r["n"]
            for r in self.db.all("SELECT folder, COUNT(*) n FROM tracks WHERE kind=? GROUP BY folder", (kind,))
        }
        out = [{"path": "", "count": counts.get("", 0)}]
        for dirpath, dirnames, _ in os.walk(root):
            dirnames[:] = sorted((d for d in dirnames if not d.startswith(".")), key=str.lower)
            for d in dirnames:
                rel = (Path(dirpath) / d).relative_to(root).as_posix()
                out.append({"path": rel, "count": counts.get(rel, 0)})
        return out

    # --- mutations -------------------------------------------------------------
    def create_folder(self, kind: str, folder: str) -> str:
        self._require_online()
        folder = clean_folder(folder)
        if not folder:
            raise LibraryError("folder name required")
        self.resolve(kind, folder).mkdir(parents=True, exist_ok=True)
        return folder

    async def delete_folder(self, kind: str, folder: str, force: bool = False) -> None:
        folder = clean_folder(folder)
        if not folder:
            raise LibraryError("cannot delete the root folder")
        p = self.resolve(kind, folder)
        if not p.is_dir():
            raise LibraryError("folder not found")
        if any(p.iterdir()) and not force:
            raise LibraryError("folder is not empty")
        await asyncio.to_thread(shutil.rmtree, p)
        await self.scan({kind})

    async def delete_track(self, track_id: int) -> None:
        t = self.db.one("SELECT kind, relpath FROM tracks WHERE id=?", (track_id,))
        if not t:
            raise LibraryError("track not found")
        p = self.resolve(t["kind"], t["relpath"])
        try:
            p.unlink()
        except FileNotFoundError:
            pass
        await self.scan({t["kind"]})

    def unique_dest(self, kind: str, folder: str, filename: str) -> Path:
        self._require_online()
        folder = clean_folder(folder)
        name = sanitize_name(filename)
        stem, ext = os.path.splitext(name)
        if ext.lower() not in AUDIO_EXTS:
            raise LibraryError(f"unsupported file type: {ext or 'none'}")
        d = self.resolve(kind, folder)
        d.mkdir(parents=True, exist_ok=True)
        dest = d / name
        n = 2
        while dest.exists():
            dest = d / f"{stem} ({n}){ext}"
            n += 1
        return dest

    def storage(self) -> list[dict]:
        out = []
        seen = set()
        for p in [self.cfg.media_dir, self.cfg.data_dir]:
            try:
                st = os.statvfs(p)
            except OSError:
                continue
            key = st.f_fsid if hasattr(st, "f_fsid") else str(p)
            if key in seen:
                continue
            seen.add(key)
            out.append(
                {
                    "path": str(p),
                    "total": st.f_blocks * st.f_frsize,
                    "free": st.f_bavail * st.f_frsize,
                }
            )
        return out


def _like_prefix(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
