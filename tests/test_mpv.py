"""Real mpv decks with silent output (--ao=null). Skipped if mpv is missing."""
from __future__ import annotations

import asyncio
import shutil
import time

import pytest
from fastapi.testclient import TestClient

from autodj.config import Config
from autodj.decks import MpvDeck
from autodj.main import create_app

pytestmark = pytest.mark.skipif(shutil.which("mpv") is None, reason="mpv not installed")


async def test_mpv_deck_basic(tmp_path, mp3_factory):
    f = mp3_factory(tmp_path / "t.mp3", 1.0)
    deck = MpvDeck("T", tmp_path / "t.sock", ao="null")
    ended = asyncio.Event()
    reasons = []
    deck.on_end = lambda d, r: (reasons.append(r), ended.set())
    await deck.start()
    try:
        deck.item = object()
        await deck.load(str(f), 50)
        await asyncio.sleep(0.3)
        pos, dur = await deck.position()
        assert dur == pytest.approx(1.0, abs=0.15) and pos is not None
        await asyncio.wait_for(ended.wait(), 5)
        assert reasons == ["eof"]
        # A missing file reports an error instead of hanging.
        ended.clear()
        await deck.load(str(tmp_path / "missing.mp3"), 50)
        await asyncio.wait_for(ended.wait(), 5)
        assert reasons[-1] == "error"
    finally:
        await deck.close()


async def test_mpv_deck_restarts_after_crash(tmp_path, mp3_factory):
    deck = MpvDeck("R", tmp_path / "r.sock", ao="null")
    await deck.start()
    try:
        deck.proc.kill()
        await asyncio.sleep(1.5)
        assert await deck.command("get_property", "idle-active") is True
    finally:
        await deck.close()


def test_engine_crossfade_with_mpv(env, monkeypatch, tmp_path, mp3_factory):
    monkeypatch.setenv("AUTODJ_DECK", "mpv")
    monkeypatch.setenv("AUTODJ_AO", "null")
    music = env["media"] / "music"
    for n in ("one", "two"):
        mp3_factory(music / f"{n}.mp3", 3.0, title=n)
    app = create_app(Config())
    with TestClient(app) as c:
        c.post("/api/auth/setup", json={"password": "secret"})
        pl = c.post("/api/playlists", json={"name": "All", "kind": "music", "type": "auto"}).json()
        c.post("/api/player-select", json={"source": "music", "playlist_id": pl["id"]})
        c.put("/api/settings", json={"crossfade": 1})
        c.post("/api/player/play")
        eng = app.state.ctx.engine
        overlap = False
        end = time.time() + 8
        while time.time() < end and len(eng.history) < 3:
            if all(d.item is not None for d in eng.decks):
                overlap = True
            time.sleep(0.05)
        assert len(eng.history) >= 3, "playback did not advance"
        assert overlap, "decks never overlapped (no crossfade)"
        c.post("/api/player/stop")
