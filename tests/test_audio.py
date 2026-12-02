"""Settings > Sound output."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from wavedj.audio import AudioError, AudioOutput, FakePactl, outputs_from
from wavedj.config import Config
from wavedj.db import DB
from wavedj.main import create_app

# Trimmed `pactl -f json list sinks` as seen on an Intel HDA thin client with
# a USB sound card plugged in.
WYSE_SINKS = [
    {"name": "alsa_output.pci-0000_00_1b.0.analog-stereo", "description": "Built-in Audio Analog Stereo",
     "active_port": "analog-output-speaker", "ports": [
         {"name": "analog-output-speaker", "description": "Speakers", "availability": "availability unknown"},
         {"name": "analog-output-headphones", "description": "Headphones", "availability": "not available"}]},
    {"name": "alsa_output.pci-0000_00_1b.0.hdmi-stereo", "description": "Built-in Audio Digital Stereo (HDMI)",
     "active_port": "hdmi-output-0", "ports": [
         {"name": "hdmi-output-0", "description": "HDMI / DisplayPort", "availability": "available"}]},
    {"name": "alsa_output.usb-C-Media_USB_Audio-00.analog-stereo", "description": "USB Audio Device",
     "active_port": None, "ports": []},
]


def test_outputs_for_builtin_speaker_and_jack():
    outs = outputs_from(WYSE_SINKS)
    labels = [o["label"] for o in outs]
    assert labels == [
        "Built-in Audio Analog Stereo — Automatic (headphone jack when plugged in)",
        "Built-in Audio Analog Stereo — Speaker",
        "Built-in Audio Analog Stereo — Headphone jack (not plugged in)",
        "Built-in Audio Digital Stereo (HDMI)",
        "USB Audio Device",
    ]
    assert outs[0]["port"] is None and outs[1]["port"] == "analog-output-speaker"
    assert outs[2]["available"] is False


class Recorder(FakePactl):
    def __init__(self, sinks, default):
        super().__init__()
        self.sinks = json.loads(json.dumps(sinks))
        self.default = default


def make(tmp_path, pactl):
    cfg = Config()
    cfg.audio = "pactl"
    return AudioOutput(cfg, DB(tmp_path / "a.db"), pactl=pactl)


async def test_select_port_issues_pactl_commands(tmp_path):
    p = Recorder(WYSE_SINKS, WYSE_SINKS[2]["name"])
    a = make(tmp_path, p)
    jack = "alsa_output.pci-0000_00_1b.0.analog-stereo|analog-output-headphones"
    st = await a.select(jack)
    sets = [c for c in p.calls if c[0].startswith("set-")]
    assert sets == [
        ("set-default-sink", "alsa_output.pci-0000_00_1b.0.analog-stereo"),
        ("set-sink-port", "alsa_output.pci-0000_00_1b.0.analog-stereo", "analog-output-headphones"),
        ("set-sink-mute", "alsa_output.pci-0000_00_1b.0.analog-stereo", "0"),
        ("set-sink-volume", "alsa_output.pci-0000_00_1b.0.analog-stereo", "100%"),
    ]
    assert st["selected"] == jack and st["now"] == "Built-in Audio Analog Stereo · Headphone jack"
    with pytest.raises(AudioError):
        await a.select("nonexistent|")


async def test_reapply_only_when_needed(tmp_path):
    usb = WYSE_SINKS[2]["name"]
    p = Recorder(WYSE_SINKS[:2], WYSE_SINKS[0]["name"])  # USB card unplugged
    a = make(tmp_path, p)
    a.db.set_setting("audio_output", {"sink": usb, "port": None, "label": "USB Audio Device"})
    assert await a.reapply_if_needed() is False  # not present: leave the current output alone
    st = await a.state()
    assert st["selected"] == f"{usb}|" and any("(not connected)" in o["label"] for o in st["outputs"])
    p.sinks.append(json.loads(json.dumps(WYSE_SINKS[2])))  # plugged in
    assert await a.reapply_if_needed() is True
    assert p.default == usb
    assert await a.reapply_if_needed() is False  # already current


async def test_default_sink_fallback_to_info(tmp_path):
    class Odd(Recorder):
        async def __call__(self, *args):
            if args == ("get-default-sink",):
                return "@DEFAULT_SINK@\n"
            return await super().__call__(*args)

    a = make(tmp_path, Odd(WYSE_SINKS, WYSE_SINKS[1]["name"]))
    assert await a.default_sink() == WYSE_SINKS[1]["name"]


def test_audio_api(env):
    app = create_app(Config())
    with TestClient(app) as c:
        c.post("/api/auth/setup", json={"password": "secret"})
        st = c.get("/api/audio").json()
        assert st["fake"] and len(st["outputs"]) == 4
        speaker = next(o["id"] for o in st["outputs"] if o["label"].endswith("Speaker"))
        usb = next(o["id"] for o in st["outputs"] if o["label"] == "USB Audio Device")
        with c.websocket_connect("/ws") as ws:
            ws.receive_json()
            r = c.put("/api/audio", json={"id": usb})
            assert r.status_code == 200 and r.json()["now"] == "USB Audio Device"
            assert any(ws.receive_json()["type"] == "audio" for _ in range(5))
        assert c.put("/api/audio", json={"id": "bogus|"}).status_code == 400
        assert c.post("/api/audio/test").status_code == 200
        c.put("/api/audio", json={"id": speaker})
    # The choice survives a restart.
    app2 = create_app(Config())
    with TestClient(app2) as c:
        c.post("/api/auth/login", json={"password": "secret"})
        assert c.get("/api/audio").json()["selected"] == speaker


def test_listen_in_survives_output_switch(env, monkeypatch):
    import wavedj.stream as stream_mod

    monkeypatch.setenv("WAVEDJ_STREAM_INPUT", "-re -f lavfi -i sine=frequency=440")
    monkeypatch.setattr(stream_mod, "IDLE_STOP_SECONDS", 0.3)
    app = create_app(Config())
    with TestClient(app) as c:
        c.post("/api/auth/setup", json={"password": "secret"})
        hub = app.state.ctx.stream
        usb = next(o["id"] for o in c.get("/api/audio").json()["outputs"] if o["label"] == "USB Audio Device")
        with c.stream("GET", "/stream/live.mp3") as r:
            got, switched, first_pid, continued = 0, False, None, False
            for chunk in r.iter_bytes():
                got += len(chunk)
                if not switched and got > 8000:
                    first_pid = hub.proc.pid
                    switched = True
                    c.put("/api/audio", json={"id": usb})  # encoder restarts underneath
                    new_pid = hub.proc.pid
                    got = 0
                elif switched and got > 8000:
                    continued = True  # same HTTP stream kept delivering audio
                    break
        assert switched and continued
        assert new_pid != first_pid
