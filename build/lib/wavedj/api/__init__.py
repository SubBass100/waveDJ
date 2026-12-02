from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import Request

if TYPE_CHECKING:
    from ..main import Context


def get_ctx(request: Request) -> "Context":
    return request.app.state.ctx
