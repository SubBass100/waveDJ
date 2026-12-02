from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..auth import require_auth
from . import get_ctx

router = APIRouter(dependencies=[Depends(require_auth)])


class SeekIn(BaseModel):
    position: float = Field(ge=0)


class VolumeIn(BaseModel):
    volume: float = Field(ge=0, le=100)
    fade_s: float = Field(default=0, ge=0, le=600)


class SelectIn(BaseModel):
    source: Literal["music", "announcement"]
    playlist_id: int | None
    immediate: bool = False


class JumpIn(BaseModel):
    source: Literal["music", "announcement"]
    index: int = Field(ge=0)


class EnabledIn(BaseModel):
    enabled: bool


@router.get("/api/state")
async def state(request: Request):
    return get_ctx(request).engine.snapshot()


@router.post("/api/player/{action}")
async def player_action(action: Literal["play", "pause", "toggle", "stop", "next", "prev"], request: Request):
    e = get_ctx(request).engine
    await getattr(e, action)()
    return e.snapshot()


@router.post("/api/player-seek")
async def seek(body: SeekIn, request: Request):
    e = get_ctx(request).engine
    await e.seek(body.position)
    return {"ok": True}


@router.post("/api/player-volume")
async def volume(body: VolumeIn, request: Request):
    e = get_ctx(request).engine
    await e.set_volume(body.volume, body.fade_s)
    return {"volume": e.volume}


@router.post("/api/player-select")
async def select(body: SelectIn, request: Request):
    e = get_ctx(request).engine
    await e.select_playlist(body.source, body.playlist_id, body.immediate)
    return e.snapshot()


@router.post("/api/player-jump")
async def jump(body: JumpIn, request: Request):
    e = get_ctx(request).engine
    await e.jump(body.source, body.index)
    return e.snapshot()


@router.post("/api/announce/{action}")
async def announce(action: Literal["play-now", "next", "prev"], request: Request):
    e = get_ctx(request).engine
    if action == "play-now":
        await e.ann_play_now()
    elif action == "next":
        await e.ann_next()
    else:
        await e.ann_prev()
    return e.snapshot()


@router.post("/api/announce-enabled")
async def announce_enabled(body: EnabledIn, request: Request):
    e = get_ctx(request).engine
    await e.set_announcements_enabled(body.enabled)
    return e.snapshot()


@router.get("/stream/live.mp3")
async def live(request: Request):
    hub = get_ctx(request).stream
    return StreamingResponse(
        hub.subscribe(), media_type="audio/mpeg",
        headers={"Cache-Control": "no-cache, no-store", "X-Accel-Buffering": "no"},
    )
