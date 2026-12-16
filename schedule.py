"""Time helpers shared by the schedule sources: outage intervals in Kyiv local time."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

KYIV = ZoneInfo("Europe/Kyiv")

# An outage as (start, end): naive datetimes in Kyiv local time.
Interval = tuple[datetime, datetime]


def today() -> date:
    return datetime.now(KYIV).date()


def hhmm(hours: str | int, minutes: str | int) -> time:
    """Validated clock time; "24:00" becomes 00:00 (see at())."""
    h, m = int(hours), int(minutes)
    if (h, m) == (24, 0):
        return time(0, 0)
    if h > 23 or m > 59:
        raise ValueError(f"bad time {h}:{m:02d}")
    return time(h, m)


def at(day: date, t: time, end: bool = False) -> datetime:
    """`day` at `t`. As an end time, 00:00 means midnight at the end of `day`."""
    dt = datetime.combine(day, t)
    return dt + timedelta(days=1) if end and t == time(0, 0) else dt


def interval(day: date, start: time, end: time) -> Interval:
    s, e = at(day, start), at(day, end, end=True)
    if e <= s:
        raise ValueError(f"end before start ({start:%H:%M}-{end:%H:%M})")
    return s, e


def merge(intervals: list[Interval]) -> list[Interval]:
    """Sorted, with overlapping or touching intervals joined."""
    out: list[Interval] = []
    for s, e in sorted(intervals):
        if out and s <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out
