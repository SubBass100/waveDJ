from __future__ import annotations

import asyncio
import os
import shutil
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ..auth import require_auth
from ..library import LibraryError
from . import get_ctx

router = APIRouter(dependencies=[Depends(require_auth)])
Kind = Literal["music", "announcement"]

MEDIA_TYPES = {
    ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac", ".ogg": "audio/ogg", ".oga": "audio/ogg",
    ".opus": "audio/ogg", ".flac": "audio/flac", ".wav": "audio/wav",
}


class FolderIn(BaseModel):
    path: str


@router.get("/api/library/{kind}/folders")
async def folders(kind: Kind, request: Request):
    return await asyncio.to_thread(get_ctx(request).library.folders, kind)


@router.post("/api/library/{kind}/folders")
async def create_folder(kind: Kind, body: FolderIn, request: Request):
    lib = get_ctx(request).library
    path = lib.create_folder(kind, body.path)
    get_ctx(request).hub.send({"type": "library", "kinds": [kind]})
    return {"path": path}


@router.delete("/api/library/{kind}/folders")
async def delete_folder(kind: Kind, path: str, request: Request, force: bool = False):
    await get_ctx(request).library.delete_folder(kind, path, force)
    get_ctx(request).hub.send({"type": "library", "kinds": [kind]})
    return {"ok": True}


@router.get("/api/library/{kind}/tracks")
async def tracks(kind: Kind, request: Request, folder: str | None = None, q: str | None = None,
                 recursive: bool = False):
    return get_ctx(request).library.tracks(kind, folder, q, recursive)


@router.post("/api/library/{kind}/upload")
async def upload(kind: Kind, request: Request, files: list[UploadFile], folder: str = ""):
    ctx = get_ctx(request)
    lib = ctx.library
    saved, errors = [], []
    for f in files:
        try:
            dest = lib.unique_dest(kind, folder, f.filename or "upload.mp3")
        except LibraryError as e:
            errors.append({"file": f.filename, "error": str(e)})
            continue
        except OSError as e:
            errors.append({"file": f.filename, "error": f"cannot write to the media folder: {e.strerror or e}"})
            continue
        # Write to a hidden temp name first so the scanner never sees half a file.
        tmp = dest.with_name(f".{dest.name}.part")
        try:
            await asyncio.to_thread(_copy, f, tmp)
            os.replace(tmp, dest)
            saved.append(dest.name)
        except OSError as e:
            errors.append({"file": f.filename, "error": f"could not save: {e.strerror or e}"})
            if tmp.exists():
                tmp.unlink()
    if saved:
        await lib.scan({kind})
    return {"saved": saved, "errors": errors}


def _copy(f: UploadFile, dest) -> None:
    f.file.seek(0)
    with open(dest, "wb") as out:
        shutil.copyfileobj(f.file, out, length=1024 * 1024)


@router.post("/api/library/rescan")
async def rescan(request: Request):
    changed = await get_ctx(request).library.scan()
    return {"changed": sorted(changed)}


@router.delete("/api/tracks/{track_id}")
async def delete_track(track_id: int, request: Request):
    await get_ctx(request).library.delete_track(track_id)
    return {"ok": True}


@router.get("/api/tracks/{track_id}/file")
async def track_file(track_id: int, request: Request):
    p = get_ctx(request).library.track_path(track_id)
    if p is None or not p.is_file():
        raise HTTPException(404, "file not found")
    return FileResponse(p, media_type=MEDIA_TYPES.get(p.suffix.lower(), "application/octet-stream"),
                        headers={"Cache-Control": "private, max-age=3600"})
