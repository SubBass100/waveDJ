"""Audio decks. Two decks alternate so the engine can crossfade.

MpvDeck   - a long-running mpv process controlled over its JSON IPC socket.
FakeDeck  - simulated playback (no audio), for tests and UI development.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("autodj.decks")

EndCallback = Callable[["BaseDeck", str], None]


class BaseDeck:
    def __init__(self, name: str):
        self.name = name
        self.on_end: EndCallback | None = None
        self.item: Any = None  # set by the engine
        self.factor = 1.0  # fade factor 0..1, owned by the engine

    async def start(self) -> None: ...
    async def close(self) -> None: ...
    async def load(self, path: str, volume: float) -> None: ...
    async def stop(self) -> None: ...
    async def set_paused(self, paused: bool) -> None: ...
    async def set_volume(self, volume: float) -> None: ...
    async def seek(self, seconds: float) -> None: ...

    async def position(self) -> tuple[float | None, float | None]:
        return None, None

    def _emit_end(self, reason: str) -> None:
        if self.on_end:
            self.on_end(self, reason)


# ---------------------------------------------------------------------------
class MpvDeck(BaseDeck):
    def __init__(self, name: str, sock: Path, mpv_bin: str = "mpv", ao: str = ""):
        super().__init__(name)
        self.sock = Path(sock)
        self.mpv_bin = mpv_bin
        self.ao = ao
        self.proc: asyncio.subprocess.Process | None = None
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._pending: dict[int, asyncio.Future] = {}
        self._req = 0
        self._tasks: list[asyncio.Task] = []
        self._closing = False
        self._ready = asyncio.Event()
        self._volume = 0.0

    async def start(self) -> None:
        self._tasks.append(asyncio.create_task(self._supervise(), name=f"mpv-{self.name}"))
        await asyncio.wait_for(self._ready.wait(), timeout=20)

    async def _spawn(self) -> None:
        with contextlib.suppress(FileNotFoundError):
            self.sock.unlink()
        args = [
            self.mpv_bin,
            "--idle=yes",
            "--no-video",
            "--no-terminal",
            "--no-config",
            "--audio-display=no",
            "--gapless-audio=no",
            "--keep-open=no",
            "--volume-max=100",
            f"--volume={self._volume:.1f}",
            "--audio-client-name=autodj",
            f"--input-ipc-server={self.sock}",
        ]
        if self.ao:
            args.append(f"--ao={self.ao}")
        self.proc = await asyncio.create_subprocess_exec(
            *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        for _ in range(100):
            if self.sock.exists():
                try:
                    self._reader, self._writer = await asyncio.open_unix_connection(str(self.sock))
                    break
                except OSError:
                    pass
            await asyncio.sleep(0.1)
        else:
            raise RuntimeError(f"mpv deck {self.name} did not open its IPC socket")

    async def _supervise(self) -> None:
        backoff = 1.0
        while not self._closing:
            try:
                await self._spawn()
                backoff = 1.0
                self._ready.set()
                stderr_task = asyncio.create_task(self._drain_stderr())
                await self._read_loop()
                stderr_task.cancel()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("mpv deck %s failed", self.name)
            self._ready.clear()
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(ConnectionError("mpv exited"))
            self._pending.clear()
            if self.proc and self.proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    self.proc.kill()
                await self.proc.wait()
            if self._closing:
                break
            if self.item is not None:
                # The deck died mid-track; tell the engine so it moves on.
                self._emit_end("error")
            log.warning("restarting mpv deck %s in %.0fs", self.name, backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30)

    async def _drain_stderr(self) -> None:
        assert self.proc and self.proc.stderr
        while True:
            line = await self.proc.stderr.readline()
            if not line:
                return
            log.info("mpv[%s]: %s", self.name, line.decode(errors="replace").rstrip())

    async def _read_loop(self) -> None:
        assert self._reader
        while True:
            line = await self._reader.readline()
            if not line:
                return
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if "request_id" in msg and msg.get("request_id") in self._pending:
                fut = self._pending.pop(msg["request_id"])
                if not fut.done():
                    if msg.get("error") == "success":
                        fut.set_result(msg.get("data"))
                    else:
                        fut.set_exception(RuntimeError(msg.get("error")))
            elif msg.get("event") == "end-file":
                reason = msg.get("reason", "")
                if reason in ("eof", "error"):
                    self._emit_end(reason)

    async def command(self, *args: Any, timeout: float = 5.0) -> Any:
        await asyncio.wait_for(self._ready.wait(), timeout=timeout)
        assert self._writer
        self._req += 1
        rid = self._req
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        self._writer.write((json.dumps({"command": list(args), "request_id": rid}) + "\n").encode())
        await self._writer.drain()
        try:
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._pending.pop(rid, None)

    async def _try(self, *args: Any) -> Any:
        try:
            return await self.command(*args)
        except Exception as e:
            log.debug("mpv[%s] %s failed: %s", self.name, args, e)
            return None

    async def load(self, path: str, volume: float) -> None:
        await self.set_volume(volume)
        await self.command("set_property", "pause", False)
        await self.command("loadfile", path, "replace")

    async def stop(self) -> None:
        self.item = None
        await self._try("stop")

    async def set_paused(self, paused: bool) -> None:
        await self._try("set_property", "pause", paused)

    async def set_volume(self, volume: float) -> None:
        self._volume = max(0.0, min(100.0, volume))
        await self._try("set_property", "volume", round(self._volume, 2))

    async def seek(self, seconds: float) -> None:
        await self._try("seek", max(0.0, seconds), "absolute")

    async def position(self) -> tuple[float | None, float | None]:
        pos = await self._try("get_property", "time-pos")
        dur = await self._try("get_property", "duration")
        return pos, dur

    async def close(self) -> None:
        self._closing = True
        if self.proc and self.proc.returncode is None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.command("quit"), timeout=1)
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        if self.proc and self.proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self.proc.kill()
        with contextlib.suppress(FileNotFoundError):
            self.sock.unlink()


# ---------------------------------------------------------------------------
class FakeDeck(BaseDeck):
    """Simulated deck. Duration comes from the supplied lookup (track metadata)."""

    def __init__(self, name: str, duration_of: Callable[[str], float | None], speed: float = 1.0):
        super().__init__(name)
        self.duration_of = duration_of
        self.speed = speed
        self.path: str | None = None
        self.duration: float | None = None
        self.volume = 0.0
        self.paused = False
        self._t0 = 0.0
        self._offset = 0.0
        self._timer: asyncio.Task | None = None
        self.loads: list[str] = []

    def _now(self) -> float:
        return time.monotonic()

    def _pos(self) -> float:
        if self.path is None:
            return 0.0
        if self.paused:
            return self._offset
        return self._offset + (self._now() - self._t0) * self.speed

    def _arm(self) -> None:
        if self._timer:
            self._timer.cancel()
            self._timer = None
        if self.path is None or self.paused or self.duration is None:
            return
        remaining = max(0.0, (self.duration - self._pos()) / self.speed)
        self._timer = asyncio.create_task(self._finish(remaining))

    async def _finish(self, delay: float) -> None:
        await asyncio.sleep(delay)
        self.path = None
        self._timer = None
        self._emit_end("eof")

    async def load(self, path: str, volume: float) -> None:
        self.loads.append(path)
        if not os.path.exists(path):
            self.path = None
            asyncio.get_running_loop().call_soon(self._emit_end, "error")
            return
        self.path = path
        self.duration = self.duration_of(path) or 5.0
        self.volume = volume
        self.paused = False
        self._offset = 0.0
        self._t0 = self._now()
        self._arm()

    async def stop(self) -> None:
        self.item = None
        self.path = None
        if self._timer:
            self._timer.cancel()
            self._timer = None

    async def set_paused(self, paused: bool) -> None:
        if paused == self.paused:
            return
        if paused:
            self._offset = self._pos()
        else:
            self._t0 = self._now()
        self.paused = paused
        self._arm()

    async def set_volume(self, volume: float) -> None:
        self.volume = volume

    async def seek(self, seconds: float) -> None:
        if self.path is None:
            return
        self._offset = max(0.0, min(seconds, self.duration or 0))
        self._t0 = self._now()
        self._arm()

    async def position(self) -> tuple[float | None, float | None]:
        if self.path is None:
            return None, None
        return min(self._pos(), self.duration or 0), self.duration

    async def close(self) -> None:
        await self.stop()
