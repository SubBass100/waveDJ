"""Runtime configuration, read from environment variables.

Production defaults match what deploy/install.sh sets up. For development,
point WAVEDJ_DATA / WAVEDJ_MEDIA at local folders and set WAVEDJ_DECK=fake
(no audio at all) or WAVEDJ_AO=null (real mpv, silent output).
"""
from __future__ import annotations

import os
import shlex
from dataclasses import dataclass, field
from pathlib import Path

KINDS = ("music", "announcement")
# Folder name on disk / Samba share name for each kind.
KIND_DIRS = {"music": "music", "announcement": "announcements"}
# Present at the top of every storage location. If it is missing, the drive or
# share is offline and the library must not be pruned.
MARKER = ".wavedj-media"


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


def _default_run_dir() -> str:
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg:
        return os.path.join(xdg, "wavedj")
    return "/tmp/wavedj-run"


@dataclass
class Config:
    data_dir: Path = field(default_factory=lambda: Path(_env("WAVEDJ_DATA", "/var/lib/wavedj")))
    media_dir: Path = field(default_factory=lambda: Path(_env("WAVEDJ_MEDIA", "/srv/wavedj/media")))
    run_dir: Path = field(default_factory=lambda: Path(_env("WAVEDJ_RUN", _default_run_dir())))
    host: str = field(default_factory=lambda: _env("WAVEDJ_HOST", "0.0.0.0"))
    port: int = field(default_factory=lambda: int(_env("WAVEDJ_PORT", "80")))
    # "mpv" for real playback, "fake" for a simulated deck (tests / UI dev).
    deck: str = field(default_factory=lambda: _env("WAVEDJ_DECK", "mpv"))
    mpv_bin: str = field(default_factory=lambda: _env("WAVEDJ_MPV", "mpv"))
    # mpv --ao value; empty = let mpv choose (pipewire on the appliance).
    mpv_ao: str = field(default_factory=lambda: _env("WAVEDJ_AO", ""))
    ffmpeg_bin: str = field(default_factory=lambda: _env("WAVEDJ_FFMPEG", "ffmpeg"))
    # ffmpeg input arguments used for listen-in. Default captures whatever the
    # box is playing via the PipeWire/Pulse monitor of the default sink.
    stream_input: list[str] = field(
        default_factory=lambda: shlex.split(_env("WAVEDJ_STREAM_INPUT", "-f pulse -i @DEFAULT_MONITOR@"))
    )
    stream_bitrate: str = field(default_factory=lambda: _env("WAVEDJ_STREAM_BITRATE", "128k"))
    # Command prefix for the privileged time helper, or "fake".
    timectl: list[str] = field(
        default_factory=lambda: shlex.split(_env("WAVEDJ_TIMECTL", "sudo -n /usr/local/lib/wavedj/timectl"))
    )
    # Command prefix for the privileged storage helper, or "fake".
    storagectl: list[str] = field(
        default_factory=lambda: shlex.split(_env("WAVEDJ_STORAGECTL", "sudo -n /usr/local/lib/wavedj/storagectl"))
    )
    # Command prefix for the privileged network helper, or "fake".
    netctl: list[str] = field(
        default_factory=lambda: shlex.split(_env("WAVEDJ_NETCTL", "sudo -n /usr/local/lib/wavedj/netctl"))
    )
    # Seconds to confirm a static IP before it reverts to DHCP.
    net_confirm_seconds: float = field(default_factory=lambda: float(_env("WAVEDJ_NET_CONFIRM_SECONDS", "30")))
    # "pactl" to switch sound outputs through PipeWire, or "fake".
    audio: str = field(default_factory=lambda: _env("WAVEDJ_AUDIO", "pactl"))
    fstab_path: Path = field(default_factory=lambda: Path(_env("WAVEDJ_FSTAB", "/etc/fstab")))
    # Full rescan interval. inotify does not see files changed directly on a
    # NAS (SMB) share, so a periodic scan catches those. 0 disables it.
    rescan_minutes: float = field(default_factory=lambda: float(_env("WAVEDJ_RESCAN_MINUTES", "10")))
    # Speed multiplier for the fake deck (tests use large values).
    fake_speed: float = field(default_factory=lambda: float(_env("WAVEDJ_FAKE_SPEED", "1")))

    @property
    def db_path(self) -> Path:
        return self.data_dir / "wavedj.db"

    def kind_root(self, kind: str) -> Path:
        return self.media_dir / KIND_DIRS[kind]

    @property
    def marker(self) -> Path:
        return self.media_dir / MARKER

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.media_dir.mkdir(parents=True, exist_ok=True)
