from __future__ import annotations

import asyncio
import contextlib

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

from .. import auth
from . import get_ctx

router = APIRouter()


class PasswordIn(BaseModel):
    password: str


@router.get("/api/auth")
async def auth_status(request: Request):
    db = get_ctx(request).db
    from .settings_routes import current_theme

    return {"authenticated": auth.is_authenticated(request), "setup_required": not auth.has_password(db),
            "theme": current_theme(db)}


@router.post("/api/auth/setup")
async def setup(body: PasswordIn, request: Request):
    db = get_ctx(request).db
    if auth.has_password(db):
        raise HTTPException(403, "password already set")
    try:
        auth.set_password(db, body.password)
    except ValueError as e:
        raise HTTPException(400, str(e))
    request.session.update({"auth": True, "epoch": db.get_setting("session_epoch")})
    return {"ok": True}


@router.post("/api/auth/login")
async def login(body: PasswordIn, request: Request):
    db = get_ctx(request).db
    if not await auth.check_password(db, body.password):
        raise HTTPException(401, "wrong password")
    request.session.update({"auth": True, "epoch": db.get_setting("session_epoch")})
    return {"ok": True}


@router.post("/api/auth/logout")
async def logout(request: Request):
    request.session.clear()
    return {"ok": True}


@router.websocket("/ws")
async def ws(websocket: WebSocket):
    if not auth.is_authenticated(websocket):
        await websocket.close(code=4401)
        return
    ctx = websocket.app.state.ctx
    await websocket.accept()
    client = ctx.hub.add()
    await websocket.send_json({"type": "state", "state": ctx.engine.snapshot()})

    async def pump():
        while True:
            msg = await client.queue.get()
            await websocket.send_text(msg)

    sender = asyncio.create_task(pump())
    try:
        while True:
            await websocket.receive_text()  # we only listen for disconnects / pings
    except WebSocketDisconnect:
        pass
    finally:
        ctx.hub.remove(client)
        sender.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await sender
