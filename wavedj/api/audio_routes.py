from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from ..auth import require_auth
from . import get_ctx

router = APIRouter(dependencies=[Depends(require_auth)])


class OutputIn(BaseModel):
    id: str


@router.get("/api/audio")
async def audio_state(request: Request):
    return await get_ctx(request).audio.state()


@router.put("/api/audio")
async def audio_select(body: OutputIn, request: Request):
    return await get_ctx(request).audio.select(body.id)


@router.post("/api/audio/test")
async def audio_test(request: Request):
    await get_ctx(request).audio.test_sound()
    return {"ok": True}
