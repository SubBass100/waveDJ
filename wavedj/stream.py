"""Listen-in: one ffmpeg process captures what the box is playing and encodes
it to MP3. Each connected browser gets its own copy of the chunks. ffmpeg
runs only while someone is listening, and stops 10 s after the last
listener leaves.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging

from .config import Config

log = logging.getLogger("wavedj.stream")

CHUNK = 4096
IDLE_STOP_SECONDS = 10.0


class StreamHub:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.listeners: set[asyncio.Queue] = set()
        self.proc: asyncio.subprocess.Process | None = None
        self._reader: asyncio.Task | None = None
        self._stopper: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self._restarting = False
        self._closed = False
        self.last_error: str | None = None

    def command(self) -> list[str]:
        return [
            self.cfg.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-nostdin",
            *self.cfg.stream_input,
            "-ac", "2", "-ar", "44100",
            "-c:a", "libmp3lame", "-b:a", self.cfg.stream_bitrate,
            "-f", "mp3", "-",
        ]

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    async def _ensure_running(self) -> None:
        async with self._lock:
            if self._stopper:
                self._stopper.cancel()
                self._stopper = None
            if self.running:
                return
            await self._spawn()

    async def _spawn(self) -> None:
        log.info("starting listen-in encoder")
        self.proc = await asyncio.create_subprocess_exec(
            *self.command(), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        self._reader = asyncio.create_task(self._pump(self.proc))

    async def restart_encoder(self) -> None:
        """Re-open the capture (e.g. the sound output changed) without
        ending the stream for people who are listening."""
        async with self._lock:
            if not self.running:
                return
            self._restarting = True
            try:
                await self._kill()
            finally:
                self._restarting = False
            if self.listeners:
                await self._spawn()

    async def _pump(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout
        try:
            while True:
                data = await proc.stdout.read(CHUNK)
                if not data:
                    break
                for q in list(self.listeners):
                    if q.full():
                        with contextlib.suppress(asyncio.QueueEmpty):
                            q.get_nowait()  # drop oldest chunk for a slow listener
                    q.put_nowait(data)
        finally:
            await proc.wait()
            if proc.returncode not in (0, None, -15) and proc.stderr:
                err = (await proc.stderr.read()).decode(errors="replace").strip()
                self.last_error = err[-500:] or f"ffmpeg exited with {proc.returncode}"
                log.warning("listen-in encoder exited: %s", self.last_error)
            if not self._restarting:
                for q in list(self.listeners):
                    with contextlib.suppress(asyncio.QueueFull):
                        q.put_nowait(b"")  # end of stream

    async def _stop_later(self) -> None:
        await asyncio.sleep(IDLE_STOP_SECONDS)
        async with self._lock:
            if not self.listeners:
                await self._kill()

    async def _kill(self) -> None:
        if self.proc and self.proc.returncode is None:
            log.info("stopping listen-in encoder")
            self.proc.terminate()
            try:
                await asyncio.wait_for(self.proc.wait(), timeout=3)
            except asyncio.TimeoutError:
                self.proc.kill()
        if self._reader:
            self._reader.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._reader
        self.proc = None
        self._reader = None

    async def subscribe(self):
        """Async generator yielding MP3 chunks for one listener."""
        q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=64)
        self.listeners.add(q)
        try:
            await self._ensure_running()
            while True:
                data = await q.get()
                if not data:
                    return
                yield data
        finally:
            self.listeners.discard(q)
            if not self.listeners and self._stopper is None and not self._closed:
                self._stopper = asyncio.create_task(self._stop_later())

    async def close(self) -> None:
        self._closed = True
        if self._stopper:
            self._stopper.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._stopper
            self._stopper = None
        async with self._lock:
            await self._kill()
