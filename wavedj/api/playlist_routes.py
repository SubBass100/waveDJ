from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from ..auth import require_auth
from . import get_ctx

router = APIRouter(dependencies=[Depends(require_auth)])


class PlaylistIn(BaseModel):
    name: str
    kind: Literal["music", "announcement"]
    type: Literal["manual", "auto"] = "manual"
    auto_folder: str | None = None
    shuffle: bool = False
    repeat: bool = True


class PlaylistUpdate(BaseModel):
    name: str | None = None
    auto_folder: str | None = None
    shuffle: bool | None = None
    repeat: bool | None = None


class ItemsIn(BaseModel):
    track_ids: list[int]


class RuleIn(BaseModel):
    enabled: bool | None = None
    every_n: int | None = Field(default=None, ge=1, le=1000)
    in_a_row: int | None = Field(default=None, ge=1, le=50)


class SetIn(BaseModel):
    name: str
    music_playlist_id: int | None = None
    announcement_playlist_id: int | None = None


class ActivateIn(BaseModel):
    immediate: bool = True


async def _changed(request: Request) -> None:
    ctx = get_ctx(request)
    await ctx.engine.refresh()
    ctx.hub.send({"type": "playlists"})


# --- playlists ---------------------------------------------------------------
@router.get("/api/playlists")
async def list_playlists(request: Request, kind: Literal["music", "announcement"] | None = None):
    return get_ctx(request).store.playlists(kind)


@router.post("/api/playlists")
async def create_playlist(body: PlaylistIn, request: Request):
    store = get_ctx(request).store
    pid = store.create_playlist(body.name, body.kind, body.type, body.auto_folder, body.shuffle, body.repeat)
    get_ctx(request).hub.send({"type": "playlists"})
    return store.playlist(pid)


@router.get("/api/playlists/{pid}")
async def get_playlist(pid: int, request: Request):
    store = get_ctx(request).store
    pl = store.playlist(pid)
    if not pl:
        raise HTTPException(404, "playlist not found")
    return {**pl, "tracks": store.playlist_tracks(pid)}


@router.put("/api/playlists/{pid}")
async def update_playlist(pid: int, body: PlaylistUpdate, request: Request):
    store = get_ctx(request).store
    store.update_playlist(pid, **body.model_dump())
    await _changed(request)
    return store.playlist(pid)


@router.delete("/api/playlists/{pid}")
async def delete_playlist(pid: int, request: Request):
    get_ctx(request).store.delete_playlist(pid)
    await _changed(request)
    return {"ok": True}


@router.put("/api/playlists/{pid}/items")
async def set_items(pid: int, body: ItemsIn, request: Request):
    get_ctx(request).store.set_items(pid, body.track_ids)
    await _changed(request)
    return {"ok": True}


@router.post("/api/playlists/{pid}/items")
async def add_items(pid: int, body: ItemsIn, request: Request):
    get_ctx(request).store.add_items(pid, body.track_ids)
    await _changed(request)
    return {"ok": True}


@router.put("/api/playlists/{pid}/rule")
async def set_rule(pid: int, body: RuleIn, request: Request):
    rule = get_ctx(request).store.set_rule(pid, body.enabled, body.every_n, body.in_a_row)
    await _changed(request)
    return rule


# --- sets ----------------------------------------------------------------------
@router.get("/api/sets")
async def list_sets(request: Request):
    return get_ctx(request).store.sets()


@router.post("/api/sets")
async def create_set(body: SetIn, request: Request):
    store = get_ctx(request).store
    sid = store.create_set(body.name, body.music_playlist_id, body.announcement_playlist_id)
    await get_ctx(request).engine.refresh()
    get_ctx(request).hub.send({"type": "sets"})
    return store.set(sid)


@router.put("/api/sets/{sid}")
async def update_set(sid: int, body: SetIn, request: Request):
    store = get_ctx(request).store
    store.update_set(sid, body.name, body.music_playlist_id, body.announcement_playlist_id)
    await _changed(request)
    get_ctx(request).hub.send({"type": "sets"})
    return store.set(sid)


@router.delete("/api/sets/{sid}")
async def delete_set(sid: int, request: Request):
    get_ctx(request).store.delete_set(sid)
    await _changed(request)
    get_ctx(request).hub.send({"type": "sets"})
    return {"ok": True}


@router.post("/api/sets/{sid}/activate")
async def activate_set(sid: int, request: Request, body: ActivateIn | None = None):
    e = get_ctx(request).engine
    await e.activate_set(sid, immediate=body.immediate if body else True)
    return e.snapshot()
