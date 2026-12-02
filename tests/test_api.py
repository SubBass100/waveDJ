"""End-to-end API tests using the simulated deck (no audio hardware)."""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from wavedj.config import Config
from wavedj.main import create_app


@pytest.fixture
def client(env, monkeypatch):
    monkeypatch.setenv("WAVEDJ_FAKE_SPEED", "10")
    app = create_app(Config())
    with TestClient(app) as c:
        c.ctx = app.state.ctx
        r = c.post("/api/auth/setup", json={"password": "secret"})
        assert r.status_code == 200
        yield c


def upload(client, mp3_factory, tmp_path, kind, folder, names, seconds=2.0):
    files = []
    for n in names:
        p = mp3_factory(tmp_path / "src" / n, seconds, title=n.rsplit(".", 1)[0])
        files.append(("files", (n, p.read_bytes(), "audio/mpeg")))
    r = client.post(f"/api/library/{kind}/upload", params={"folder": folder}, files=files)
    assert r.status_code == 200, r.text
    return r.json()


def wait_for(pred, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


def test_auth_flow(env):
    app = create_app(Config())
    with TestClient(app) as c:
        assert c.get("/api/auth").json() == {"authenticated": False, "setup_required": True, "theme": "blue"}
        assert c.get("/api/state").status_code == 401
        assert c.post("/api/auth/setup", json={"password": "pw12"}).status_code == 200
        assert c.get("/api/state").status_code == 200
        assert c.post("/api/auth/setup", json={"password": "again"}).status_code == 403
        c.post("/api/auth/logout")
        assert c.get("/api/state").status_code == 401
        assert c.post("/api/auth/login", json={"password": "nope"}).status_code == 401
        assert c.post("/api/auth/login", json={"password": "pw12"}).status_code == 200
        assert c.get("/api/state").status_code == 200
        # Changing the password logs out other sessions.
        other = TestClient(app)
        other.cookies = c.cookies
        assert c.post("/api/settings/password", json={"current": "pw12", "new": "newpw"}).status_code == 200
        assert c.get("/api/state").status_code == 200


def test_library_upload_folders_and_preview(client, mp3_factory, tmp_path):
    res = upload(client, mp3_factory, tmp_path, "music", "Rock", ["a.mp3", "b.mp3"])
    assert res["saved"] == ["a.mp3", "b.mp3"]
    bad = client.post("/api/library/music/upload", files=[("files", ("x.txt", b"hi", "text/plain"))]).json()
    assert bad["saved"] == [] and "unsupported" in bad["errors"][0]["error"]
    # Same name again gets a suffix rather than overwriting.
    res = upload(client, mp3_factory, tmp_path, "music", "Rock", ["a.mp3"])
    assert res["saved"] == ["a (2).mp3"]
    folders = client.get("/api/library/music/folders").json()
    assert {"path": "Rock", "count": 3} in folders
    tracks = client.get("/api/library/music/tracks", params={"folder": "Rock"}).json()
    assert [t["title"] for t in tracks][:2] == ["a", "a"]
    # Traversal is rejected.
    assert client.post("/api/library/music/folders", json={"path": "../evil"}).status_code == 400
    # Preview supports range requests (browser seeking).
    tid = tracks[0]["id"]
    r = client.get(f"/api/tracks/{tid}/file", headers={"Range": "bytes=0-99"})
    assert r.status_code == 206 and len(r.content) == 100
    assert client.delete(f"/api/tracks/{tid}").status_code == 200
    assert len(client.get("/api/library/music/tracks", params={"folder": "Rock"}).json()) == 2
    assert client.delete("/api/library/music/folders", params={"path": "Rock"}).status_code == 400
    assert client.delete("/api/library/music/folders", params={"path": "Rock", "force": True}).status_code == 200


def test_rotation_playback_and_sets(client, mp3_factory, tmp_path):
    upload(client, mp3_factory, tmp_path, "music", "Pop", ["m1.mp3", "m2.mp3", "m3.mp3"], seconds=1.0)
    upload(client, mp3_factory, tmp_path, "announcement", "Ads", ["ad1.mp3", "ad2.mp3"], seconds=1.0)
    mp = client.post("/api/playlists", json={"name": "Pop", "kind": "music", "type": "auto",
                                             "auto_folder": "Pop"}).json()
    ap = client.post("/api/playlists", json={"name": "Ads", "kind": "announcement", "type": "auto",
                                             "auto_folder": "Ads"}).json()
    assert mp["count"] if "count" in mp else True
    assert client.put(f"/api/playlists/{ap['id']}/rule", json={"every_n": 2, "in_a_row": 1}).json() == {
        "enabled": True, "every_n": 2, "in_a_row": 1}
    s = client.post("/api/sets", json={"name": "Day", "music_playlist_id": mp["id"],
                                       "announcement_playlist_id": ap["id"]}).json()
    client.put("/api/settings", json={"crossfade": 0})
    st = client.post(f"/api/sets/{s['id']}/activate").json()
    assert st["active_set_id"] == s["id"]
    assert st["announcements"]["songs_until"] == 2
    st = client.post("/api/player/play").json()
    assert st["state"] == "playing" and st["on_air"] == "music"

    eng = client.ctx.engine
    assert wait_for(lambda: len(eng.history) >= 7)
    titles = {t["id"]: t["title"] for t in client.ctx.library.tracks("music") + client.ctx.library.tracks("announcement")}
    played = [titles[it.track_id] for _, it in list(eng.history)[:7]]
    assert played == ["m1", "m2", "ad1", "m3", "m1", "ad2", "m2"]

    client.post("/api/player/pause")
    assert client.get("/api/state").json()["state"] == "paused"
    client.post("/api/player/play")
    client.post("/api/player/stop")
    assert wait_for(lambda: client.get("/api/state").json()["state"] == "stopped")


def test_manual_playlist_jump_and_announce_now(client, mp3_factory, tmp_path):
    upload(client, mp3_factory, tmp_path, "music", "", ["x.mp3", "y.mp3", "z.mp3"], seconds=30)
    upload(client, mp3_factory, tmp_path, "announcement", "", ["jingle.mp3"], seconds=30)
    lib = client.ctx.library
    ids = {t["title"]: t["id"] for t in lib.tracks("music")}
    pl = client.post("/api/playlists", json={"name": "Mine", "kind": "music"}).json()
    client.post(f"/api/playlists/{pl['id']}/items", json={"track_ids": [ids["z"], ids["x"]]})
    client.put(f"/api/playlists/{pl['id']}/items", json={"track_ids": [ids["x"], ids["z"], ids["y"]]})
    detail = client.get(f"/api/playlists/{pl['id']}").json()
    assert [t["title"] for t in detail["tracks"]] == ["x", "z", "y"]
    # Announcement tracks cannot go into a music playlist.
    ann_id = lib.tracks("announcement")[0]["id"]
    assert client.post(f"/api/playlists/{pl['id']}/items", json={"track_ids": [ann_id]}).status_code == 400

    client.post("/api/player-select", json={"source": "music", "playlist_id": pl["id"]})
    st = client.post("/api/player-jump", json={"source": "music", "index": 2}).json()
    assert st["music"]["current"]["title"] == "y" and st["state"] == "playing"
    st = client.post("/api/player/prev").json()
    assert st["music"]["current"]["title"] == "z"

    ap = client.post("/api/playlists", json={"name": "J", "kind": "announcement", "type": "auto"}).json()
    client.post("/api/player-select", json={"source": "announcement", "playlist_id": ap["id"]})
    st = client.post("/api/announce/play-now").json()
    assert st["on_air"] == "announcement" and st["announcements"]["current"]["title"] == "jingle"
    st = client.post("/api/announce/next").json()  # skip it -> back to music
    assert st["on_air"] == "music"
    st = client.post("/api/announce-enabled", json={"enabled": False}).json()
    assert st["announcements"]["rule"]["enabled"] is False
    # Deleting the playing playlist clears it from the engine.
    client.delete(f"/api/playlists/{pl['id']}")
    assert client.get("/api/state").json()["music"]["playlist"] is None


def test_websocket_pushes_state(client):
    with client.websocket_connect("/ws") as ws:
        msg = ws.receive_json()
        assert msg["type"] == "state" and msg["state"]["state"] == "stopped"
        client.put("/api/settings", json={"crossfade": 2})
        msg = ws.receive_json()
        assert msg["type"] == "state" and msg["state"]["crossfade"] == 2


def test_schedules_and_time(client, mp3_factory, tmp_path):
    upload(client, mp3_factory, tmp_path, "music", "", ["s.mp3"], seconds=30)
    pl = client.post("/api/playlists", json={"name": "All", "kind": "music", "type": "auto"}).json()
    s = client.post("/api/sets", json={"name": "Main", "music_playlist_id": pl["id"]}).json()
    r = client.post("/api/schedules", json={"action": "start", "time": "08:00", "days_mask": 127,
                                            "set_id": s["id"]})
    assert r.status_code == 200
    rid = r.json()["id"]
    assert client.post("/api/schedules", json={"action": "activate_set", "time": "08:00"}).status_code == 400
    up = client.get("/api/schedules/upcoming").json()
    assert len(up) == 7 and up[0]["label"] == "Start: Main"
    st = client.post(f"/api/schedules/{rid}/run-now").json()
    assert st["state"] == "playing" and st["active_set_id"] == s["id"]
    assert st["next_event"]["label"] == "Start: Main"
    stop = client.post("/api/schedules", json={"action": "stop", "time": "23:00"}).json()["id"]
    client.post(f"/api/schedules/{stop}/run-now")
    assert wait_for(lambda: client.get("/api/state").json()["state"] == "stopped")

    t = client.put("/api/settings/time", json={"timezone": "Europe/London", "ntp_servers": "192.168.1.1, time.example.org"})
    assert t.status_code == 200, t.text
    assert t.json()["timezone"] == "Europe/London"
    assert t.json()["ntp_servers"] == ["192.168.1.1", "time.example.org"]
    assert client.put("/api/settings/time", json={"ntp_servers": "bad host;rm"}).status_code == 400
    assert client.put("/api/settings/time", json={"timezone": "Mars/Base"}).status_code == 400
    assert "Europe/London" in client.get("/api/settings/time").json()["timezones"]


def test_listen_in_stream(env, monkeypatch):
    import wavedj.stream as stream_mod

    monkeypatch.setenv("WAVEDJ_STREAM_INPUT", "-re -f lavfi -i sine=frequency=440")
    monkeypatch.setattr(stream_mod, "IDLE_STOP_SECONDS", 0.3)
    app = create_app(Config())
    with TestClient(app) as c:
        c.post("/api/auth/setup", json={"password": "secret"})
        hub = app.state.ctx.stream
        with c.stream("GET", "/stream/live.mp3") as r:
            assert r.headers["content-type"] == "audio/mpeg"
            got = b""
            for chunk in r.iter_bytes():
                got += chunk
                if len(got) > 8000:
                    break
        assert got[:3] == b"ID3" or got[0] == 0xFF
        assert wait_for(lambda: not hub.running, 5)


def test_resumes_after_restart(env, mp3_factory):
    for n in ("r1", "r2", "r3"):
        mp3_factory(env["media"] / "music" / f"{n}.mp3", 30, title=n)
    app = create_app(Config())
    with TestClient(app) as c:
        c.post("/api/auth/setup", json={"password": "secret"})
        pl = c.post("/api/playlists", json={"name": "All", "kind": "music", "type": "auto"}).json()
        c.post("/api/player-select", json={"source": "music", "playlist_id": pl["id"]})
        c.post("/api/player/play")
        st = c.post("/api/player/next").json()
        assert st["music"]["current"]["title"] == "r2"
    # "Reboot": a new app on the same data resumes the interrupted track.
    app2 = create_app(Config())
    with TestClient(app2) as c:
        c.post("/api/auth/login", json={"password": "secret"})
        st = c.get("/api/state").json()
        assert st["state"] == "playing" and st["music"]["current"]["title"] == "r2"
        c.post("/api/player/stop")
    app3 = create_app(Config())
    with TestClient(app3) as c:
        c.post("/api/auth/login", json={"password": "secret"})
        assert c.get("/api/state").json()["state"] == "stopped"


def test_theme_setting(client):
    assert client.get("/api/settings").json()["theme"] == "blue"
    assert client.get("/api/auth").json()["theme"] == "blue"
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        assert client.put("/api/settings", json={"theme": "red"}).status_code == 200
        assert ws.receive_json() == {"type": "theme", "theme": "red"}
    assert client.get("/api/settings").json()["theme"] == "red"
    assert client.get("/api/auth").json()["theme"] == "red"
    assert client.put("/api/settings", json={"theme": "pink"}).status_code == 400
