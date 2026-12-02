"""WebSocket fan-out. Each client gets its own bounded queue so a slow
browser can never stall the playback engine."""
from __future__ import annotations

import asyncio
import json
from typing import Any


class Client:
    def __init__(self):
        self.queue: asyncio.Queue[str] = asyncio.Queue(maxsize=200)


class Hub:
    def __init__(self):
        self.clients: set[Client] = set()

    def add(self) -> Client:
        c = Client()
        self.clients.add(c)
        return c

    def remove(self, c: Client) -> None:
        self.clients.discard(c)

    def send(self, msg: dict[str, Any]) -> None:
        if not self.clients:
            return
        data = json.dumps(msg, separators=(",", ":"))
        for c in list(self.clients):
            try:
                c.queue.put_nowait(data)
            except asyncio.QueueFull:
                # Client is hopelessly behind; drop it, it will reconnect.
                self.clients.discard(c)
