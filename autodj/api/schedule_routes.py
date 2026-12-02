from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from ..auth import require_auth
from ..scheduler import Rule
from . import get_ctx

router = APIRouter(dependencies=[Depends(require_auth)])


@router.get("/api/schedules")
async def list_schedules(request: Request):
    return get_ctx(request).scheduler.rows()


@router.post("/api/schedules")
async def create_schedule(body: dict, request: Request):
    s = get_ctx(request).scheduler
    rid = s.create(body)
    return {"id": rid}


@router.put("/api/schedules/{rid}")
async def update_schedule(rid: int, body: dict, request: Request):
    get_ctx(request).scheduler.update(rid, body)
    return {"ok": True}


@router.delete("/api/schedules/{rid}")
async def delete_schedule(rid: int, request: Request):
    get_ctx(request).scheduler.delete(rid)
    return {"ok": True}


@router.get("/api/schedules/upcoming")
async def upcoming(request: Request, days: int = 7):
    return get_ctx(request).scheduler.upcoming(max(1, min(days, 31)))


@router.post("/api/schedules/{rid}/run-now")
async def run_now(rid: int, request: Request):
    ctx = get_ctx(request)
    row = ctx.db.one("SELECT * FROM schedules WHERE id=?", (rid,))
    if not row:
        raise HTTPException(404, "schedule not found")
    await ctx.scheduler.apply(Rule.from_row(row))
    return ctx.engine.snapshot()
