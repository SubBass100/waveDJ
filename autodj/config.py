"""Runtime configuration, read from environment variables.

Production defaults match what deploy/install.sh sets up. For development,
point AUTODJ_DATA / AUTODJ_MEDIA at local folders and set AUTODJ_DECK=fake
(no audio at all) or AUTODJ_AO=null (real mpv, silent output).
"""
from __future__ import annotations

import os
import shlex
from dataclasses import dataclass, field
from pathlib import Path

KINDS = ("music", "announcement")
# Folder name on disk / Samba share name for each kind.
KIND_DIRS = {"music": "music", "announcement": "announcements"}


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


def _default_run_dir() -> str:
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg:
        return os.path.join(xdg, "autodj")
    return "/tmp/autodj-run"


@dataclass
class Config:
    data_dir: Path = field(default_factory=lambda: Path(_env("AUTODJ_DATA", "/var/lib/autodj")))
    media_dir: Path = field(default_factory=lambda: Path(_env("AUTODJ_MEDIA", "/srv/autodj/media")))
    run_dir: Path = field(default_factory=lambda: Path(_env("AUTODJ_RUN", _default_run_dir())))
    host: str = field(default_factory=lambda: _env("AUTODJ_HOST", "0.0.0.0"))
    port: int = field(default_factory=lambda: int(_env("AUTODJ_PORT", "80")))
    # "mpv" for real playback, "fake" for a simulated deck (tests / UI dev).
    deck: str = field(default_factory=lambda: _env("AUTODJ_DECK", "mpv"))
    mpv_bin: str = field(default_factory=lambda: _env("AUTODJ_MPV", "mpv"))
    # mpv --ao value; empty = let mpv choose (pipewire on the appliance).
    mpv_ao: str = field(default_factory=lambda: _env("AUTODJ_AO", ""))
    ffmpeg_bin: str = field(default_factory=lambda: _env("AUTODJ_FFMPEG", "ffmpeg"))
    # ffmpeg input arguments used for listen-in. Default captures whatever the
    # box is playing via the PipeWire/Pulse monitor of the default sink.
    stream_input: list[str] = field(
        default_factory=lambda: shlex.split(_env("AUTODJ_STREAM_INPUT", "-f pulse -i @DEFAULT_MONITOR@"))
    )
    stream_bitrate: str = field(default_factory=lambda: _env("AUTODJ_STREAM_BITRATE", "128k"))
    # Command prefix for the privileged time helper, or "fake".
    timectl: list[str] = field(
        default_factory=lambda: shlex.split(_env("AUTODJ_TIMECTL", "sudo -n /usr/local/lib/autodj/timectl"))
    )
    # Full rescan interval. inotify does not see files changed directly on a
    # NAS (SMB) share, so a periodic scan catches those. 0 disables it.
    rescan_minutes: float = field(default_factory=lambda: float(_env("AUTODJ_RESCAN_MINUTES", "10")))
    # Speed multiplier for the fake deck (tests use large values).
    fake_speed: float = field(default_factory=lambda: float(_env("AUTODJ_FAKE_SPEED", "1")))

    @property
    def db_path(self) -> Path:
        return self.data_dir / "autodj.db"

    def kind_root(self, kind: str) -> Path:
        return self.media_dir / KIND_DIRS[kind]

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        for kind in KINDS:
            self.kind_root(kind).mkdir(parents=True, exist_ok=True)
