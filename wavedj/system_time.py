"""System time settings: time zone and NTP servers.

The app runs as an unprivileged user. Changes go through a tiny root helper
(deploy/timectl) that is allowed via sudoers. Reading status needs no root.
In development (WAVEDJ_TIMECTL=fake) everything is kept in memory.
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, available_timezones

from .config import Config
from .db import DB

log = logging.getLogger("wavedj.time")

_HOST_RE = re.compile(
    r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
)
DEFAULT_NTP = ["pool.ntp.org"]


class TimeError(ValueError):
    pass


def valid_server(s: str) -> bool:
    try:
        ipaddress.ip_address(s)
        return True
    except ValueError:
        return bool(_HOST_RE.match(s))


def parse_servers(value: str | list[str]) -> list[str]:
    if isinstance(value, str):
        items = re.split(r"[\s,]+", value)
    else:
        items = list(value)
    servers = [s.strip() for s in items if s and s.strip()]
    if not servers:
        raise TimeError("enter at least one NTP server")
    if len(servers) > 5:
        raise TimeError("at most 5 NTP servers")
    for s in servers:
        if not valid_server(s):
            raise TimeError(f"invalid NTP server: {s}")
    return servers


def detect_system_timezone() -> str:
    try:
        tz = Path("/etc/timezone").read_text().strip()
        if tz:
            ZoneInfo(tz)
            return tz
    except Exception:
        pass
    try:
        target = os.path.realpath("/etc/localtime")
        if "zoneinfo/" in target:
            tz = target.split("zoneinfo/", 1)[1]
            ZoneInfo(tz)
            return tz
    except Exception:
        pass
    return "UTC"


class TimeBackend:
    def __init__(self, cfg: Config, db: DB):
        self.cfg = cfg
        self.db = db
        self.fake = cfg.timectl == ["fake"]

    def timezone(self) -> str:
        tz = self.db.get_setting("timezone")
        if not tz:
            tz = detect_system_timezone()
            self.db.set_setting("timezone", tz)
        return tz

    def ntp_servers(self) -> list[str]:
        return self.db.get_setting("ntp_servers") or list(DEFAULT_NTP)

    @staticmethod
    def timezones() -> list[str]:
        return sorted(z for z in available_timezones() if "/" in z or z == "UTC")

    async def _run(self, *args: str, privileged: bool = True) -> str:
        cmd = [*self.cfg.timectl, *args] if privileged else list(args)
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        out, err = await asyncio.wait_for(proc.communicate(), timeout=20)
        if proc.returncode != 0:
            raise TimeError((err or out).decode(errors="replace").strip() or f"{cmd[0]} failed")
        return out.decode(errors="replace")

    async def status(self) -> dict:
        tz = self.timezone()
        now = datetime.now(timezone.utc).astimezone(ZoneInfo(tz))
        st = {
            "timezone": tz,
            "ntp_servers": self.ntp_servers(),
            "now": now.isoformat(timespec="seconds"),
            "synced": None,
            "server": None,
            "fake": self.fake,
        }
        if self.fake:
            st["synced"] = True
            st["server"] = self.ntp_servers()[0]
            return st
        try:
            props = _kv(await self._run("timedatectl", "show", privileged=False))
            st["synced"] = props.get("NTPSynchronized") == "yes"
            st["system_timezone"] = props.get("Timezone")
        except Exception as e:
            st["error"] = str(e)
        try:
            sync = _kv(await self._run("timedatectl", "show-timesync", privileged=False))
            name, addr = sync.get("ServerName"), sync.get("ServerAddress")
            st["server"] = f"{name} ({addr})" if name and addr and name != addr else (name or addr)
        except Exception:
            pass
        return st

    async def set_ntp(self, servers: str | list[str]) -> list[str]:
        servers = parse_servers(servers)
        if not self.fake:
            await self._run("set-ntp", *servers)
        self.db.set_setting("ntp_servers", servers)
        return servers

    async def set_timezone(self, tz: str) -> str:
        if tz not in available_timezones():
            raise TimeError("unknown time zone")
        if not self.fake:
            await self._run("set-timezone", tz)
        self.db.set_setting("timezone", tz)
        return tz

    async def wait_synced(self, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while True:
            st = await self.status()
            if st.get("synced") or st.get("synced") is None and "error" in st:
                return bool(st.get("synced"))
            if time.monotonic() >= deadline:
                log.warning("clock not NTP-synced after %.0fs; running schedules with the RTC time", timeout)
                return False
            await asyncio.sleep(5)


def _kv(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out

