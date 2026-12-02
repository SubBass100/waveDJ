from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.fixture(scope="session")
def mp3_factory(tmp_path_factory):
    """Returns make(dest_path, seconds, title=None) that copies a cached sine-tone MP3."""
    cache = tmp_path_factory.mktemp("mp3cache")

    def make(dest: Path, seconds: float = 2.0, title: str | None = None) -> Path:
        key = f"{seconds:.2f}_{title or ''}".replace("/", "_")
        src = cache / f"{key}.mp3"
        if not src.exists():
            cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                   "-i", f"sine=frequency=440:duration={seconds}", "-c:a", "libmp3lame", "-b:a", "64k"]
            if title:
                cmd += ["-metadata", f"title={title}", "-metadata", "artist=Test Artist"]
            subprocess.run(cmd + [str(src)], check=True)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(src, dest)
        return dest

    return make


@pytest.fixture
def env(tmp_path, monkeypatch):
    data, media = tmp_path / "data", tmp_path / "media"
    monkeypatch.setenv("WAVEDJ_DATA", str(data))
    monkeypatch.setenv("WAVEDJ_MEDIA", str(media))
    monkeypatch.setenv("WAVEDJ_RUN", str(tmp_path / "run"))
    monkeypatch.setenv("WAVEDJ_DECK", "fake")
    monkeypatch.setenv("WAVEDJ_TIMECTL", "fake")
    monkeypatch.setenv("WAVEDJ_AUDIO", "fake")
    monkeypatch.setenv("WAVEDJ_NETCTL", "fake")
    monkeypatch.setenv("WAVEDJ_FAKE_SPEED", "1")
    return {"data": data, "media": media}
