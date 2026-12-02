"""Scheduler driving the real engine (simulated deck) with a fake clock,
plus input validation of the root time helper."""
from __future__ import annotations

import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from wavedj.config import Config
from wavedj.main import create_app

TIMECTL = Path(__file__).parent.parent / "deploy" / "timectl"


def test_rule_fires_when_its_time_comes(env, mp3_factory):
    mp3_factory(env["media"] / "music" / "a.mp3", 30, title="a")
    app = create_app(Config())
    with TestClient(app) as c:
        c.post("/api/auth/setup", json={"password": "secret"})
        ctx = app.state.ctx
        sched = ctx.scheduler
        pl = c.post("/api/playlists", json={"name": "All", "kind": "music", "type": "auto"}).json()
        s = c.post("/api/sets", json={"name": "Main", "music_playlist_id": pl["id"]}).json()
        c.put("/api/settings/time", json={"timezone": "UTC"})

        now = [datetime(2026, 12, 2, 7, 59, 30, tzinfo=timezone.utc)]
        sched.clock = lambda: now[0]
        start = c.post("/api/schedules", json={"action": "start", "time": "08:00", "set_id": s["id"]}).json()["id"]
        c.post("/api/schedules", json={"action": "set_volume", "time": "08:00", "volume": 33})
        stop = c.post("/api/schedules", json={"action": "stop", "time": "08:05"}).json()["id"]

        assert c.portal.call(sched.check) == []
        assert ctx.engine.state == "stopped"

        now[0] += timedelta(seconds=45)  # 08:00:15
        fired = c.portal.call(sched.check)
        assert {r.id for _, r in fired} >= {start}
        assert ctx.engine.state == "playing" and ctx.engine.active_set_id == s["id"]
        assert ctx.engine.volume == 33
        # Same minute again: nothing fires twice.
        now[0] += timedelta(seconds=15)
        assert c.portal.call(sched.check) == []

        # A manual stop holds until the next event.
        c.post("/api/player/stop")
        now[0] += timedelta(seconds=30)
        assert c.portal.call(sched.check) == []
        assert ctx.engine.state == "stopped"

        # Power cut from 08:01 to 09:00: catch-up applies the 08:05 stop (already stopped) only.
        c.post("/api/player/play")
        now[0] = datetime(2026, 12, 2, 9, 0, tzinfo=timezone.utc)
        fired = c.portal.call(sched.check)
        assert [r.id for _, r in fired] == [stop]
        import time
        end = time.time() + 5
        while ctx.engine.state != "stopped" and time.time() < end:
            time.sleep(0.05)
        assert ctx.engine.state == "stopped"


@pytest.mark.parametrize("args", [
    ["set-ntp", "bad;host"],
    ["set-ntp", "$(reboot)"],
    ["set-ntp"],
    ["set-ntp", "a", "b", "c", "d", "e", "f"],
    ["set-timezone", "../../etc/passwd"],
    ["set-timezone", "Mars/Olympus_Mons"],
    ["set-timezone", "Europe/London", "extra"],
    ["format-disk"],
])
def test_timectl_rejects_bad_input(args):
    r = subprocess.run([sys.executable, str(TIMECTL), *args], capture_output=True, text=True)
    assert r.returncode == 2, r
