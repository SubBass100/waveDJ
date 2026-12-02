"""Scheduling: start/stop, set changes, volume and announcement toggles at
set times.

The core is a pure function, ``pending()``: given the rules, each rule's
``last_fired`` time, and "now", it returns the events that are due. The
same code handles a normal tick, catch-up after boot or a power cut, and
clock jumps:

* Clock goes backwards: occurrences before ``last_fired`` already happened,
  so nothing fires twice.
* Missed events, after a reboot or a big forward jump, are grouped by
  category: power (start/stop), set, volume and announcements. Only the
  latest event in each category is applied, so the box ends up in the state
  the schedule says it should be in now.
* A manual change made after an event has fired stays in place until the
  next scheduled event.
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from .db import DB
from .hub import Hub

if TYPE_CHECKING:
    from .engine import Engine
    from .system_time import TimeBackend

log = logging.getLogger("autodj.scheduler")

ACTIONS = ("start", "stop", "activate_set", "set_volume", "announcements_on", "announcements_off")
CATEGORIES = {
    "start": ("power",),
    "stop": ("power",),
    "activate_set": ("set",),
    "set_volume": ("volume",),
    "announcements_on": ("ann",),
    "announcements_off": ("ann",),
}
ACTION_LABELS = {
    "start": "Start",
    "stop": "Stop",
    "activate_set": "Switch set",
    "set_volume": "Volume",
    "announcements_on": "Announcements on",
    "announcements_off": "Announcements off",
}
LOOKBACK = timedelta(days=7)
TICK_SECONDS = 15
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ScheduleError(ValueError):
    pass


@dataclass
class Rule:
    id: int
    name: str
    enabled: bool
    days_mask: int  # bit 0 = Monday ... bit 6 = Sunday
    date: str | None  # "YYYY-MM-DD" for a one-off event, else None
    time: str  # "HH:MM"
    action: str
    set_id: int | None = None
    volume: int | None = None
    fade_s: float = 0.0
    last_fired: datetime | None = None

    @classmethod
    def from_row(cls, r: dict) -> "Rule":
        lf = r.get("last_fired")
        return cls(
            id=r["id"], name=r.get("name") or "", enabled=bool(r["enabled"]), days_mask=int(r["days_mask"]),
            date=r.get("date"), time=r["time"], action=r["action"], set_id=r.get("set_id"),
            volume=r.get("volume"), fade_s=float(r.get("fade_s") or 0),
            last_fired=datetime.fromisoformat(lf) if lf else None,
        )

    def categories(self) -> tuple[str, ...]:
        if self.action == "start" and self.set_id is not None:
            return ("power", "set")
        return CATEGORIES[self.action]

    def label(self, set_names: dict[int, str] | None = None) -> str:
        base = ACTION_LABELS.get(self.action, self.action)
        if self.action in ("start", "activate_set") and self.set_id is not None:
            nm = (set_names or {}).get(self.set_id, f"set {self.set_id}")
            return f"{base}: {nm}"
        if self.action == "set_volume" and self.volume is not None:
            return f"{base} {self.volume}%"
        return base


def validate(data: dict) -> dict:
    """Validate and normalise a schedule rule from the API."""
    action = data.get("action")
    if action not in ACTIONS:
        raise ScheduleError("invalid action")
    t = str(data.get("time") or "")
    if not _TIME_RE.match(t):
        raise ScheduleError("time must be HH:MM (24h)")
    d = data.get("date") or None
    if d is not None:
        if not _DATE_RE.match(str(d)):
            raise ScheduleError("date must be YYYY-MM-DD")
        try:
            date.fromisoformat(d)
        except ValueError:
            raise ScheduleError("invalid date") from None
    mask = int(data.get("days_mask", 127))
    if not 0 <= mask <= 127:
        raise ScheduleError("invalid days")
    if d is None and mask == 0:
        raise ScheduleError("pick at least one day, or a date")
    set_id = data.get("set_id")
    set_id = int(set_id) if set_id not in (None, "") else None
    if action == "activate_set" and set_id is None:
        raise ScheduleError("choose a set to switch to")
    volume = data.get("volume")
    volume = int(volume) if volume not in (None, "") else None
    if action == "set_volume":
        if volume is None or not 0 <= volume <= 100:
            raise ScheduleError("volume must be 0-100")
    fade = float(data.get("fade_s") or 0)
    if not 0 <= fade <= 600:
        raise ScheduleError("fade must be 0-600 seconds")
    return {
        "name": str(data.get("name") or "").strip()[:100],
        "enabled": bool(data.get("enabled", True)),
        "days_mask": mask,
        "date": d,
        "time": t,
        "action": action,
        "set_id": set_id if action in ("start", "activate_set") else None,
        "volume": volume if action == "set_volume" else None,
        "fade_s": fade if action == "set_volume" else 0.0,
    }


# ---------------------------------------------------------------- pure logic
def occurrences(rule: Rule, start: datetime, end: datetime, tz: ZoneInfo) -> list[datetime]:
    """Occurrences of ``rule`` with start < t <= end (aware datetimes)."""
    if end <= start:
        return []
    hh, mm = map(int, rule.time.split(":"))
    out: list[datetime] = []
    if rule.date:
        days = [date.fromisoformat(rule.date)]
    else:
        d0 = start.astimezone(tz).date() - timedelta(days=1)
        d1 = end.astimezone(tz).date() + timedelta(days=1)
        days = []
        d = d0
        while d <= d1:
            if rule.days_mask & (1 << d.weekday()):
                days.append(d)
            d += timedelta(days=1)
    for d in days:
        t = datetime.combine(d, time(hh, mm), tzinfo=tz)
        if start < t <= end:
            out.append(t)
    return out


def pending(rules: list[Rule], now: datetime, tz: ZoneInfo) -> tuple[list[tuple[datetime, Rule]], list[int]]:
    """Return (events to apply in order, ids of rules to mark as fired)."""
    latest: list[tuple[datetime, Rule]] = []
    for r in rules:
        if not r.enabled or r.last_fired is None:
            continue
        since = max(r.last_fired, now - LOOKBACK)
        occ = occurrences(r, since, now, tz)
        if occ:
            latest.append((occ[-1], r))
    fired = [r.id for _, r in latest]
    winners: dict[str, tuple[datetime, Rule]] = {}
    for dt, r in sorted(latest, key=lambda x: (x[0], x[1].id)):
        for cat in r.categories():
            winners[cat] = (dt, r)
    chosen = {id(v[1]): v for v in winners.values()}
    events = sorted(chosen.values(), key=lambda x: (x[0], x[1].id))
    return events, fired


def upcoming(rules: list[Rule], now: datetime, tz: ZoneInfo, days: int = 7) -> list[tuple[datetime, Rule]]:
    out: list[tuple[datetime, Rule]] = []
    end = now + timedelta(days=days)
    for r in rules:
        if r.enabled:
            out += [(t, r) for t in occurrences(r, now, end, tz)]
    out.sort(key=lambda x: (x[0], x[1].id))
    return out


# ---------------------------------------------------------------- runtime
class Scheduler:
    def __init__(self, db: DB, engine: "Engine", hub: Hub, timebackend: "TimeBackend", clock=None):
        self.db = db
        self.engine = engine
        self.hub = hub
        self.time = timebackend
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._task: asyncio.Task | None = None
        self.last_error: str | None = None

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.time.timezone())

    # --- storage -----------------------------------------------------------
    def rules(self) -> list[Rule]:
        return [Rule.from_row(r) for r in self.db.all("SELECT * FROM schedules ORDER BY time, id")]

    def rows(self) -> list[dict]:
        rows = self.db.all("SELECT * FROM schedules ORDER BY time, id")
        for r in rows:
            r["enabled"] = bool(r["enabled"])
        return rows

    def create(self, data: dict) -> int:
        v = validate(data)
        self._check_set(v["set_id"])
        cur = self.db.execute(
            "INSERT INTO schedules(name, enabled, days_mask, date, time, action, set_id, volume, fade_s, last_fired)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (v["name"], int(v["enabled"]), v["days_mask"], v["date"], v["time"], v["action"], v["set_id"],
             v["volume"], v["fade_s"], self.clock().isoformat()),
        )
        self.changed()
        return cur.lastrowid

    def update(self, rid: int, data: dict) -> None:
        if not self.db.one("SELECT id FROM schedules WHERE id=?", (rid,)):
            raise ScheduleError("schedule not found")
        v = validate(data)
        self._check_set(v["set_id"])
        # Reset last_fired so an edit never triggers a past occurrence.
        self.db.execute(
            "UPDATE schedules SET name=?, enabled=?, days_mask=?, date=?, time=?, action=?, set_id=?, volume=?,"
            " fade_s=?, last_fired=? WHERE id=?",
            (v["name"], int(v["enabled"]), v["days_mask"], v["date"], v["time"], v["action"], v["set_id"],
             v["volume"], v["fade_s"], self.clock().isoformat(), rid),
        )
        self.changed()

    def delete(self, rid: int) -> None:
        self.db.execute("DELETE FROM schedules WHERE id=?", (rid,))
        self.changed()

    def _check_set(self, set_id: int | None) -> None:
        if set_id is not None and not self.db.one("SELECT id FROM sets WHERE id=?", (set_id,)):
            raise ScheduleError("set not found")

    def changed(self) -> None:
        self.hub.send({"type": "schedule", "next_event": self.next_event()})

    # --- queries -------------------------------------------------------------
    def _set_names(self) -> dict[int, str]:
        return {r["id"]: r["name"] for r in self.db.all("SELECT id, name FROM sets")}

    def upcoming(self, days: int = 7) -> list[dict]:
        names = self._set_names()
        tz = self.tz
        return [
            {"time": t.isoformat(), "rule_id": r.id, "name": r.name, "action": r.action, "label": r.label(names)}
            for t, r in upcoming(self.rules(), self.clock(), tz, days)
        ]

    def next_event(self) -> dict | None:
        try:
            ev = upcoming(self.rules(), self.clock(), self.tz, 8)
        except Exception:
            return None
        if not ev:
            return None
        t, r = ev[0]
        today = self.clock().astimezone(self.tz).date().isoformat()
        return {"time": t.isoformat(), "label": r.label(self._set_names()), "name": r.name, "today": today}

    # --- running -------------------------------------------------------------
    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="scheduler")

    async def close(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _run(self) -> None:
        try:
            await self.time.wait_synced(60)
        except Exception:
            log.exception("time sync wait failed")
        while True:
            try:
                await self.check()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("scheduler check failed")
            await asyncio.sleep(TICK_SECONDS)

    async def check(self) -> list[tuple[datetime, Rule]]:
        now = self.clock()
        events, fired = pending(self.rules(), now, self.tz)
        if fired:
            self.db.executemany(
                "UPDATE schedules SET last_fired=? WHERE id=?", [(now.isoformat(), i) for i in fired]
            )
        for dt, rule in events:
            late = (now - dt).total_seconds()
            log.info("schedule %s (%s) firing%s", rule.id, rule.action,
                     f" (catch-up, {late:.0f}s late)" if late > 120 else "")
            await self.apply(rule)
        if events:
            self.changed()
        return events

    async def apply(self, rule: Rule) -> None:
        from .engine import EngineError

        e = self.engine
        try:
            if rule.action == "start":
                if rule.set_id is not None:
                    await e.activate_set(rule.set_id, immediate=False)
                if e.state != "playing":
                    await e.play()
            elif rule.action == "stop":
                await e.stop()
            elif rule.action == "activate_set" and rule.set_id is not None:
                await e.activate_set(rule.set_id, immediate=False)
            elif rule.action == "set_volume" and rule.volume is not None:
                await e.set_volume(rule.volume, rule.fade_s)
            elif rule.action in ("announcements_on", "announcements_off"):
                await e.set_announcements_enabled(rule.action == "announcements_on")
            self.last_error = None
        except EngineError as ex:
            self.last_error = f"{rule.label()}: {ex}"
            log.warning("schedule %s failed: %s", rule.id, ex)
