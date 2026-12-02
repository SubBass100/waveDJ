"""Playback engine: two alternating decks, crossfades, transport controls,
playlist/set loading, and state persistence.

Every public coroutine takes the engine lock, so UI clicks, the scheduler and
end-of-track events are applied one at a time in a well-defined order.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
from collections import deque
from typing import Any, Callable

from .db import DB
from .decks import BaseDeck
from .hub import Hub
from .library import Library
from .rotation import AnnRule, Item, Rotation
from .store import Store

log = logging.getLogger("wavedj.engine")

SKIP_FADE = 1.0  # max fade used when the user skips
STOP_FADE = 1.5
MAX_CONSECUTIVE_ERRORS = 5


class EngineError(RuntimeError):
    pass


class Engine:
    def __init__(self, db: DB, library: Library, store: Store, hub: Hub, decks: list[BaseDeck]):
        assert len(decks) == 2
        self.db = db
        self.library = library
        self.store = store
        self.hub = hub
        self.decks = decks
        for d in decks:
            d.on_end = self._deck_ended
        self.active = 0
        self.state = "stopped"  # stopped | playing | paused
        self.rotation = Rotation()
        self.music_pid: int | None = None
        self.ann_pid: int | None = None
        self.active_set_id: int | None = None
        self.volume: float = float(db.get_setting("volume", 80))
        self.crossfade: float = float(db.get_setting("crossfade", 3.0))
        self.on_air: Item | None = None
        self.position: float = 0.0
        self.duration: float | None = None
        self.error: str | None = None
        self.extra_state: list[Callable[[], dict]] = []
        self._lock = asyncio.Lock()
        self._fade_task: asyncio.Task | None = None
        self._vol_task: asyncio.Task | None = None
        self._tick_task: asyncio.Task | None = None
        self._errors = 0
        self._last_pos_push = 0.0
        self._bg: set[asyncio.Task] = set()
        self.history: deque[tuple[float, Item]] = deque(maxlen=50)

    # ------------------------------------------------------------------ setup
    async def start(self, autoresume: bool = True) -> None:
        for d in self.decks:
            await d.start()
        saved = self.db.get_setting("engine", {}) or {}
        self.active_set_id = saved.get("active_set_id")
        self._load_music(saved.get("music_pid"))
        self._load_ann(saved.get("ann_pid"))
        self.rotation.restore(saved.get("rotation") or {})
        if saved.get("on_air_source") == "music" and self.rotation.music.pos >= 0:
            # Replay the track that was interrupted by the shutdown.
            self.rotation.music.pos -= 1
        self._tick_task = asyncio.create_task(self._tick(), name="engine-tick")
        if autoresume and saved.get("state") == "playing":
            try:
                await self.play()
            except EngineError as e:
                log.warning("could not resume: %s", e)

    async def close(self) -> None:
        if self._tick_task:
            self._tick_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._tick_task
        for t in (self._fade_task, self._vol_task, *self._bg):
            if t and not t.done():
                t.cancel()
        self._save()
        for d in self.decks:
            await d.close()

    # --------------------------------------------------------------- helpers
    @property
    def deck(self) -> BaseDeck:
        return self.decks[self.active]

    @property
    def other(self) -> BaseDeck:
        return self.decks[1 - self.active]

    def _deck_volume(self, deck: BaseDeck) -> float:
        return self.volume * deck.factor

    async def _apply_volume(self, deck: BaseDeck) -> None:
        await deck.set_volume(self._deck_volume(deck))

    def _spawn(self, coro) -> None:
        t = asyncio.create_task(coro)
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)

    def _save(self) -> None:
        self.db.set_setting(
            "engine",
            {
                "state": "playing" if self.state == "playing" else "stopped",
                "music_pid": self.music_pid,
                "ann_pid": self.ann_pid,
                "active_set_id": self.active_set_id,
                "on_air_source": self.on_air.source if self.on_air else None,
                "rotation": self.rotation.to_dict(),
            },
        )

    def _changed(self) -> None:
        self._save()
        self.hub.send({"type": "state", "state": self.snapshot()})

    # ------------------------------------------------------ playlist loading
    def _load_music(self, pid: int | None) -> None:
        pl = self.store.playlist(pid) if pid is not None else None
        if not pl or pl["kind"] != "music":
            self.music_pid = None
            self.rotation.load_music([], False, True)
            return
        self.music_pid = pl["id"]
        self.rotation.load_music(self.store.track_ids(pl["id"], pl), pl["shuffle"], pl["repeat"])

    def _load_ann(self, pid: int | None) -> None:
        pl = self.store.playlist(pid) if pid is not None else None
        if not pl or pl["kind"] != "announcement":
            self.ann_pid = None
            self.rotation.clear_ann()
            self.rotation.rule = AnnRule(enabled=False)
            return
        self.ann_pid = pl["id"]
        self.rotation.load_ann(
            self.store.track_ids(pl["id"], pl), pl["shuffle"], pl["repeat"], AnnRule(**pl["rule"])
        )

    async def refresh(self) -> None:
        """Playlists, rules or the library changed: update queues in place."""
        async with self._lock:
            for source in ("music", "announcement"):
                pid = self.music_pid if source == "music" else self.ann_pid
                if pid is None:
                    continue
                pl = self.store.playlist(pid)
                if not pl:
                    if source == "music":
                        self._load_music(None)
                    else:
                        self._load_ann(None)
                    continue
                q = self.rotation.music if source == "music" else self.rotation.ann
                q.set_tracks(self.store.track_ids(pid, pl))
                q.set_options(pl["shuffle"], pl["repeat"])
                if source == "announcement":
                    self.rotation.rule = AnnRule(**pl["rule"])
            self._match_set()
            self._changed()

    # ------------------------------------------------------------ transitions
    async def _finish_fade(self) -> None:
        """Complete any running crossfade immediately."""
        if self._fade_task and not self._fade_task.done():
            self._fade_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._fade_task
        self._fade_task = None
        if self.other.item is not None:
            await self.other.stop()
        self.other.factor = 1.0
        if self.deck.factor != 1.0:
            self.deck.factor = 1.0
            await self._apply_volume(self.deck)

    async def _crossfade(self, old: BaseDeck, new: BaseDeck, seconds: float) -> None:
        steps = max(1, int(seconds * 20))
        for i in range(1, steps + 1):
            t = i / steps
            new.factor = math.sin(t * math.pi / 2)
            old.factor = math.cos(t * math.pi / 2)
            await self._apply_volume(new)
            await self._apply_volume(old)
            await asyncio.sleep(seconds / steps)
        await old.stop()
        old.factor = 1.0
        new.factor = 1.0

    async def _advance(self, fade: float, item: Item | None = None, *, from_rotation: bool = True) -> None:
        """Start ``item`` (or the rotation's next item) on the idle deck."""
        await self._finish_fade()
        path = None
        for _ in range(10):
            if item is None and from_rotation:
                item = self.rotation.next()
            if item is None:
                break
            path = self.library.track_path(item.track_id)
            if path is not None and path.exists():
                break
            log.warning("track %s missing on disk, skipping", item.track_id)
            item, path = None, None
        if item is None or path is None:
            await self._stop_now()
            self.error = "Nothing to play (playlist empty or ended)"
            self._changed()
            return
        track = self.library.track(item.track_id) or {}
        old, new = self.deck, self.other
        if old.item is None or self.state != "playing":
            fade = 0.0
        if track.get("duration"):
            fade = min(fade, track["duration"] / 3)
        new.item = item
        new.factor = 0.0 if fade > 0 else 1.0
        self.state = "playing"
        await new.load(str(path), self._deck_volume(new))
        self.active = 1 - self.active
        self.on_air = item
        self.history.append((time.time(), item))
        self.position = 0.0
        self.duration = track.get("duration")
        self.error = None
        if fade > 0:
            self._fade_task = asyncio.create_task(self._crossfade(old, new, fade))
        elif old.item is not None:
            await old.stop()
        self._changed()

    async def _stop_now(self, fade: float = 0.0) -> None:
        await self._finish_fade()
        self.state = "stopped"
        if fade > 0 and self.deck.item is not None:
            steps = max(1, int(fade * 20))
            for i in range(steps, -1, -1):
                self.deck.factor = i / steps
                await self._apply_volume(self.deck)
                await asyncio.sleep(fade / steps)
        for d in self.decks:
            await d.stop()
            d.factor = 1.0
        self.on_air = None
        self.position = 0.0
        self.duration = None

    # ------------------------------------------------------------- events
    def _deck_ended(self, deck: BaseDeck, reason: str) -> None:
        self._spawn(self._handle_end(deck, reason))

    async def _handle_end(self, deck: BaseDeck, reason: str) -> None:
        async with self._lock:
            if deck is not self.deck or deck.item is None or self.state != "playing":
                if deck is not self.deck:
                    deck.item = None
                return
            item = deck.item
            deck.item = None
            if reason == "error":
                self._errors += 1
                log.warning("playback error on track %s (%d in a row)", item.track_id, self._errors)
                if self._errors >= MAX_CONSECUTIVE_ERRORS:
                    await self._stop_now()
                    self.error = "Stopped after repeated playback errors - check the audio device and files"
                    self._changed()
                    return
            else:
                self._errors = 0
            await self._advance(0.0)

    async def _tick(self) -> None:
        while True:
            await asyncio.sleep(0.25)
            try:
                await self._tick_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("tick failed")

    async def _tick_once(self) -> None:
        if self.state != "playing" or self.deck.item is None or self._lock.locked():
            return
        deck = self.deck
        pos, dur = await deck.position()
        if pos is None:
            return
        self.position = pos
        if dur:
            self.duration = dur
        now = time.monotonic()
        if now - self._last_pos_push >= 1.0:
            self._last_pos_push = now
            self.hub.send({"type": "pos", "position": round(pos, 2), "duration": self.duration,
                           "state": self.state})
        fading = self._fade_task is not None and not self._fade_task.done()
        if self.crossfade > 0 and dur and not fading and dur > self.crossfade * 2:
            if dur - pos <= self.crossfade:
                async with self._lock:
                    # Re-check under the lock: a user action may have changed things.
                    if self.state == "playing" and self.deck is deck and deck.item is not None:
                        await self._advance(self.crossfade)

    # ------------------------------------------------------- transport (UI)
    def _require_music(self) -> None:
        if not self.rotation.music.has_tracks():
            raise EngineError("No music playlist loaded (or it is empty)")

    async def play(self) -> None:
        async with self._lock:
            if self.state == "paused":
                for d in self.decks:
                    if d.item is not None:
                        await d.set_paused(False)
                self.state = "playing"
                self._changed()
            elif self.state == "stopped":
                self._require_music()
                self._errors = 0
                self.state = "playing"
                await self._advance(0.0)

    async def pause(self) -> None:
        async with self._lock:
            if self.state != "playing":
                return
            await self._finish_fade()
            for d in self.decks:
                if d.item is not None:
                    await d.set_paused(True)
            self.state = "paused"
            self._changed()

    async def toggle(self) -> None:
        if self.state == "playing":
            await self.pause()
        else:
            await self.play()

    async def stop(self, fade: float = STOP_FADE) -> None:
        async with self._lock:
            if self.state == "stopped":
                return
            await self._stop_now(fade if self.state == "playing" else 0.0)
            self._changed()

    async def next(self) -> None:
        async with self._lock:
            self._require_music()
            item = self.rotation.skip_music()
            await self._advance(min(self.crossfade, SKIP_FADE), item, from_rotation=False)

    async def prev(self) -> None:
        async with self._lock:
            self._require_music()
            if (self.on_air and self.on_air.source == "music" and self.position > 3
                    and self.state != "stopped"):
                await self.deck.seek(0)
                self.position = 0
                self._changed()
                return
            item = self.rotation.prev_music()
            await self._advance(min(self.crossfade, SKIP_FADE), item, from_rotation=False)

    async def seek(self, seconds: float) -> None:
        async with self._lock:
            if self.deck.item is None:
                return
            await self._finish_fade()
            await self.deck.seek(seconds)
            self.position = seconds
            self._changed()

    async def jump(self, source: str, index: int) -> None:
        async with self._lock:
            if source == "music":
                item = self.rotation.jump_music(index)
            else:
                item = self.rotation.play_ann_now(index)
            if item is None:
                raise EngineError("No such item in the playlist")
            await self._advance(min(self.crossfade, SKIP_FADE), item, from_rotation=False)

    async def set_volume(self, volume: float, fade: float = 0.0) -> None:
        volume = max(0.0, min(100.0, float(volume)))
        if self._vol_task and not self._vol_task.done():
            self._vol_task.cancel()
        if fade > 0:
            self._vol_task = asyncio.create_task(self._ramp_volume(volume, fade))
            return
        self.volume = volume
        for d in self.decks:
            await self._apply_volume(d)
        self.db.set_setting("volume", self.volume)
        self.hub.send({"type": "volume", "volume": self.volume})

    async def _ramp_volume(self, target: float, seconds: float) -> None:
        start = self.volume
        steps = max(1, int(seconds * 10))
        for i in range(1, steps + 1):
            self.volume = start + (target - start) * i / steps
            for d in self.decks:
                await self._apply_volume(d)
            await asyncio.sleep(seconds / steps)
        self.db.set_setting("volume", self.volume)
        self.hub.send({"type": "volume", "volume": self.volume})

    def set_crossfade(self, seconds: float) -> None:
        self.crossfade = max(0.0, min(15.0, float(seconds)))
        self.db.set_setting("crossfade", self.crossfade)
        self._changed()

    # ------------------------------------------------------- announcements
    async def ann_play_now(self, index: int | None = None) -> None:
        async with self._lock:
            if not self.rotation.ann.has_tracks():
                raise EngineError("No announcement playlist loaded (or it is empty)")
            item = self.rotation.play_ann_now(index)
            await self._advance(self.crossfade, item, from_rotation=False)

    async def ann_next(self) -> None:
        async with self._lock:
            if self.on_air and self.on_air.source == "announcement" and self.state != "stopped":
                # Skip the announcement that is on air; rotation decides what follows.
                await self._advance(min(self.crossfade, SKIP_FADE))
            else:
                self.rotation.ann.skip(1)
                self._changed()

    async def ann_prev(self) -> None:
        async with self._lock:
            if self.on_air and self.on_air.source == "announcement" and self.state != "stopped":
                item = self.rotation.prev_ann_now()
                await self._advance(min(self.crossfade, SKIP_FADE), item, from_rotation=False)
            else:
                self.rotation.ann.skip(-1)
                self._changed()

    async def set_announcements_enabled(self, enabled: bool) -> None:
        async with self._lock:
            if self.ann_pid is None:
                raise EngineError("No announcement playlist loaded")
            rule = self.store.set_rule(self.ann_pid, enabled=enabled)
            self.rotation.rule = AnnRule(**rule)
            self._changed()

    # -------------------------------------------------- playlists and sets
    async def select_playlist(self, source: str, pid: int | None, immediate: bool = False) -> None:
        async with self._lock:
            if source == "music":
                self._load_music(pid)
                if pid is not None and self.music_pid is None:
                    raise EngineError("Music playlist not found")
                if immediate and self.state != "stopped" and self.rotation.music.has_tracks():
                    item = self.rotation.skip_music()
                    await self._advance(self.crossfade, item, from_rotation=False)
            else:
                self._load_ann(pid)
                if pid is not None and self.ann_pid is None:
                    raise EngineError("Announcement playlist not found")
            self._match_set()
            self._changed()

    def _match_set(self) -> None:
        """Keep active_set_id in step with the loaded playlists."""
        def matches(s: dict | None) -> bool:
            return bool(s) and s["music_playlist_id"] == self.music_pid and s["announcement_playlist_id"] == self.ann_pid

        if self.active_set_id is not None and matches(self.store.set(self.active_set_id)):
            return
        self.active_set_id = next((s["id"] for s in self.store.sets() if matches(s)), None)

    async def activate_set(self, set_id: int, immediate: bool = True) -> None:
        """Load a set. immediate=True crossfades now; False lets the current track finish."""
        async with self._lock:
            s = self.store.set(set_id)
            if not s:
                raise EngineError("Set not found")
            self._load_music(s["music_playlist_id"])
            self._load_ann(s["announcement_playlist_id"])
            self.active_set_id = s["id"]
            if immediate and self.state != "stopped" and self.rotation.music.has_tracks():
                item = self.rotation.skip_music()
                await self._advance(self.crossfade, item, from_rotation=False)
            self._changed()

    # -------------------------------------------------------------- state
    def _track(self, item: Item | None) -> dict | None:
        if item is None:
            return None
        t = self.library.track(item.track_id)
        if t is None:
            return None
        return {**t, "index": item.index}

    def snapshot(self) -> dict[str, Any]:
        r = self.rotation
        music_pl = self.store.playlist(self.music_pid) if self.music_pid else None
        ann_pl = self.store.playlist(self.ann_pid) if self.ann_pid else None
        on_air_src = self.on_air.source if self.on_air and self.state != "stopped" else None
        music_cur_idx = r.music.current_index()
        music_cur = None
        if music_cur_idx is not None and 0 <= music_cur_idx < len(r.music.ids):
            music_cur = self._track(Item("music", r.music.ids[music_cur_idx], music_cur_idx))
        ann_cur = self._track(self.on_air) if on_air_src == "announcement" else None
        state = {
            "state": self.state,
            "on_air": on_air_src,
            "position": round(self.position, 2),
            "duration": self.duration,
            "volume": round(self.volume, 1),
            "crossfade": self.crossfade,
            "active_set_id": self.active_set_id,
            "error": self.error,
            "music": {
                "playlist": _pl_brief(music_pl),
                "current": music_cur,
                "next": self._track(r.peek_music()),
                "count": len(r.music),
            },
            "announcements": {
                "playlist": _pl_brief(ann_pl),
                "current": ann_cur,
                "next": self._track(r.peek_ann()),
                "rule": {"enabled": r.rule.enabled, "every_n": r.rule.every_n, "in_a_row": r.rule.in_a_row}
                if ann_pl else None,
                "songs_until": r.songs_until_ann(),
                "count": len(r.ann),
            },
            "up_next": self._track(r.peek()),
        }
        up = r.peek()
        state["up_next_source"] = up.source if up else None
        for fn in self.extra_state:
            try:
                state.update(fn())
            except Exception:
                log.exception("extra state provider failed")
        return state


def _pl_brief(pl: dict | None) -> dict | None:
    if not pl:
        return None
    return {"id": pl["id"], "name": pl["name"], "type": pl["type"], "shuffle": pl["shuffle"],
            "repeat": pl["repeat"]}
