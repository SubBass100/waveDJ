from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from wavedj.scheduler import Rule, ScheduleError, occurrences, pending, upcoming, validate

TZ = ZoneInfo("America/New_York")
ALL = 127
WEEKDAYS = 0b0011111


def local(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=TZ)


def rule(id, time, action, last_fired, days=ALL, date=None, set_id=None, enabled=True):
    return Rule(id=id, name="", enabled=enabled, days_mask=days, date=date, time=time, action=action,
                set_id=set_id, last_fired=last_fired)


def test_occurrences_weekdays_only():
    r = rule(1, "08:00", "start", None, days=WEEKDAYS)
    # 2026-12-05 is a Saturday
    occ = occurrences(r, local(2026, 12, 4, 0), local(2026, 12, 8, 23), TZ)
    assert [o.day for o in occ] == [4, 7, 8]


def test_one_off_date():
    r = rule(1, "12:30", "stop", None, date="2026-12-24")
    assert occurrences(r, local(2026, 12, 1, 0), local(2026, 12, 31, 0), TZ) == [local(2026, 12, 24, 12, 30)]


def test_normal_tick_fires_once():
    lf = local(2026, 12, 2, 7, 59, )
    rules = [rule(1, "08:00", "start", lf)]
    ev, fired = pending(rules, local(2026, 12, 2, 8, 0), TZ)
    assert [e[1].id for e in ev] == [1] and fired == [1]
    rules[0].last_fired = local(2026, 12, 2, 8, 0)
    ev, fired = pending(rules, local(2026, 12, 2, 8, 0, ) + timedelta(seconds=15), TZ)
    assert ev == [] and fired == []


def test_new_rule_does_not_fire_retroactively():
    created = local(2026, 12, 2, 10)
    rules = [rule(1, "08:00", "start", created)]
    assert pending(rules, local(2026, 12, 2, 10, 1), TZ) == ([], [])


def test_catch_up_after_outage_picks_latest_per_category():
    lf = local(2026, 12, 2, 7)  # box went down at 07:00
    rules = [
        rule(1, "08:00", "start", lf, set_id=5),
        rule(2, "12:00", "activate_set", lf, set_id=6),
        rule(3, "22:00", "stop", lf),
    ]
    # Back at 13:00: should be playing set 6.
    ev, fired = pending(rules, local(2026, 12, 2, 13), TZ)
    assert [e[1].id for e in ev] == [1, 2]
    assert sorted(fired) == [1, 2]
    # Back at 23:00 instead: stopped, with set 6 loaded.
    ev, fired = pending(rules, local(2026, 12, 2, 23), TZ)
    assert [e[1].id for e in ev] == [2, 3]


def test_clock_going_backwards_does_not_refire():
    rules = [rule(1, "08:00", "start", local(2026, 12, 2, 8, 0, ) + timedelta(seconds=10))]
    ev, _ = pending(rules, local(2026, 12, 2, 7, 58), TZ)
    assert ev == []
    ev, _ = pending(rules, local(2026, 12, 2, 8, 1), TZ)
    assert ev == []


def test_disabled_rule_ignored():
    rules = [rule(1, "08:00", "start", local(2026, 12, 2, 7), enabled=False)]
    assert pending(rules, local(2026, 12, 2, 9), TZ) == ([], [])


def test_upcoming_sorted():
    now = local(2026, 12, 2, 9)
    rules = [rule(1, "08:00", "start", now), rule(2, "22:00", "stop", now)]
    up = upcoming(rules, now, TZ, 2)
    assert [(t.day, t.hour) for t, _ in up] == [(2, 22), (3, 8), (3, 22), (4, 8)]


def test_dst_spring_forward_still_fires_once():
    tz = ZoneInfo("America/New_York")
    # 2027-03-14 02:30 does not exist locally.
    r = rule(1, "02:30", "start", datetime(2027, 3, 14, 6, 0, tzinfo=timezone.utc))
    occ = occurrences(r, datetime(2027, 3, 14, 6, 0, tzinfo=timezone.utc),
                      datetime(2027, 3, 14, 12, 0, tzinfo=timezone.utc), tz)
    assert len(occ) == 1


def test_validate():
    v = validate({"action": "set_volume", "time": "07:05", "volume": 40, "fade_s": 30, "days_mask": 3})
    assert v["volume"] == 40 and v["fade_s"] == 30 and v["set_id"] is None
    with pytest.raises(ScheduleError):
        validate({"action": "activate_set", "time": "07:05"})
    with pytest.raises(ScheduleError):
        validate({"action": "start", "time": "7:5"})
    with pytest.raises(ScheduleError):
        validate({"action": "start", "time": "07:00", "days_mask": 0})
    with pytest.raises(ScheduleError):
        validate({"action": "bogus", "time": "07:00"})
