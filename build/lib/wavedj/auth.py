"""Single admin password, stored as an scrypt hash. Sessions are signed cookies."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import os
import secrets
from pathlib import Path

from fastapi import HTTPException, Request, WebSocket

from .db import DB

N, R, P = 2**14, 8, 1


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=N, r=R, p=P, dklen=32)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def verify_password(password: str, stored: str | None) -> bool:
    if not stored:
        return False
    try:
        algo, salt_b64, dk_b64 = stored.split("$")
        if algo != "scrypt":
            return False
        salt, expected = base64.b64decode(salt_b64), base64.b64decode(dk_b64)
    except ValueError:
        return False
    dk = hashlib.scrypt(password.encode(), salt=salt, n=N, r=R, p=P, dklen=len(expected))
    return hmac.compare_digest(dk, expected)


def has_password(db: DB) -> bool:
    return bool(db.get_setting("password_hash"))


def set_password(db: DB, password: str) -> None:
    if len(password) < 4:
        raise ValueError("password must be at least 4 characters")
    db.set_setting("password_hash", hash_password(password))
    # Rotating the session epoch logs out every other browser.
    db.set_setting("session_epoch", secrets.token_hex(8))


async def check_password(db: DB, password: str) -> bool:
    ok = await asyncio.to_thread(verify_password, password, db.get_setting("password_hash"))
    if not ok:
        await asyncio.sleep(1.0)  # slow down guessing
    return ok


def secret_key(data_dir: Path) -> str:
    p = data_dir / "secret.key"
    if p.exists():
        return p.read_text().strip()
    key = secrets.token_urlsafe(48)
    p.write_text(key)
    os.chmod(p, 0o600)
    return key


def is_authenticated(conn: Request | WebSocket) -> bool:
    db: DB = conn.app.state.ctx.db
    sess = conn.session
    return bool(sess.get("auth")) and sess.get("epoch") == db.get_setting("session_epoch")


def require_auth(request: Request) -> None:
    if not is_authenticated(request):
        raise HTTPException(status_code=401, detail="login required")
