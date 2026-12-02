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


DUMMY = [{"name": "auto_null", "description": "Dummy Output", "ports": []}]
CARDS_3040 = (" 0 [chtrt5672      ]: cht-bsw-rt5672 - cht-bsw-rt5672\n"
              "                      Dell Inc.-Wyse 3040\n"
              " 1 [Audio          ]: HdmiLpeAudio - Intel HDMI/DP LPE Audio\n"
              "                      Intel HDMI/DP LPE Audio\n")


def test_dummy_output_is_not_offered():
    assert outputs_from(DUMMY) == []
    assert [o["label"] for o in outputs_from(DUMMY + WYSE_SINKS[2:])] == ["USB Audio Device"]


async def test_diagnostics_when_no_sound_card(tmp_path):
    cards = tmp_path / "cards"
    cards.write_text("--- no soundcards ---\n")
    cfg = Config()
    cfg.audio = "pactl"
    a = AudioOutput(cfg, DB(tmp_path / "d.db"), pactl=Recorder(DUMMY, "auto_null"), cards_file=str(cards))
    st = await a.state()
    assert st["outputs"] == [] and st["now"] is None
    assert st["diagnostics"]["cards"] == []
    assert "firmware" in st["diagnostics"]["hint"] and "3040" in st["diagnostics"]["hint"]
    # The card exists (e.g. after installing firmware) but PipeWire has no outputs yet.
    cards.write_text(CARDS_3040)
    st = await a.state()
    assert st["diagnostics"]["cards"] == ["cht-bsw-rt5672 - cht-bsw-rt5672", "HdmiLpeAudio - Intel HDMI/DP LPE Audio"]
    assert "wpctl status" in st["diagnostics"]["hint"]


async def test_diagnostics_when_pactl_missing(tmp_path):
    async def broken(*args):
        raise AudioError("pactl is not installed (package pulseaudio-utils)")

    cfg = Config()
    cfg.audio = "pactl"
    a = AudioOutput(cfg, DB(tmp_path / "e.db"), pactl=broken, cards_file=str(tmp_path / "none"))
    st = await a.state()
    assert st["outputs"] == [] and "install.sh --update" in st["diagnostics"]["hint"]
    assert "pulseaudio-utils" in st["diagnostics"]["hint"]


async def test_no_diagnostics_when_outputs_exist(tmp_path):
    cfg = Config()
    cfg.audio = "pactl"
    a = AudioOutput(cfg, DB(tmp_path / "f.db"), pactl=Recorder(DUMMY + WYSE_SINKS, WYSE_SINKS[0]["name"]))
    assert "diagnostics" not in await a.state()


async def test_diagnostics_when_pipewire_not_running(tmp_path):
    async def refused(*args):
        raise AudioError("Connection failure: Connection refused\npa_context_connect() failed: Connection refused")

    cfg = Config()
    cfg.audio = "pactl"
    a = AudioOutput(cfg, DB(tmp_path / "g.db"), pactl=refused, cards_file=str(tmp_path / "none"))
    hint = (await a.state())["diagnostics"]["hint"]
    assert "PipeWire" in hint and "Connection refused" in hint and "\n" not in hint


# Wyse 3040-like: HDMI/DP LPE card active on HDMI 3; the rt5672 codec card
# (internal speaker + headphone jack) exists but PipeWire left it "off".
HDMI_SINK = {"name": "alsa_output.platform-HdmiLpeAudio.hdmi-stereo-extra2",
             "description": "Integrated Graphics Controller Digital Stereo (HDMI 3)", "active_port": None,
             "ports": [], "properties": {"device.id": "50"}}
CARDS_3040_PACTL = [
    {"index": 50, "name": "alsa_card.platform-HdmiLpeAudio", "active_profile": "output:hdmi-stereo-extra2",
     "properties": {"device.description": "Integrated Graphics Controller"},
     "profiles": {
         "output:hdmi-stereo": {"description": "Digital Stereo (HDMI) Output", "sinks": 1, "sources": 0,
                                "priority": 5900, "available": True},
         "output:hdmi-stereo-extra2": {"description": "Digital Stereo (HDMI 3) Output", "sinks": 1,
                                       "sources": 0, "priority": 5700, "available": True},
         "off": {"description": "Off", "sinks": 0, "sources": 0, "priority": 0, "available": True}}},
    {"index": 51, "name": "alsa_card.platform-cht-bsw-rt5672", "active_profile": "off",
     "properties": {"device.description": "cht-bsw-rt5672"},
     "profiles": {
         "HiFi": {"description": "Play HiFi quality Music", "sinks": 1, "sources": 1, "priority": 8000,
                  "available": True},
         "pro-audio": {"description": "Pro Audio", "sinks": 2, "sources": 2, "priority": 1, "available": True},
         "off": {"description": "Off", "sinks": 0, "sources": 0, "priority": 0, "available": True}}},
]
CODEC_SINK = {"name": "alsa_output.platform-cht-bsw-rt5672.HiFi__hw_chtrt5672__sink",
              "description": "cht-bsw-rt5672 Speaker + Headphones", "active_port": "[Out] Speaker",
              "properties": {"device.id": "51"},
              "ports": [{"name": "[Out] Speaker", "description": "Speaker", "availability": "availability unknown"},
                        {"name": "[Out] Headphones", "description": "Headphones", "availability": "not available"}]}


def wyse3040_pactl():
    p = Recorder([HDMI_SINK], HDMI_SINK["name"])
    p.cards = json.loads(json.dumps(CARDS_3040_PACTL))
    p.profile_sinks = {("alsa_card.platform-cht-bsw-rt5672", "HiFi"): [CODEC_SINK]}
    return p


async def test_card_that_is_off_can_be_turned_on(tmp_path):
    p = wyse3040_pactl()
    a = make(tmp_path, p)
    st = await a.state()
    labels = [o["label"] for o in st["outputs"]]
    assert labels[0] == "Integrated Graphics Controller Digital Stereo (HDMI 3)"
    assert "cht-bsw-rt5672 — Play HiFi quality Music (turn on)" in labels
    assert labels.index("cht-bsw-rt5672 — Play HiFi quality Music (turn on)") < \
        labels.index("cht-bsw-rt5672 — Pro Audio (turn on)")  # pro-audio last
    assert "Integrated Graphics Controller — Digital Stereo (HDMI) Output (turn on)" in labels
    hifi = next(o["id"] for o in st["outputs"] if "HiFi" in o["label"])
    st = await a.select(hifi)
    assert ("set-card-profile", "alsa_card.platform-cht-bsw-rt5672", "HiFi") in p.calls
    assert p.default == CODEC_SINK["name"]
    # Now the speaker and the jack are ordinary choices.
    labels = [o["label"] for o in st["outputs"]]
    assert "cht-bsw-rt5672 Speaker + Headphones — Speaker" in labels
    assert "cht-bsw-rt5672 Speaker + Headphones — Headphone jack (not plugged in)" in labels
    jack = next(o["id"] for o in st["outputs"] if o["label"].endswith("Headphone jack (not plugged in)"))
    await a.select(jack)
    assert a.selected()["card"] == "alsa_card.platform-cht-bsw-rt5672"
    assert a.selected()["profile"] == "HiFi" and a.selected()["port"] == "[Out] Headphones"


async def test_card_turned_back_on_after_reboot(tmp_path):
    p = wyse3040_pactl()
    a = make(tmp_path, p)
    await a.select(next(o["id"] for o in (await a.state())["outputs"] if "HiFi" in o["label"]))
    # "Reboot": PipeWire comes up with the codec card off and HDMI as default again.
    p.sinks, p.default = [json.loads(json.dumps(HDMI_SINK))], HDMI_SINK["name"]
    p.cards = json.loads(json.dumps(CARDS_3040_PACTL))
    assert await a.reapply_if_needed() is True
    assert p.default == CODEC_SINK["name"]
    assert p.cards[1]["active_profile"] == "HiFi"
