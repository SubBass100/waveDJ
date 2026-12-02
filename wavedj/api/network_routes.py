from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from ..auth import require_auth
from . import get_ctx

router = APIRouter(dependencies=[Depends(require_auth)])


class IpIn(BaseModel):
    iface: str
    method: Literal["dhcp", "static"]
    address: str = ""
    prefix: str = "24"
    gateway: str = ""
    dns: str = ""


class WifiIn(BaseModel):
    ssid: str
    password: str = ""
    hidden: bool = False


class ForgetIn(BaseModel):
    ssid: str


@router.get("/api/network")
async def network_status(request: Request):
    return await get_ctx(request).network.status()


@router.post("/api/network/ip")
async def network_ip(body: IpIn, request: Request):
    return await get_ctx(request).network.set_ip(body.iface, body.method, body.address, body.prefix,
                                                 body.gateway, body.dns)


@router.post("/api/network/confirm")
async def network_confirm(request: Request):
    await get_ctx(request).network.confirm()
    return {"ok": True}


@router.get("/api/network/wifi/scan")
async def wifi_scan(request: Request):
    return await get_ctx(request).network.wifi_scan()


@router.post("/api/network/wifi/connect")
async def wifi_connect(body: WifiIn, request: Request):
    await get_ctx(request).network.wifi_connect(body.ssid, body.password, body.hidden)
    return await get_ctx(request).network.status()


@router.post("/api/network/wifi/forget")
async def wifi_forget(body: ForgetIn, request: Request):
    await get_ctx(request).network.wifi_forget(body.ssid)
    return {"ok": True}
