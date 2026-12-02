"""Settings > Network: the netctl root helper (stubbed nmcli) and the API (fake backend)."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from wavedj.config import Config
from wavedj.main import create_app
from wavedj.network import NetworkError, parse_prefix, validate_static

NETCTL = Path(__file__).parent.parent / "deploy" / "netctl"


def load_netctl():
    loader = importlib.machinery.SourceFileLoader("netctl", str(NETCTL))
    spec = importlib.util.spec_from_loader("netctl", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------- helper
def test_split_terse_and_scan_parsing():
    m = load_netctl()
    assert m.split_terse(r"*:Office\:Floor2:55:WPA2:6") == ["*", "Office:Floor2", "55", "WPA2", "6"]
    scan = "\n".join([
        r" :HomeNet:40:WPA2:1",
        r" :HomeNet:71:WPA2:36",
        r" ::90:WPA2:11",  # hidden network: no SSID
        r"*:Office\:Floor2:55:WPA2:6",
        r" :Cafe Guest:82:--:11",
    ])
    nets = m.parse_scan(scan, saved={"HomeNet"})
    assert [n["ssid"] for n in nets] == ["Office:Floor2", "Cafe Guest", "HomeNet"]  # connected first
    home = next(n for n in nets if n["ssid"] == "HomeNet")
    assert home["signal"] == 71 and home["saved"] and home["security"] == "WPA2"
    assert next(n for n in nets if n["ssid"] == "Cafe Guest")["security"] == ""


@pytest.mark.parametrize("args,stdin", [
    (["set-static", "eth0", "192.168.1.50/24", "10.0.0.1"], ""),        # gateway outside subnet
    (["set-static", "eth0", "192.168.1.50/33", "192.168.1.1"], ""),     # bad prefix
    (["set-static", "eth0", "192.168.1.0/24", "192.168.1.1"], ""),      # network address
    (["set-static", "eth0", "192.168.1.50/24", "192.168.1.50"], ""),    # gateway = itself
    (["set-static", "eth0", "192.168.1.50/24", "192.168.1.1", "1.1.1.1", "8.8.8.8", "9.9.9.9", "1.0.0.1"], ""),
    (["set-static", "eth0;reboot", "192.168.1.50/24", "192.168.1.1"], ""),
    (["set-static", "eth0", "192.168.1.50/24", "192.168.1.1", "--seconds=2"], ""),
    (["set-static", "eth0", "192.168.1.50/24", "192.168.1.1", "--bogus"], ""),
    (["set-dhcp", "../etc"], ""),
    (["wifi-connect", "Home"], "short\n"),                                # WPA password too short
    (["wifi-connect", "x" * 33], "password123\n"),                       # SSID too long
    (["wifi-connect", "bad\tssid"], "password123\n"),
    (["frobnicate"], ""),
])
def test_netctl_rejects_bad_input(args, stdin):
    r = subprocess.run([sys.executable, str(NETCTL), *args], input=stdin, capture_output=True, text=True)
    assert r.returncode == 2, (r.stdout, r.stderr)


class Nmcli:
    """Records commands; answers the few queries netctl makes."""

    def __init__(self):
        self.calls = []

    def __call__(self, *cmd, input=None, check=True):
        self.calls.append(cmd)
        if cmd[:4] == ("nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION"):
            return "eth0:ethernet:connected:Wired connection 1\nwlan0:wifi:disconnected:\nlo:loopback:unmanaged:\n"
        return ""


def test_netctl_static_schedules_revert_before_applying(tmp_path, monkeypatch):
    m = load_netctl()
    rec = Nmcli()
    monkeypatch.setattr(m, "run", rec)
    monkeypatch.setattr(m, "PENDING_DIR", str(tmp_path))
    monkeypatch.setattr(m, "PENDING", str(tmp_path / "pending.json"))
    cidr, gw, dns = m.validate_static("192.168.1.60/24", "192.168.1.1", ["1.1.1.1"])
    m.set_static("eth0", cidr, gw, dns, 30)
    names = [c[:3] for c in rec.calls]
    revert_at = next(i for i, c in enumerate(rec.calls) if c[0] == "systemd-run")
    modify_at = next(i for i, c in enumerate(rec.calls) if c[:3] == ("nmcli", "con", "modify"))
    assert revert_at < modify_at, names  # the safety net is armed first
    assert "--on-active=30" in rec.calls[revert_at] and rec.calls[revert_at][-2:] == ("revert", "eth0")
    assert rec.calls[modify_at] == ("nmcli", "con", "modify", "Wired connection 1", "ipv4.method", "manual",
                                    "ipv4.addresses", "192.168.1.60/24", "ipv4.gateway", "192.168.1.1",
                                    "ipv4.dns", "1.1.1.1", "ipv4.ignore-auto-dns", "yes")
    p = m.pending()
    assert p["iface"] == "eth0" and 28 <= p["remaining"] <= 30
    rec.calls.clear()
    m.confirm()
    assert ("systemctl", "stop", "wavedj-net-revert.timer") in rec.calls
    assert m.pending() is None
    # revert = back to DHCP
    rec.calls.clear()
    m.revert("eth0")
    assert ("nmcli", "con", "modify", "Wired connection 1", "ipv4.method", "auto", "ipv4.addresses", "",
            "ipv4.gateway", "", "ipv4.dns", "", "ipv4.ignore-auto-dns", "no") in rec.calls


def test_netctl_wifi_keyfile_keeps_password_out_of_argv(tmp_path, monkeypatch):
    m = load_netctl()
    rec = Nmcli()
    monkeypatch.setattr(m, "run", rec)
    monkeypatch.setattr(m, "NM_CONN_DIR", str(tmp_path))
    m.wifi_connect("Café; Net", False, "s3cret pass\\word")
    files = list(tmp_path.glob("*.nmconnection"))
    assert len(files) == 1 and oct(files[0].stat().st_mode)[-3:] == "600"
    text = files[0].read_text()
    assert "key-mgmt=wpa-psk" in text and "psk=s3cret pass\\\\word" in text
    # non-plain SSID is written as a byte list so any name works
    assert "ssid=" + "".join(f"{b};" for b in "Café; Net".encode()) in text
    assert not any("s3cret" in " ".join(c) for c in rec.calls)
    assert ("nmcli", "--wait", "45", "con", "up", "id", m.conn_id("Café; Net"), "ifname", "wlan0") in rec.calls
    # open network: no security section
    m.wifi_connect("CafeGuest", False, "")
    assert "wifi-security" not in (tmp_path / (m.conn_id("CafeGuest") + ".nmconnection")).read_text()


# ------------------------------------------------------------- app side
def test_validate_static_app_side():
    assert parse_prefix("255.255.255.0") == 24 and parse_prefix("/16") == 16
    assert validate_static("192.168.1.60", "24", "192.168.1.1", "1.1.1.1, 8.8.8.8") == \
        ("192.168.1.60/24", "192.168.1.1", ["1.1.1.1", "8.8.8.8"])
    for bad in [("192.168.1.60", "24", "10.0.0.1", ""), ("300.1.1.1", "24", "192.168.1.1", ""),
                ("192.168.1.60", "255.0.255.0", "192.168.1.1", ""), ("192.168.1.60", "24", "192.168.1.1", "x")]:
        with pytest.raises(NetworkError):
            validate_static(*bad)


@pytest.fixture
def net_client(env, monkeypatch):
    monkeypatch.setenv("WAVEDJ_NET_CONFIRM_SECONDS", "1")
    app = create_app(Config())
    with TestClient(app) as c:
        c.post("/api/auth/setup", json={"password": "secret"})
        yield c


def eth0(c):
    return next(i for i in c.get("/api/network").json()["interfaces"] if i["name"] == "eth0")


def test_static_confirmed(net_client):
    c = net_client
    r = c.post("/api/network/ip", json={"iface": "eth0", "method": "static", "address": "192.168.1.60",
                                       "prefix": "24", "gateway": "192.168.1.1", "dns": "1.1.1.1"})
    assert r.status_code == 200 and r.json()["pending"]["address"] == "192.168.1.60/24"
    st = c.get("/api/network").json()
    assert st["pending"]["iface"] == "eth0" and eth0(c)["method"] == "static"
    assert c.post("/api/network/confirm").status_code == 200
    time.sleep(1.3)
    assert eth0(c)["method"] == "static" and c.get("/api/network").json()["pending"] is None
    assert c.post("/api/network/confirm").status_code == 400  # nothing pending


def test_static_not_confirmed_reverts_to_dhcp(net_client):
    c = net_client
    c.post("/api/network/ip", json={"iface": "eth0", "method": "static", "address": "192.168.1.60",
                                   "prefix": "24", "gateway": "192.168.1.1"})
    time.sleep(1.5)
    st = c.get("/api/network").json()
    assert st["pending"] is None and eth0(c)["method"] == "dhcp" and eth0(c)["address"] == "192.168.1.50/24"


def test_bad_static_rejected(net_client):
    r = net_client.post("/api/network/ip", json={"iface": "eth0", "method": "static", "address": "192.168.1.60",
                                                 "prefix": "24", "gateway": "10.0.0.1"})
    assert r.status_code == 400 and "gateway" in r.json()["detail"]


def test_wifi_scan_connect_forget(net_client):
    c = net_client
    nets = c.get("/api/network/wifi/scan").json()
    assert {"Cafe Guest", "HomeNet", "Office:Floor2"} <= {n["ssid"] for n in nets}
    assert c.post("/api/network/wifi/connect", json={"ssid": "HomeNet", "password": "wrong-password"}).status_code == 400
    assert c.post("/api/network/wifi/connect", json={"ssid": "HomeNet", "password": "short"}).status_code == 400
    st = c.post("/api/network/wifi/connect", json={"ssid": "HomeNet", "password": "correct-horse"}).json()
    w = next(i for i in st["interfaces"] if i["type"] == "wifi")
    assert w["ssid"] == "HomeNet" and w["address"]
    nets = c.get("/api/network/wifi/scan").json()
    assert nets[0]["ssid"] == "HomeNet" and nets[0]["in_use"] and nets[0]["saved"]
    assert c.post("/api/network/wifi/forget", json={"ssid": "HomeNet"}).status_code == 200
    assert c.post("/api/network/wifi/forget", json={"ssid": "HomeNet"}).status_code == 400
