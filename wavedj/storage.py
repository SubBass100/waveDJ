"""Settings > Storage: switch the media folder between internal storage, a USB
drive and an SMB share.

The real work (formatting, mounting, fstab) is done by the root helper
deploy/storagectl via sudo. A switch runs as one background job: stop playback,
run the helper while streaming its progress to the browser, then rescan.
With WAVEDJ_STORAGECTL=fake everything is simulated (development and tests).
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import TYPE_CHECKING, Any

from .config import Config

if TYPE_CHECKING:
    from .engine import Engine
    from .hub import Hub
    from .library import Library

log = logging.getLogger("wavedj.storage")

FORMATS = ("exfat", "fat32", "ntfs", "ext4")
DEV_RE = re.compile(r"^/dev/[A-Za-z0-9]+$")
SHARE_RE = re.compile(r"^//[A-Za-z0-9](?:[A-Za-z0-9.\-]{0,252})(?:/[^/\x00-\x1f\"*:<>?\\|,#]+)+$")


class StorageError(ValueError):
    pass


class StorageBusy(RuntimeError):
    pass


class StorageManager:
    def __init__(self, cfg: Config, library: "Library", engine: "Engine", hub: "Hub"):
        self.cfg = cfg
        self.library = library
        self.engine = engine
        self.hub = hub
        self.fake = cfg.storagectl == ["fake"]
        self.job: dict[str, Any] | None = None
        self._task: asyncio.Task | None = None
        self._fake_state = {"type": "internal", "source": "", "detail": ""}
        self._last_push = 0.0

    # ------------------------------------------------------------- helper I/O
    async def _helper(self, *args: str, stdin: str | None = None, timeout: float = 30) -> str:
        proc = await asyncio.create_subprocess_exec(
            *self.cfg.storagectl, *args, stdin=asyncio.subprocess.PIPE if stdin is not None else None,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        out, err = await asyncio.wait_for(proc.communicate(stdin.encode() if stdin is not None else None), timeout)
        if proc.returncode != 0:
            raise StorageError((err or out).decode(errors="replace").strip() or "storage helper failed")
        return out.decode(errors="replace")

    # ------------------------------------------------------------------ queries
    def _disk_usage(self) -> dict:
        disks = self.library.storage()
        media = next((d for d in disks if d["path"] == str(self.cfg.media_dir)), None)
        return {"free": media["free"], "total": media["total"]} if media else {"free": None, "total": None}

    async def status(self) -> dict:
        if self.fake:
            st = dict(self._fake_state)
        else:
            try:
                st = json.loads(await self._helper("status"))
            except Exception as e:
                st = {"type": "unknown", "source": "", "detail": "", "error": str(e)}
        st["online"] = self.library.storage_online()
        st.update(self._disk_usage())
        st["job"] = self.job
        return st

    async def list_usb(self) -> list[dict]:
        if self.fake:
            return [
                {"path": "/dev/sdb", "type": "disk", "bytes": 62914560000, "size": "62.9 GB",
                 "model": "SanDisk Ultra", "label": "", "fstype": "", "mountpoint": "", "disk": "/dev/sdb",
                 "partitions": [{"path": "/dev/sdb1", "bytes": 62913511424, "size": "62.9 GB", "fstype": "exfat",
                                 "label": "MUSIC", "mountpoint": ""}],
                 "use_partition": "/dev/sdb1"},
                {"path": "/dev/sdc", "type": "disk", "bytes": 8053063680, "size": "8.1 GB",
                 "model": "Cruzer Blade", "label": "", "fstype": "", "mountpoint": "", "disk": "/dev/sdc",
                 "partitions": [{"path": "/dev/sdc1", "bytes": 1046478848, "size": "1.0 GB", "fstype": "iso9660",
                                 "label": "Debian 13 amd64", "mountpoint": ""},
                                {"path": "/dev/sdc2", "bytes": 4194304, "size": "4.2 MB", "fstype": "vfat",
                                 "label": "", "mountpoint": ""}],
                 "use_partition": "/dev/sdc2"},
            ]
        return json.loads(await self._helper("list-usb"))

    async def remount_if_offline(self) -> bool:
        """Periodic check: try to bring back a configured drive/share. Returns True if it came back."""
        if self.fake or self.library.storage_online() or self.busy:
            return False
        try:
            await self._helper("remount", timeout=60)
        except Exception as e:
            log.debug("remount failed: %s", e)
        if self.library.storage_online():
            log.info("media storage is back online")
            await self._after_switch()
            return True
        return False

    # ------------------------------------------------------------------ actions
    @property
    def busy(self) -> bool:
        return self._task is not None and not self._task.done()

    def use_usb(self, device: str, filesystem: str | None, copy: bool) -> None:
        """filesystem None = use the drive as it is; otherwise erase the WHOLE drive and format it."""
        if not DEV_RE.match(device or ""):
            raise StorageError("choose a USB drive")
        if filesystem is not None and filesystem not in FORMATS:
            raise StorageError("format must be one of: " + ", ".join(FORMATS))
        args = (["use-usb", device] + ([f"--format={filesystem}"] if filesystem else [])
                + (["--copy"] if copy else []))
        label = f"USB drive {device}"
        self._start(args, None, {"type": "usb", "source": device, "detail": "SanDisk Ultra 58.6G"}, label)

    def use_smb(self, share: str, username: str, password: str, copy: bool) -> None:
        share = (share or "").strip().replace("\\", "/")
        if not SHARE_RE.match(share):
            raise StorageError("the share must look like //server/share")
        if not username or any(c in username for c in "\r\n="):
            raise StorageError("enter the share's username")
        if any(c in password for c in "\r\n"):
            raise StorageError("the password cannot contain line breaks")
        args = ["use-smb", share] + (["--copy"] if copy else [])
        self._start(args, f"{username}\n{password}\n", {"type": "smb", "source": share, "detail": ""},
                    f"network share {share}")

    def use_internal(self, copy: bool) -> None:
        args = ["use-internal"] + (["--copy"] if copy else [])
        self._start(args, None, {"type": "internal", "source": "", "detail": ""}, "internal storage")

    def _start(self, args: list[str], stdin: str | None, fake_state: dict, label: str) -> None:
        if self.busy:
            raise StorageBusy("a storage change is already running")
        self.job = {"target": label, "step": "Stopping playback", "progress": None, "error": None,
                    "done": False, "started": time.time()}
        self._push(force=True)
        self._task = asyncio.create_task(self._run(args, stdin, fake_state))

    def _push(self, force: bool = False) -> None:
        now = time.monotonic()
        if force or now - self._last_push > 0.4:
            self._last_push = now
            self.hub.send({"type": "storage", "job": self.job})

    async def _run(self, args: list[str], stdin: str | None, fake_state: dict) -> None:
        job = self.job
        assert job is not None
        try:
            await self.engine.stop()
            if self.fake:
                await self._fake_run(args, fake_state)
            else:
                await self._real_run(args, stdin)
            job["step"] = "Rescanning the library"
            job["progress"] = None
            self._push(force=True)
            await self._after_switch()
            job["step"] = "Done"
        except Exception as e:
            log.warning("storage change failed: %s", e)
            job["error"] = str(e) or e.__class__.__name__
        finally:
            job["done"] = True
            self._push(force=True)
            self.engine._changed()

    async def _real_run(self, args: list[str], stdin: str | None) -> None:
        job = self.job
        proc = await asyncio.create_subprocess_exec(
            *self.cfg.storagectl, *args, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        assert proc.stdin and proc.stdout and proc.stderr
        proc.stdin.write((stdin or "").encode())
        await proc.stdin.drain()
        proc.stdin.close()
        while True:
            line = await proc.stdout.readline()
            if not line:
                break
            text = line.decode(errors="replace").strip()
            if text.startswith("STEP "):
                job["step"] = text[5:]
                job["progress"] = None
                self._push(force=True)
            elif text.startswith("PROGRESS "):
                try:
                    job["progress"] = int(text[9:])
                except ValueError:
                    pass
                self._push()
        err = (await proc.stderr.read()).decode(errors="replace").strip()
        if await proc.wait() != 0:
            raise StorageError(err or "storage change failed")

    async def _fake_run(self, args: list[str], fake_state: dict) -> None:
        job = self.job
        steps = []
        if "--format" in args:
            steps.append("Formatting the drive")
        if "--copy" in args:
            steps.append("Copying your library")
        steps.append("Switching storage")
        for step in steps:
            job["step"] = step
            for p in range(0, 101, 25):
                job["progress"] = p
                self._push()
                await asyncio.sleep(0.05)
        self._fake_state = fake_state

    async def _after_switch(self) -> None:
        self.library.ensure_marker()
        self.library.pick_tmp_dir()
        self.library.restart_watch()
        await self.library.scan()
        await self.engine.refresh()

    async def close(self) -> None:
        if self._task and not self._task.done():
            # Never interrupt a running format/copy; just stop waiting for it.
            pass
