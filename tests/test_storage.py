"""Settings > Storage: offline protection, switch jobs (fake backend) and the
root helper's input validation and fstab handling."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from wavedj.config import Config
from wavedj.main import create_app

STORAGECTL = Path(__file__).parent.parent / "deploy" / "storagectl"


@pytest.fixture
def fake_storage(env, monkeypatch, tmp_path):
    monkeypatch.setenv("WAVEDJ_STORAGECTL", "fake")
    fstab = tmp_path / "fstab"
    fstab.write_text("UUID=abc / ext4 defaults 0 1\n")
    monkeypatch.setenv("WAVEDJ_FSTAB", str(fstab))
    return fstab


def wait_for(pred, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


def setup_library(c, mp3_factory, env):
    for n in ("s1", "s2"):
        mp3_factory(env["media"] / "music" / f"{n}.mp3", 30, title=n)
    c.post("/api/library/rescan")
    ids = [t["id"] for t in c.get("/api/library/music/tracks").json()]
    pl = c.post("/api/playlists", json={"name": "Mine", "kind": "music"}).json()
    c.put(f"/api/playlists/{pl['id']}/items", json={"track_ids": ids})
    return pl["id"], ids


def test_offline_drive_does_not_wipe_playlists(fake_storage, env, mp3_factory):
    app = create_app(Config())
    with TestClient(app) as c:
        c.post("/api/auth/setup", json={"password": "secret"})
        assert (env["media"] / ".wavedj-media").exists()
        pid, ids = setup_library(c, mp3_factory, env)
        # The drive disappears: marker and files are gone.
        (env["media"] / ".wavedj-media").unlink()
        for f in (env["media"] / "music").iterdir():
            f.unlink()
        c.post("/api/library/rescan")
        assert [t["id"] for t in c.get("/api/library/music/tracks").json()] == ids
        assert [t["id"] for t in c.get(f"/api/playlists/{pid}").json()["tracks"]] == ids
        st = c.get("/api/state").json()
        assert st["storage_offline"] is True
        assert c.get("/api/storage").json()["online"] is False
        r = c.post("/api/library/music/upload", files=[("files", ("x.mp3", b"x", "audio/mpeg"))]).json()
        assert "offline" in r["errors"][0]["error"]


def test_configured_but_unmounted_storage_stays_offline(fake_storage, env):
    env["media"].mkdir(parents=True)
    fake_storage.write_text(f"UUID=abc / ext4 defaults 0 1\nUUID=def {env['media']} ext4 defaults,nofail 0 2\n")
    app = create_app(Config())
    with TestClient(app) as c:
        c.post("/api/auth/setup", json={"password": "secret"})
        assert not (env["media"] / ".wavedj-media").exists()
        assert c.get("/api/state").json()["storage_offline"] is True


def test_switch_job_keeps_playlists(fake_storage, env, mp3_factory):
    app = create_app(Config())
    with TestClient(app) as c:
        c.post("/api/auth/setup", json={"password": "secret"})
        pid, ids = setup_library(c, mp3_factory, env)
        c.post("/api/player-select", json={"source": "music", "playlist_id": pid})
        c.post("/api/player/play")
        assert c.get("/api/state").json()["state"] == "playing"

        drives = c.get("/api/storage/usb").json()
        assert any(p["fstype"] == "exfat" for d in drives for p in d["partitions"])
        with c.websocket_connect("/ws") as ws:
            ws.receive_json()
            r = c.post("/api/storage/usb", json={"device": "/dev/sdb1", "format": False, "copy": True})
            assert r.status_code == 200
            # Only one change at a time.
            assert c.post("/api/storage/internal", json={"copy": False}).status_code == 409
            steps, done = [], None
            for _ in range(200):
                msg = ws.receive_json()
                if msg["type"] == "storage":
                    steps.append(msg["job"]["step"])
                    if msg["job"]["done"]:
                        done = msg["job"]
                        break
        assert done and done["error"] is None
        assert "Copying your library" in steps and "Rescanning the library" in steps
        st = c.get("/api/storage").json()
        assert st["type"] == "usb" and st["online"] is True
        assert c.get("/api/state").json()["state"] == "stopped"  # playback was stopped for the switch
        assert [t["id"] for t in c.get(f"/api/playlists/{pid}").json()["tracks"]] == ids


def test_storage_input_validation(fake_storage):
    app = create_app(Config())
    with TestClient(app) as c:
        c.post("/api/auth/setup", json={"password": "secret"})
        assert c.post("/api/storage/usb", json={"device": "/dev/sdb1; reboot"}).status_code == 400
        assert c.post("/api/storage/smb", json={"share": "nas/music", "username": "u"}).status_code == 400
        assert c.post("/api/storage/smb", json={"share": "//nas/music", "username": ""}).status_code == 400
        assert c.post("/api/storage/smb", json={"share": "//nas/music", "username": "a=b"}).status_code == 400
        bad_fs = c.post("/api/storage/usb", json={"device": "/dev/sdb", "format": True, "filesystem": "xfs"})
        assert bad_fs.status_code == 400
        r = c.post("/api/storage/smb", json={"share": "\\\\nas\\music", "username": "u", "password": "p"})
        assert r.status_code == 200  # Windows-style path is accepted
        assert wait_for(lambda: c.get("/api/storage").json()["job"]["done"])


# --------------------------------------------------------------- root helper
@pytest.mark.parametrize("args,stdin", [
    (["use-usb", "/dev/sdb1;reboot"], ""),
    (["use-usb", "../../etc/passwd"], ""),
    (["use-usb", "/dev/notausbdisk9"], ""),
    (["use-usb", "/dev/sdb1", "--bogus"], ""),
    (["use-smb", "nas/music"], "u\np\n"),
    (["use-smb", "//nas/music,uid=0"], "u\np\n"),
    (["use-smb", "//nas/music"], ""),
    (["use-smb", "//nas/music"], "user=x\np\n"),
    (["use-internal", "--format"], ""),
    (["use-usb", "/dev/sdb1", "--format=xfs"], ""),
    (["use-usb", "/dev/sdb1", "--format=exfat;reboot"], ""),
    (["use-usb", "/dev/sdb1", "--copy=yes"], ""),
    (["frobnicate"], ""),
    ([], ""),
])
def test_storagectl_rejects_bad_input(args, stdin):
    r = subprocess.run([sys.executable, str(STORAGECTL), *args], input=stdin, capture_output=True, text=True)
    assert r.returncode == 2, (r.stdout, r.stderr)


def load_helper():
    loader = importlib.machinery.SourceFileLoader("storagectl", str(STORAGECTL))
    spec = importlib.util.spec_from_loader("storagectl", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_storagectl_fstab_rewrite(tmp_path, monkeypatch):
    mod = load_helper()
    fstab = tmp_path / "fstab"
    fstab.write_text(
        "UUID=root / ext4 errors=remount-ro 0 1\n"
        "# an old untagged line from the previous installer:\n"
        "UUID=old /srv/wavedj/media exfat defaults,nofail 0 2\n"
        "/swapfile none swap sw 0 0\n"
    )
    monkeypatch.setattr(mod, "FSTAB", str(fstab))
    monkeypatch.setattr(mod, "run", lambda *a, **k: "")
    assert mod.our_fstab_entry()[0] == "UUID=old"
    mod.write_fstab("UUID=new /srv/wavedj/media ext4 defaults,nofail 0 2")
    lines = fstab.read_text().splitlines()
    assert "UUID=old /srv/wavedj/media exfat defaults,nofail 0 2" not in lines
    assert lines[-2:] == [mod.TAG, "UUID=new /srv/wavedj/media ext4 defaults,nofail 0 2"]
    assert "/swapfile none swap sw 0 0" in lines and lines[0].startswith("UUID=root")
    mod.write_fstab(None)
    text = fstab.read_text()
    assert "/srv/wavedj/media" not in text and mod.TAG not in text


def test_storagectl_share_pattern():
    mod = load_helper()
    good = ["//nas/music", "//192.168.1.20/Media/Music", "//nas.local/My Music"]
    bad = ["//nas", "nas/music", "//nas/music,uid=0", "//-nas/x", "//nas/mu\nsic"]
    assert all(mod.SHARE_RE.match(s) for s in good)
    assert not any(mod.SHARE_RE.match(s) for s in bad)


def test_upload_temp_dir_follows_storage(fake_storage, env):
    import tempfile

    app = create_app(Config())
    with TestClient(app):
        lib = app.state.ctx.library
        assert tempfile.gettempdir() == str(env["media"] / ".tmp")
        (env["media"] / ".wavedj-media").unlink()  # storage goes offline
        assert lib.pick_tmp_dir() == env["data"] / "tmp"
        assert tempfile.gettempdir() == str(env["data"] / "tmp")
    tempfile.tempdir = None


# Canned `lsblk -J -b -p` output: an 8 GB ex-installer stick (small ISO
# partition + EFI partition), a blank stick, a "superfloppy" exFAT stick, a
# stick with two partitions, and the internal eMMC (never listed).
LSBLK = {"blockdevices": [
    {"name": "/dev/mmcblk0", "size": 15758000128, "model": None, "label": None, "fstype": None, "tran": None,
     "type": "disk", "mountpoint": None,
     "children": [{"name": "/dev/mmcblk0p1", "size": 15000000000, "fstype": "ext4", "label": None,
                   "mountpoint": "/", "type": "part"}]},
    {"name": "/dev/sdb", "size": 8053063680, "model": "Cruzer Blade ", "label": None, "fstype": "iso9660",
     "tran": "usb", "type": "disk", "mountpoint": None,
     "children": [
         {"name": "/dev/sdb1", "size": 1046478848, "fstype": "iso9660", "label": "Debian 13", "mountpoint": None},
         {"name": "/dev/sdb2", "size": 4194304, "fstype": "vfat", "label": None, "mountpoint": None}]},
    {"name": "/dev/sdc", "size": 16000000000, "model": "Blank", "label": None, "fstype": None, "tran": "usb",
     "type": "disk", "mountpoint": None},
    {"name": "/dev/sdd", "size": 32000000000, "model": "Floppy", "label": "MUSIC", "fstype": "exfat",
     "tran": "usb", "type": "disk", "mountpoint": None},
    {"name": "/dev/sde", "size": 64000000000, "model": "Two", "label": None, "fstype": None, "tran": "usb",
     "type": "disk", "mountpoint": None,
     "children": [
         {"name": "/dev/sde1", "size": 1000000000, "fstype": "vfat", "label": None, "mountpoint": None},
         {"name": "/dev/sde2", "size": 62000000000, "fstype": "ntfs", "label": "DATA", "mountpoint": "/mnt/x"}]},
]}


def test_storagectl_groups_drives_and_picks_partition():
    mod = load_helper()
    drives = {d["path"]: d for d in mod.drives_from_lsblk(LSBLK, "/dev/mmcblk0")}
    assert sorted(drives) == ["/dev/sdb", "/dev/sdc", "/dev/sdd", "/dev/sde"]  # eMMC excluded
    assert drives["/dev/sdb"]["size"] == "8.1 GB"
    assert [p["path"] for p in drives["/dev/sdb"]["partitions"]] == ["/dev/sdb1", "/dev/sdb2"]
    assert drives["/dev/sdb"]["use_partition"] == "/dev/sdb2"  # iso9660 is not usable; only the tiny EFI one
    assert drives["/dev/sdc"]["use_partition"] == ""  # blank: must be formatted
    assert drives["/dev/sdd"]["use_partition"] == "/dev/sdd"  # filesystem directly on the disk
    assert drives["/dev/sde"]["use_partition"] == "/dev/sde2"  # the largest usable partition
    # A partition resolves to its whole drive (formatting always erases the whole drive).
    assert mod.find_drive("/dev/sdb1", list(drives.values()))["path"] == "/dev/sdb"
    assert mod.find_drive("/dev/sdz1", list(drives.values())) is None


def test_storagectl_format_always_targets_whole_drive(monkeypatch):
    mod = load_helper()
    drives = mod.drives_from_lsblk(LSBLK, "/dev/mmcblk0")
    monkeypatch.setattr(mod, "list_usb", lambda: drives)
    monkeypatch.setattr(mod, "status", lambda: {"type": "internal", "mounted": False, "device": ""})
    formatted = []

    class Stop(Exception):
        pass

    def fake_format(drive, fs):
        formatted.append((drive["path"], fs))
        raise Stop

    monkeypatch.setattr(mod, "format_drive", fake_format)
    with pytest.raises(Stop):
        mod.use_usb("/dev/sdb1", "exfat", True)  # the small ISO partition was selected
    assert formatted == [("/dev/sdb", "exfat")]


def test_storagectl_format_choices():
    mod = load_helper()
    assert mod.DEFAULT_FORMAT == "exfat"
    assert set(mod.FORMATS) == {"exfat", "fat32", "ntfs", "ext4"}
    for fs, (cmd, ptype) in mod.FORMATS.items():
        assert ptype == (mod.LINUX_DATA if fs == "ext4" else mod.MS_DATA)
    assert "-m" in mod.FORMATS["ext4"][0]  # no 5% reserved space on a media drive
