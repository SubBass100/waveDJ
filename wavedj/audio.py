"""Settings > Sound output: choose the speaker, headphone jack, USB sound card...

PipeWire (via its PulseAudio layer and `pactl`) is told which output is the
default. Both mpv decks and Listen-in follow the default output, and PipeWire
moves streams that are already playing, so a switch takes effect mid-song.

A built-in sound card with a speaker and a headphone jack is ONE output
("sink") with two "ports"; a USB sound card is a separate sink. So a choice
is (sink, port) where port None means "automatic" (the card switches to the
jack when something is plugged in).

No root is needed: pactl talks to the wavedj user's own PipeWire.
WAVEDJ_AUDIO=fake simulates pactl for development and tests.
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
from typing import Awaitable, Callable

from .config import Config
from .db import DB

log = logging.getLogger("wavedj.audio")

SETTING = "audio_output"
# PipeWire's placeholder when there is no real sound card; choosing it = silence.
DUMMY_SINKS = {"auto_null"}
UPDATE_HINT = "sudo ./deploy/install.sh --update"


class AudioError(ValueError):
    pass


def port_label(port: dict) -> str:
    name = (port.get("name") or "").lower()
    if "headphone" in name:
        return "Headphone jack"
    if "speaker" in name:
        return "Speaker"
    if "lineout" in name or "line-out" in name:
        return "Line out"
    if "hdmi" in name:
        return "HDMI / DisplayPort"
    return port.get("description") or port.get("name") or "Output"


def outputs_from(sinks: list[dict]) -> list[dict]:
    """Turn `pactl -f json list sinks` into the choices shown in the UI."""
    out = []
    for s in sinks:
        if s["name"] in DUMMY_SINKS:
            continue
        name, desc = s["name"], s.get("description") or s["name"]
        ports = s.get("ports") or []
        if len(ports) > 1:
            has_jack = any("headphone" in (p.get("name") or "").lower() for p in ports)
            out.append({"id": f"{name}|", "sink": name, "port": None, "available": True,
                        "label": f"{desc} — Automatic" + (" (headphone jack when plugged in)" if has_jack else "")})
            for p in ports:
                unplugged = p.get("availability") == "not available"
                out.append({"id": f"{name}|{p['name']}", "sink": name, "port": p["name"], "available": not unplugged,
                            "label": f"{desc} — {port_label(p)}" + (" (not plugged in)" if unplugged else "")})
        else:
            out.append({"id": f"{name}|", "sink": name, "port": None, "available": True, "label": desc})
    return out


class FakePactl:
    """Just enough of pactl for development and tests."""

    def __init__(self):
        self.sinks = [
            {"name": "alsa_output.pci-0000_00_1b.0.analog-stereo", "description": "Built-in Audio",
             "mute": False, "active_port": "analog-output-speaker",
             "ports": [
                 {"name": "analog-output-speaker", "description": "Speakers", "availability": "availability unknown"},
                 {"name": "analog-output-headphones", "description": "Headphones", "availability": "not available"},
             ]},
            {"name": "alsa_output.usb-Generic_USB_Audio-00.analog-stereo", "description": "USB Audio Device",
             "mute": False, "active_port": "analog-output", "ports": [
                 {"name": "analog-output", "description": "Analog Output", "availability": "availability unknown"}]},
        ]
        self.default = self.sinks[0]["name"]
        self.calls: list[tuple[str, ...]] = []

    def _sink(self, name: str) -> dict:
        for s in self.sinks:
            if s["name"] == name:
                return s
        raise AudioError(f"No such entity: {name}")

    async def __call__(self, *args: str) -> str:
        self.calls.append(args)
        if args == ("-f", "json", "list", "sinks"):
            return json.dumps(self.sinks)
        if args == ("get-default-sink",):
            return self.default + "\n"
        if args == ("info",):
            return f"Server Name: fake\nDefault Sink: {self.default}\n"
        cmd = args[0]
        if cmd == "set-default-sink":
            self.default = self._sink(args[1])["name"]
        elif cmd == "set-sink-port":
            s = self._sink(args[1])
            if args[2] not in [p["name"] for p in s["ports"]]:
                raise AudioError("No such port")
            s["active_port"] = args[2]
        elif cmd == "set-sink-mute":
            self._sink(args[1])["mute"] = args[2] in ("1", "true", "yes")
        elif cmd == "set-sink-volume":
            self._sink(args[1])
        else:
            raise AudioError(f"fake pactl: unsupported {args}")
        return ""


class AudioOutput:
    def __init__(self, cfg: Config, db: DB, pactl: Callable[..., Awaitable[str]] | None = None,
                 cards_file: str = "/proc/asound/cards"):
        self.cfg = cfg
        self.cards_file = cards_file
        self.db = db
        self.fake = cfg.audio == "fake"
        self.pactl = pactl or (FakePactl() if self.fake else self._exec_pactl)
        self.on_change: list[Callable[[], Awaitable[None]]] = []
        self._lock = asyncio.Lock()

    @staticmethod
    async def _exec_pactl(*args: str) -> str:
        try:
            proc = await asyncio.create_subprocess_exec(
                "pactl", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        except FileNotFoundError:
            raise AudioError("pactl is not installed (package pulseaudio-utils)") from None
        out, err = await asyncio.wait_for(proc.communicate(), timeout=10)
        if proc.returncode != 0:
            raise AudioError((err or out).decode(errors="replace").strip() or "pactl failed")
        return out.decode(errors="replace")

    # ----------------------------------------------------------- queries
    async def sinks(self) -> list[dict]:
        return json.loads(await self.pactl("-f", "json", "list", "sinks") or "[]")

    async def default_sink(self) -> str | None:
        name = (await self.pactl("get-default-sink")).strip()
        if not name or name.startswith("@"):
            for line in (await self.pactl("info")).splitlines():
                if line.startswith("Default Sink:"):
                    name = line.split(":", 1)[1].strip()
        return None if not name or name.startswith("@") else name

    def selected(self) -> dict | None:
        sel = self.db.get_setting(SETTING)
        return sel if isinstance(sel, dict) and sel.get("sink") else None

    def diagnose(self, pactl_error: str | None = None) -> dict:
        """Why are there no outputs? Lists the sound cards Linux found."""
        try:
            text = open(self.cards_file).read()
        except OSError:
            text = ""
        # /proc/asound/cards: " 0 [PCH            ]: HDA-Intel - HDA Intel PCH" + a detail line
        cards = [line.split("]:", 1)[1].strip() for line in text.splitlines() if "]:" in line]
        if pactl_error and "not installed" in pactl_error:
            hint = f"A sound tool is missing ({pactl_error}). Update waveDJ: {UPDATE_HINT}"
        elif pactl_error:
            first = pactl_error.strip().splitlines()[0] if pactl_error.strip() else pactl_error
            hint = (f"The sound system (PipeWire) is not answering ({first}). Reboot the box; if it persists, "
                    "run: systemctl --user -M wavedj@ status pipewire pipewire-pulse wireplumber")
        elif not cards:
            hint = ("Linux found no sound card. On a Wyse 3040 or another Intel Atom box, update waveDJ "
                    f"({UPDATE_HINT}) to install the audio firmware, then reboot.")
        else:
            hint = ("The sound card was found but has no outputs yet. Reboot once after installing; if it "
                    "persists, run: sudo -u wavedj XDG_RUNTIME_DIR=/run/user/$(id -u wavedj) wpctl status")
        return {"cards": cards, "hint": hint}

    async def state(self) -> dict:
        try:
            sinks = await self.sinks()
        except AudioError as e:
            return {"outputs": [], "selected": None, "now": None, "fake": self.fake,
                    "diagnostics": self.diagnose(str(e))}
        outputs = outputs_from(sinks)
        default = await self.default_sink()
        sel = self.selected()
        by_name = {s["name"]: s for s in sinks}
        now = None
        if default in by_name:
            s = by_name[default]
            active = next((p for p in s.get("ports") or [] if p["name"] == s.get("active_port")), None)
            now = s.get("description") or default
            if active and len(s.get("ports") or []) > 1:
                now += f" · {port_label(active)}"
        if sel:
            sel_id = f"{sel['sink']}|{sel.get('port') or ''}"
            if not any(o["id"] == sel_id for o in outputs):
                outputs.append({"id": sel_id, "sink": sel["sink"], "port": sel.get("port"), "available": False,
                                "connected": False,
                                "label": f"{sel.get('label') or sel['sink']} (not connected)"})
        else:
            sel_id = f"{default}|" if default else None
        result = {"outputs": outputs, "selected": sel_id, "now": now, "fake": self.fake}
        if not outputs_from(sinks) and not self.fake:
            result["diagnostics"] = self.diagnose()
            result["now"] = None
        return result

    # ----------------------------------------------------------- actions
    async def select(self, output_id: str) -> dict:
        async with self._lock:
            outputs = outputs_from(await self.sinks())
            choice = next((o for o in outputs if o["id"] == output_id), None)
            if choice is None:
                raise AudioError("that sound output is not available")
            await self._apply(choice["sink"], choice["port"], set_volume=True)
            self.db.set_setting(SETTING, {"sink": choice["sink"], "port": choice["port"], "label": choice["label"]})
        await self._changed()
        return await self.state()

    async def _apply(self, sink: str, port: str | None, set_volume: bool) -> None:
        await self.pactl("set-default-sink", sink)
        if port:
            await self.pactl("set-sink-port", sink, port)
        if set_volume:
            # waveDJ's own volume slider should be the only volume control.
            await self.pactl("set-sink-mute", sink, "0")
            await self.pactl("set-sink-volume", sink, "100%")
        log.info("sound output: %s%s", sink, f" port {port}" if port else "")

    async def reapply_if_needed(self) -> bool:
        """Startup / once a minute: make the saved choice current again if the
        device is present (e.g. a USB sound card plugged in after boot)."""
        sel = self.selected()
        if not sel:
            return False
        async with self._lock:
            sinks = {s["name"]: s for s in await self.sinks()}
            s = sinks.get(sel["sink"])
            if s is None:
                return False
            port = sel.get("port")
            if port and port not in [p["name"] for p in s.get("ports") or []]:
                port = None
            if await self.default_sink() == s["name"] and (not port or s.get("active_port") == port):
                return False
            await self._apply(s["name"], port, set_volume=False)
        await self._changed()
        return True

    async def _changed(self) -> None:
        for cb in self.on_change:
            try:
                await cb()
            except Exception:
                log.exception("sound output change callback failed")

    async def test_sound(self) -> None:
        """A short tone on the current output, mixed over whatever is playing."""
        if self.fake:
            return
        args = [self.cfg.mpv_bin, "--no-config", "--no-video", "--no-terminal", "--volume=60",
                "--audio-client-name=wavedj-test"]
        if self.cfg.mpv_ao:
            args.append(f"--ao={self.cfg.mpv_ao}")
        args.append("av://lavfi:sine=frequency=660:duration=1.2")
        proc = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        _, err = await asyncio.wait_for(proc.communicate(), timeout=15)
        if proc.returncode != 0:
            raise AudioError("could not play the test sound: " + err.decode(errors="replace").strip()[-300:])

    def snapshot_fake(self) -> dict:
        """For tests: the fake pactl's state."""
        assert isinstance(self.pactl, FakePactl)
        return {"default": self.pactl.default, "sinks": copy.deepcopy(self.pactl.sinks)}
