"""FastAPI application factory and lifecycle."""
from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from . import auth
from .config import Config
from .db import DB
from .decks import BaseDeck, FakeDeck, MpvDeck
from .engine import Engine, EngineError
from .hub import Hub
from .library import Library, LibraryError
from .scheduler import ScheduleError, Scheduler
from .store import Store, StoreError
from .audio import AudioError, AudioOutput
from .network import NetworkError, NetworkSettings
from .storage import StorageBusy, StorageError, StorageManager
from .stream import StreamHub
from .system_time import TimeBackend, TimeError

log = logging.getLogger("wavedj")
WEB_DIR = Path(__file__).parent / "web"


class Context:
    """Everything the API handlers need, built once per app."""

    def __init__(self, cfg: Config):
        cfg.ensure_dirs()
        self.cfg = cfg
        self.db = DB(cfg.db_path)
        self.hub = Hub()
        self.library = Library(cfg, self.db)
        self.store = Store(self.db, self.library)
        self.time = TimeBackend(cfg, self.db)
        self.engine = Engine(self.db, self.library, self.store, self.hub, self._make_decks())
        self.scheduler = Scheduler(self.db, self.engine, self.hub, self.time)
        self.stream = StreamHub(cfg)
        self.storage = StorageManager(cfg, self.library, self.engine, self.hub)
        self.audio = AudioOutput(cfg, self.db)
        self.network = NetworkSettings(cfg, self.hub)
        self.audio.on_change.append(self._audio_changed)
        self.engine.extra_state.append(
            lambda: {"next_event": self.scheduler.next_event(), "schedule_error": self.scheduler.last_error,
                     "storage_offline": not self.library.storage_online(),
                     "storage_busy": self.storage.busy}
        )
        self._tasks: list[asyncio.Task] = []

    def _make_decks(self) -> list[BaseDeck]:
        if self.cfg.deck == "fake":
            def duration_of(path: str) -> float | None:
                root_rel = None
                for kind in ("music", "announcement"):
                    root = str(self.cfg.kind_root(kind).resolve()) + "/"
                    if path.startswith(root):
                        root_rel = (kind, path[len(root):])
                if not root_rel:
                    return None
                return self.db.scalar("SELECT duration FROM tracks WHERE kind=? AND relpath=?", root_rel)
            return [FakeDeck(n, duration_of, self.cfg.fake_speed) for n in ("A", "B")]
        return [
            MpvDeck(n, self.cfg.run_dir / f"deck{n}.sock", self.cfg.mpv_bin, self.cfg.mpv_ao) for n in ("A", "B")
        ]

    async def _audio_changed(self) -> None:
        await self.stream.restart_encoder()  # Listen-in follows the new output
        self.hub.send({"type": "audio"})

    async def _reapply_audio(self) -> None:
        try:
            await self.audio.reapply_if_needed()
        except Exception as e:
            log.warning("could not set the sound output: %s", e)

    async def start(self) -> None:
        await self._reapply_audio()
        self.library.ensure_marker()
        log.info("upload temp folder: %s", self.library.pick_tmp_dir())
        await self.library.scan(notify=False)

        async def on_library_change(kinds: set[str]) -> None:
            await self.engine.refresh()
            self.hub.send({"type": "library", "kinds": sorted(kinds)})

        self.library.on_change(on_library_change)
        await self.engine.start()
        self.scheduler.start()
        self._tasks.append(asyncio.create_task(self.library.watch(), name="library-watch"))
        self._tasks.append(asyncio.create_task(self._periodic(), name="library-periodic"))

    async def _periodic(self) -> None:
        """Every minute: bring back an offline drive/share. Every N minutes: full rescan
        (inotify does not see files changed directly on a NAS)."""
        last_scan = asyncio.get_running_loop().time()
        while True:
            await asyncio.sleep(60)
            await self._reapply_audio()
            try:
                if await self.storage.remount_if_offline():
                    last_scan = asyncio.get_running_loop().time()
                    continue
                due = self.cfg.rescan_minutes > 0 and (
                    asyncio.get_running_loop().time() - last_scan >= self.cfg.rescan_minutes * 60)
                if due and not self.storage.busy:
                    last_scan = asyncio.get_running_loop().time()
                    await self.library.scan()
            except Exception:
                log.exception("periodic storage check failed")

    async def close(self) -> None:
        for t in self._tasks:
            t.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await t
        await self.scheduler.close()
        await self.stream.close()
        await self.engine.close()
        self.db.close()


def create_app(cfg: Config | None = None) -> FastAPI:
    cfg = cfg or Config()
    ctx = Context(cfg)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await ctx.start()
        try:
            yield
        finally:
            await ctx.close()

    app = FastAPI(title="waveDJ", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.ctx = ctx
    app.add_middleware(
        SessionMiddleware, secret_key=auth.secret_key(cfg.data_dir), session_cookie="wavedj_session",
        max_age=60 * 60 * 24 * 30, same_site="lax", https_only=False,
    )

    for exc_type, status in ((EngineError, 409), (LibraryError, 400), (StoreError, 400),
                             (ScheduleError, 400), (TimeError, 400), (StorageError, 400), (AudioError, 400), (NetworkError, 400),
                             (StorageBusy, 409)):
        def make_handler(code: int):
            async def handler(request: Request, exc: Exception):
                return JSONResponse({"detail": str(exc)}, status_code=code)
            return handler
        app.add_exception_handler(exc_type, make_handler(status))

    from .api import (audio_routes, auth_routes, library_routes, network_routes, player_routes,
                      playlist_routes, schedule_routes, settings_routes, storage_routes)

    for mod in (auth_routes, player_routes, library_routes, playlist_routes, schedule_routes, settings_routes,
                storage_routes, audio_routes, network_routes):
        app.include_router(mod.router)

    @app.get("/", include_in_schema=False)
    async def index():
        return FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    return app
