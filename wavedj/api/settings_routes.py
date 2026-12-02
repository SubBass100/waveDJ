from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from .. import __version__, auth
from ..auth import require_auth
from . import get_ctx

router = APIRouter(dependencies=[Depends(require_auth)])


THEMES = ("blue", "red", "cyan", "green", "yellow", "purple")
DEFAULT_THEME = "blue"


def current_theme(db) -> str:
    t = db.get_setting("theme", DEFAULT_THEME)
    return t if t in THEMES else DEFAULT_THEME


class SettingsIn(BaseModel):
    crossfade: float | None = Field(default=None, ge=0, le=15)
    theme: str | None = None


class PasswordChange(BaseModel):
    current: str
    new: str


class TimeIn(BaseModel):
    timezone: str | None = None
    ntp_servers: str | list[str] | None = None


@router.get("/api/settings")
async def get_settings(request: Request):
    ctx = get_ctx(request)
    return {
        "crossfade": ctx.engine.crossfade,
        "theme": current_theme(ctx.db),
        "themes": list(THEMES),
        "volume": ctx.engine.volume,
        "storage": ctx.library.storage(),
        "media_dir": str(ctx.cfg.media_dir),
        "listen_error": ctx.stream.last_error,
        "version": __version__,
    }


@router.put("/api/settings")
async def put_settings(body: SettingsIn, request: Request):
    ctx = get_ctx(request)
    if body.theme is not None:
        if body.theme not in THEMES:
            raise HTTPException(400, "unknown theme")
        ctx.db.set_setting("theme", body.theme)
        ctx.hub.send({"type": "theme", "theme": body.theme})
    if body.crossfade is not None:
        ctx.engine.set_crossfade(body.crossfade)
    return await get_settings(request)


@router.post("/api/settings/password")
async def change_password(body: PasswordChange, request: Request):
    db = get_ctx(request).db
    if not await auth.check_password(db, body.current):
        raise HTTPException(401, "current password is wrong")
    try:
        auth.set_password(db, body.new)
    except ValueError as e:
        raise HTTPException(400, str(e))
    request.session.update({"auth": True, "epoch": db.get_setting("session_epoch")})
    return {"ok": True}


@router.get("/api/settings/time")
async def get_time(request: Request):
    t = get_ctx(request).time
    return {**(await t.status()), "timezones": t.timezones()}


@router.put("/api/settings/time")
async def put_time(body: TimeIn, request: Request):
    ctx = get_ctx(request)
    if body.timezone:
        await ctx.time.set_timezone(body.timezone)
    if body.ntp_servers is not None:
        await ctx.time.set_ntp(body.ntp_servers)
    ctx.scheduler.changed()
    return await ctx.time.status()
