"""Settings > Network: DHCP / static IPv4 (with automatic rollback) and Wi-Fi.

Real changes go through the root helper deploy/netctl (NetworkManager). A
static address must be confirmed within N seconds (default 30) or the helper's
own systemd timer switches the interface back to DHCP, even if waveDJ is not
running. WAVEDJ_NETCTL=fake simulates everything for development and tests.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import time
from typing import TYPE_CHECKING, Any

from .config import Config

if TYPE_CHECKING:
    from .hub import Hub

log = logging.getLogger("wavedj.network")


class NetworkError(ValueError):
    pass


def parse_prefix(value: str | int) -> int:
    """Accept 24, "/24" or a netmask like 255.255.255.0."""
    v = str(value).strip().lstrip("/")
    if v.isdigit():
        p = int(v)
    else:
        try:
            p = ipaddress.IPv4Network(f"0.0.0.0/{v}").prefixlen
        except ValueError:
            raise NetworkError("invalid prefix / netmask") from None
    if not 8 <= p <= 30:
        raise NetworkError("prefix must be between /8 and /30")
    return p


def validate_static(address: str, prefix: str | int, gateway: str, dns: list[str] | str) -> tuple[str, str, list[str]]:
    try:
        iface = ipaddress.IPv4Interface(f"{address.strip()}/{parse_prefix(prefix)}")
    except ValueError:
        raise NetworkError("invalid IP address") from None
    if iface.ip in (iface.network.network_address, iface.network.broadcast_address):
        raise NetworkError("that address is the network or broadcast address")
    try:
        gw = ipaddress.IPv4Address(gateway.strip())
    except ValueError:
        raise NetworkError("invalid gateway") from None
    if gw not in iface.network or gw == iface.ip:
        raise NetworkError("the gateway must be another address in the same network")
    if isinstance(dns, str):
        dns = [d for d in dns.replace(",", " ").split() if d]
    if len(dns) > 3:
        raise NetworkError("at most 3 DNS servers")
    servers = []
    for d in dns:
        try:
            servers.append(str(ipaddress.IPv4Address(d)))
        except ValueError:
            raise NetworkError(f"invalid DNS server: {d}") from None
    return str(iface), str(gw), servers


class FakeNet:
    """Simulated NetworkManager for development and tests."""

    def __init__(self, seconds: float):
        self.seconds = seconds
        self.dhcp = {"address": "192.168.1.50/24", "gateway": "192.168.1.1", "dns": ["192.168.1.1"]}
        self.ifaces = [
            {"name": "eth0", "type": "ethernet", "state": "connected", "connection": "Wired connection 1",
             "method": "dhcp", **self.dhcp},
            {"name": "wlan0", "type": "wifi", "state": "disconnected", "connection": None, "method": None,
             "address": None, "gateway": None, "dns": [], "ssid": None, "signal": None},
        ]
        self.saved: set[str] = set()
        self.pending: dict | None = None
        self._timer: asyncio.Task | None = None

    def _iface(self, name: str) -> dict:
        for i in self.ifaces:
            if i["name"] == name:
                return i
        raise NetworkError("no such network interface")

    def status(self) -> dict:
        p = None
        if self.pending:
            p = {**self.pending, "remaining": max(0, round(self.pending["deadline"] - time.time()))}
        return {"managed": True, "message": None, "interfaces": json.loads(json.dumps(self.ifaces)),
                "pending": p, "has_wifi": True}

    def set_dhcp(self, name: str) -> None:
        i = self._iface(name)
        self._cancel()
        i.update(method="dhcp", **(self.dhcp if i["type"] == "ethernet" else
                                   {"address": "192.168.1.77/24", "gateway": "192.168.1.1", "dns": ["192.168.1.1"]}))

    def set_static(self, name: str, cidr: str, gw: str, dns: list[str]) -> None:
        i = self._iface(name)
        self._cancel()
        i.update(method="static", address=cidr, gateway=gw, dns=dns)
        self.pending = {"iface": name, "address": cidr, "deadline": time.time() + self.seconds,
                        "seconds": self.seconds}
        self._timer = asyncio.get_running_loop().create_task(self._revert_later(name))

    async def _revert_later(self, name: str) -> None:
        await asyncio.sleep(self.seconds)
        self.pending = None
        self._timer = None
        self.set_dhcp(name)

    def _cancel(self) -> None:
        if self._timer and not self._timer.done():
            self._timer.cancel()
        self._timer = None
        self.pending = None

    def confirm(self) -> None:
        if not self.pending:
            raise NetworkError("nothing to confirm")
        self._cancel()

    def scan(self) -> list[dict]:
        nets = [("Cafe Guest", 82, ""), ("HomeNet", 71, "WPA2"), ("Neighbour 5G", 40, "WPA2 WPA3"),
                ("Office:Floor2", 55, "WPA2")]
        cur = self._iface("wlan0").get("ssid")
        return [{"ssid": s, "signal": sig, "security": sec, "channel": "6", "in_use": s == cur,
                 "saved": s in self.saved} for s, sig, sec in sorted(nets, key=lambda n: (n[0] != cur, -n[1]))]

    def connect(self, ssid: str, password: str, hidden: bool) -> None:
        if password == "wrong-password":
            raise NetworkError("could not connect - check the Wi-Fi password")
        w = self._iface("wlan0")
        w.update(state="connected", connection=f"wavedj-wifi-{ssid}", method="dhcp", ssid=ssid, signal=70,
                 address="192.168.1.77/24", gateway="192.168.1.1", dns=["192.168.1.1"])
        self.saved.add(ssid)

    def forget(self, ssid: str) -> None:
        if ssid not in self.saved:
            raise NetworkError("that network is not saved")
        self.saved.discard(ssid)
        w = self._iface("wlan0")
        if w.get("ssid") == ssid:
            w.update(state="disconnected", connection=None, method=None, ssid=None, signal=None, address=None,
                     gateway=None, dns=[])


class NetworkSettings:
    def __init__(self, cfg: Config, hub: "Hub"):
        self.cfg = cfg
        self.hub = hub
        self.fake = cfg.netctl == ["fake"]
        self.seconds = cfg.net_confirm_seconds
        self.sim = FakeNet(self.seconds) if self.fake else None
        self._bg: set[asyncio.Task] = set()

    async def _helper(self, *args: str, stdin: str | None = None, timeout: float = 60) -> str:
        try:
            proc = await asyncio.create_subprocess_exec(
                *self.cfg.netctl, *args, stdin=asyncio.subprocess.PIPE if stdin is not None else None,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        except FileNotFoundError:
            raise NetworkError("the network helper is not installed - run: sudo ./deploy/install.sh --update") from None
        out, err = await asyncio.wait_for(proc.communicate(stdin.encode() if stdin is not None else None), timeout)
        if proc.returncode != 0:
            raise NetworkError((err or out).decode(errors="replace").strip() or "network change failed")
        return out.decode(errors="replace")

    def _changed(self) -> None:
        self.hub.send({"type": "network"})

    async def status(self) -> dict[str, Any]:
        if self.sim:
            return self.sim.status()
        try:
            return json.loads(await self._helper("status", timeout=20))
        except NetworkError as e:
            return {"managed": False, "message": str(e), "interfaces": [], "pending": None, "has_wifi": False}

    async def set_ip(self, iface: str, method: str, address: str = "", prefix: str | int = "",
                     gateway: str = "", dns: list[str] | str = "") -> dict:
        if method not in ("dhcp", "static"):
            raise NetworkError("method must be dhcp or static")
        if method == "dhcp":
            if self.sim:
                self.sim.set_dhcp(iface)
            else:
                self._later(self._helper("set-dhcp", iface))
            self._changed()
            return {"pending": None}
        cidr, gw, servers = validate_static(address, prefix, gateway, dns)
        if self.sim:
            self.sim.set_static(iface, cidr, gw, servers)
        else:
            # Apply in the background: the address may change under this very request.
            self._later(self._helper("set-static", iface, cidr, gw, *servers, f"--seconds={int(self.seconds)}"))
        self._changed()
        return {"pending": {"iface": iface, "address": cidr, "remaining": int(self.seconds),
                            "seconds": int(self.seconds)}}

    def _later(self, coro) -> None:
        async def runner():
            await asyncio.sleep(0.5)
            try:
                await coro
            except Exception as e:
                log.warning("network change failed: %s", e)
                self.hub.send({"type": "network", "error": str(e)})
                return
            self._changed()

        t = asyncio.create_task(runner())
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)

    async def confirm(self) -> None:
        if self.sim:
            self.sim.confirm()
        else:
            await self._helper("confirm")
        self._changed()

    async def wifi_scan(self) -> list[dict]:
        if self.sim:
            return self.sim.scan()
        return json.loads(await self._helper("wifi-scan", timeout=45))

    async def wifi_connect(self, ssid: str, password: str, hidden: bool) -> None:
        if not ssid or len(ssid.encode()) > 32 or any(ord(c) < 32 for c in ssid):
            raise NetworkError("invalid network name")
        if password and not 8 <= len(password) <= 63:
            raise NetworkError("the Wi-Fi password must be 8-63 characters")
        if "\n" in password or "\r" in password:
            raise NetworkError("invalid password")
        if self.sim:
            self.sim.connect(ssid, password, hidden)
        else:
            await self._helper("wifi-connect", ssid, *(["--hidden"] if hidden else []), stdin=password + "\n",
                               timeout=90)
        self._changed()

    async def wifi_forget(self, ssid: str) -> None:
        if self.sim:
            self.sim.forget(ssid)
        else:
            await self._helper("wifi-forget", ssid)
        self._changed()
