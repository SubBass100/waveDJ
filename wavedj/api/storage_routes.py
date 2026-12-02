from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from ..auth import require_auth
from . import get_ctx

router = APIRouter(dependencies=[Depends(require_auth)])


class UsbIn(BaseModel):
    device: str
    format: bool = False  # erase the whole drive
    filesystem: str = "exfat"  # used when format is true
    copy_files: bool = Field(default=True, alias="copy")
    model_config = ConfigDict(populate_by_name=True)


class SmbIn(BaseModel):
    share: str
    username: str
    password: str = ""
    copy_files: bool = Field(default=True, alias="copy")
    model_config = ConfigDict(populate_by_name=True)


class InternalIn(BaseModel):
    copy_files: bool = Field(default=False, alias="copy")
    model_config = ConfigDict(populate_by_name=True)


@router.get("/api/storage")
async def storage_status(request: Request):
    return await get_ctx(request).storage.status()


@router.get("/api/storage/usb")
async def usb_drives(request: Request):
    return await get_ctx(request).storage.list_usb()


@router.post("/api/storage/usb")
async def use_usb(body: UsbIn, request: Request):
    get_ctx(request).storage.use_usb(body.device, body.filesystem if body.format else None, body.copy_files)
    return {"started": True}


@router.post("/api/storage/smb")
async def use_smb(body: SmbIn, request: Request):
    get_ctx(request).storage.use_smb(body.share, body.username, body.password, body.copy_files)
    return {"started": True}


@router.post("/api/storage/internal")
async def use_internal(body: InternalIn, request: Request):
    get_ctx(request).storage.use_internal(body.copy_files)
    return {"started": True}
