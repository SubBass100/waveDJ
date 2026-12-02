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


def card_profiles(card: dict) -> list[tuple[str, dict]]:
    """pactl prints profiles as an object keyed by name; accept a list too."""
    profs = card.get("profiles") or {}
    if isinstance(profs, list):
        return [(p.get("name", ""), p) for p in profs]
    return list(profs.items())


def card_label(card: dict) -> str:
    props = card.get("properties") or {}
    return props.get("device.description") or props.get("alsa.card_name") or card.get("name") or "Sound card"


def sink_belongs_to(sink: dict, card: dict) -> bool:
    props = sink.get("properties") or {}
    if props.get("device.id") is not None and str(props.get("device.id")) == str(card.get("index")):
        return True
    cname = card.get("name") or ""
    if cname.startswith("alsa_card."):
        return sink.get("name", "").startswith("alsa_output." + cname[len("alsa_card."):])
    return False


def _profile_available(p: dict) -> bool:
    return p.get("available") not in (False, "no", 0)


def profile_outputs(cards: list[dict], sinks: list[dict]) -> list[dict]:
    """Extra choices: output profiles a card is NOT using yet. This is how a
    card that PipeWire left switched off (or on HDMI only) can be turned on,
    e.g. an Intel Atom box's speaker/headphone codec."""
    out = []
    for c in cards:
        active = c.get("active_profile")
        has_sink = any(sink_belongs_to(sk, c) for sk in sinks)
        seen = set()
        options = []
        for name, p in card_profiles(c):
            if not name or name == "off" or int(p.get("sinks") or 0) < 1 or not _profile_available(p):
                continue
            if name == active and has_sink:
                continue  # already listed as a normal output
            key = name.split("+input:")[0]
            if key in seen:
                continue
            seen.add(key)
            desc = (p.get("description") or name).replace(" + ", ", ")
            options.append((name == "pro-audio", -int(p.get("priority") or 0), {
                "id": f"profile:{c['name']}|{name}", "card": c["name"], "profile": name, "sink": None,
                "port": None, "available": True, "label": f"{card_label(c)} — {desc} (turn on)",
            }))
        out += [o for *_, o in sorted(options, key=lambda t: (t[0], t[1]))]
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
        self.cards: list[dict] = []
        self.profile_sinks: dict[tuple[str, str], list[dict]] = {}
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
        if args == ("-f", "json", "list", "cards"):
            return json.dumps(self.cards)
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
        elif cmd == "set-card-profile":
            card = next((c for c in self.cards if c["name"] == args[1]), None)
            if card is None or args[2] not in dict(card_profiles(card)):
                raise AudioError("No such entity")
            self.sinks = [sk for sk in self.sinks if not sink_belongs_to(sk, card)]
            self.sinks += json.loads(json.dumps(self.profile_sinks.get((args[1], args[2]), [])))
            card["active_profile"] = args[2]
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

    async def cards(self) -> list[dict]:
        try:
            return json.loads(await self.pactl("-f", "json", "list", "cards") or "[]")
        except (AudioError, ValueError):
            return []

    async def options(self) -> tuple[list[dict], list[dict], list[dict]]:
        sinks, cards = await self.sinks(), await self.cards()
        return outputs_from(sinks) + profile_outputs(cards, sinks), sinks, cards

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
        cards = await self.cards()
        outputs = outputs_from(sinks) + profile_outputs(cards, sinks)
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
        diag = self.diagnose()
        result = {"outputs": outputs, "selected": sel_id, "now": now, "fake": self.fake, "cards": diag["cards"]}
        if not outputs_from(sinks) and not self.fake:
            result["diagnostics"] = diag
            result["now"] = None
        return result

    # ----------------------------------------------------------- actions
    async def select(self, output_id: str) -> dict:
        async with self._lock:
            outputs, sinks, cards = await self.options()
            choice = next((o for o in outputs if o["id"] == output_id), None)
            if choice is None:
                raise AudioError("that sound output is not available")
            saved = {"sink": choice["sink"], "port": choice["port"], "label": choice["label"]}
            if choice.get("profile"):
                # Turn the card's output on, then use the output it creates.
                sink = await self._activate_profile(choice["card"], choice["profile"])
                saved.update(sink=sink, card=choice["card"], profile=choice["profile"],
                             label=choice["label"].replace(" (turn on)", ""))
                await self._apply(sink, None, set_volume=True)
            else:
                card = next((c for c in cards if any(sink_belongs_to(sk, c) for sk in sinks
                                                    if sk["name"] == choice["sink"])), None)
                if card:
                    saved.update(card=card["name"], profile=card.get("active_profile"))
                await self._apply(choice["sink"], choice["port"], set_volume=True)
            self.db.set_setting(SETTING, saved)
        await self._changed()
        return await self.state()

    async def _activate_profile(self, card_name: str, profile: str) -> str:
        await self.pactl("set-card-profile", card_name, profile)
        for _ in range(20):
            card = next((c for c in await self.cards() if c["name"] == card_name), {"name": card_name})
            mine = [sk for sk in await self.sinks() if sink_belongs_to(sk, card)]
            if mine:
                return mine[0]["name"]
            await asyncio.sleep(0.25)
        raise AudioError("the sound card was switched on but no output appeared")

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
            turned_on = False
            if sel["sink"] not in sinks and sel.get("card") and sel.get("profile"):
                # e.g. after a reboot PipeWire left the card off again
                card = next((c for c in await self.cards() if c["name"] == sel["card"]), None)
                if card and card.get("active_profile") != sel["profile"] \
                        and sel["profile"] in dict(card_profiles(card)):
                    try:
                        sel = {**sel, "sink": await self._activate_profile(sel["card"], sel["profile"])}
                    except AudioError as e:
                        log.warning("could not turn the sound card back on: %s", e)
                        return False
                    sinks = {s["name"]: s for s in await self.sinks()}
                    turned_on = True
            s = sinks.get(sel["sink"])
            if s is None:
                return False
            port = sel.get("port")
            if port and port not in [p["name"] for p in s.get("ports") or []]:
                port = None
            if (not turned_on and await self.default_sink() == s["name"]
                    and (not port or s.get("active_port") == port)):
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
