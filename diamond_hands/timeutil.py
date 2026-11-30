"""Time helpers. Every user-facing time is shown in the trader's zone.

`now_utc()` is the only clock. `--now` / `DH_NOW` pin it so a command can be replayed on a past date.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

_pinned: datetime | None = None


def pin_now(dt: datetime | None) -> None:
    """Pin the clock (None unpins it). Every module reads time through now_utc()."""
    global _pinned
    _pinned = dt.astimezone(timezone.utc) if dt is not None else None


def pinned() -> datetime | None:
    return _pinned


def now_utc() -> datetime:
    return _pinned if _pinned is not None else datetime.now(timezone.utc)


def parse_now(value: str) -> datetime:
    """An ISO datetime with a UTC offset, e.g. 2026-11-27T16:05-05:00."""
    try:
        dt = datetime.fromisoformat(str(value).strip())
    except ValueError as e:
        raise ValueError(f"--now {value!r} is not an ISO datetime; use e.g. 2026-11-27T16:05-05:00") from e
    if dt.tzinfo is None:
        raise ValueError(f"--now {value!r} needs a UTC offset, e.g. 2026-11-27T16:05-05:00")
    return dt


def from_unix(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, tz=timezone.utc)


def local(dt: datetime, tz: str) -> datetime:
    return dt.astimezone(ZoneInfo(tz))


def fmt_time(dt: datetime, tz: str) -> str:
    """e.g. 'Nov 14 2:41 PM NST'."""
    return local(dt, tz).strftime("%b %-d %-I:%M %p %Z")


def fmt_day(d: date) -> str:
    return d.strftime("%b %-d")


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def parse_dt(value: str | datetime) -> datetime:
    dt = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def parse_date(value) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])
