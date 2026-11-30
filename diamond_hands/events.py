"""Calendar: earnings, ex-dividend dates, key economic releases, NYSE holidays and plan out-by dates.

Pure functions over rows the data layer fetched, so every date traces to a source and can be tested.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .data.nasdaq import ECON_SOURCE, Dividend, EconRow
from .earnings import TIMING_TEXT
from .plans import Plan
from .timeutil import fmt_day, local

ET = ZoneInfo("America/New_York")
DEFAULT_DAYS = 14
HOLIDAY_SOURCE = "NYSE holiday rules"
DIVIDEND_SOURCE = "Nasdaq dividends"
PLAN_SOURCE = "your plan"
EARLY_CLOSE = time(13, 0)

# Releases worth a line, by Nasdaq's event names (matched exactly, ignoring case; names checked Nov 30 2026).
# Each group prints once per day; Nasdaq lists most of these several times (month-on-month, year-on-year).
KEY_RELEASES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("United States", "US Fed rate decision", ("Fed Interest Rate Decision", "FOMC Statement")),
    ("United States", "US Fed press conference", ("FOMC Press Conference",)),
    ("United States", "US FOMC minutes", ("FOMC Meeting Minutes",)),
    ("United States", "US CPI", ("CPI", "Core CPI")),
    ("United States", "US PPI", ("PPI", "Core PPI")),
    ("United States", "US PCE inflation", ("PCE Price Index", "Core PCE Price Index")),
    ("United States", "US jobs report", ("Nonfarm Payrolls", "Unemployment Rate")),
    ("United States", "US GDP", ("GDP",)),
    ("United States", "US retail sales", ("Retail Sales", "Core Retail Sales")),
    ("United States", "US ISM manufacturing", ("ISM Manufacturing PMI",)),
    ("United States", "US ISM services", ("ISM Non-Manufacturing PMI", "ISM Services PMI")),
    ("United States", "US job openings (JOLTS)", ("JOLTS Job Openings",)),
    ("United States", "US consumer sentiment (Michigan)", ("Michigan Consumer Sentiment",)),
    ("Canada", "BoC rate decision", ("BoC Interest Rate Decision",)),
    ("Canada", "BoC press conference", ("BoC Press Conference",)),
    ("Canada", "Canada CPI", ("CPI", "Core CPI")),
    ("Canada", "Canada jobs report", ("Employment Change", "Unemployment Rate")),
    ("Canada", "Canada GDP", ("GDP",)),
    ("Canada", "Canada retail sales", ("Retail Sales", "Core Retail Sales")),
)
US, CANADA = "United States", "Canada"


@dataclass(frozen=True)
class Event:
    day: date
    kind: str  # market | ex-dividend | out-by | release | earnings
    text: str
    source: str
    sort_at: datetime  # Eastern; orders events within a day
    at: datetime | None = None  # exact time, when the source gives one
    ticker: str | None = None
    note: str = ""  # how it touches the trader's plans

    def to_dict(self, tz: str) -> dict:
        return {
            "day": self.day.isoformat(),
            "time": local(self.at, tz).strftime("%-I:%M %p %Z") if self.at else None,
            "kind": self.kind,
            "ticker": self.ticker,
            "text": self.text,
            "note": self.note,
            "source": self.source,
        }


def _et(day: date, t: time) -> datetime:
    return datetime.combine(day, t, ET)


def long_day(d: date) -> str:
    return d.strftime("%a %b %-d")


# ---------------------------------------------------------------- NYSE holidays


def easter(year: int) -> date:
    """Western Easter Sunday (anonymous Gregorian algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    return date(year, month, (h + l - 7 * m + 114) % 31 + 1)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """n-th `weekday` (Mon=0) of the month; n=-1 for the last."""
    if n > 0:
        first = date(year, month, 1)
        return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))
    nxt = date(year + (month == 12), month % 12 + 1, 1)
    last = nxt - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def nyse_holidays(year: int) -> dict[date, str]:
    """Full-day closures under NYSE's standing rules: a Saturday holiday moves to Friday, a Sunday one to Monday,
    except New Year's Day on a Saturday, which isn't made up. One-off closures (a national day of mourning) aren't predictable."""
    out: dict[date, str] = {}

    def fixed(d: date, name: str) -> None:
        if d.weekday() == 5:
            out[d - timedelta(days=1)] = f"{name} (observed)"
        elif d.weekday() == 6:
            out[d + timedelta(days=1)] = f"{name} (observed)"
        else:
            out[d] = name

    new_year = date(year, 1, 1)
    if new_year.weekday() != 5:
        fixed(new_year, "New Year's Day")
    out[_nth_weekday(year, 1, 0, 3)] = "Martin Luther King Jr. Day"
    out[_nth_weekday(year, 2, 0, 3)] = "Washington's Birthday"
    out[easter(year) - timedelta(days=2)] = "Good Friday"
    out[_nth_weekday(year, 5, 0, -1)] = "Memorial Day"
    if year >= 2022:
        fixed(date(year, 6, 19), "Juneteenth")
    fixed(date(year, 7, 4), "Independence Day")
    out[_nth_weekday(year, 9, 0, 1)] = "Labor Day"
    out[_nth_weekday(year, 11, 3, 4)] = "Thanksgiving Day"
    fixed(date(year, 12, 25), "Christmas Day")
    return out


def nyse_early_closes(year: int) -> dict[date, str]:
    """1:00 PM ET closes: the day after Thanksgiving, and July 3 and December 24 when they fall Monday to Thursday."""
    out = {_nth_weekday(year, 11, 3, 4) + timedelta(days=1): "day after Thanksgiving"}
    for d, name in ((date(year, 7, 3), "day before Independence Day"), (date(year, 12, 24), "Christmas Eve")):
        if d.weekday() < 4:
            out[d] = name
    return out


def market_events(start: date, end: date) -> list[Event]:
    out = []
    for year in range(start.year, end.year + 1):
        for d, name in nyse_holidays(year).items():
            if start <= d <= end:
                out.append(Event(d, "market", f"NYSE closed: {name}", HOLIDAY_SOURCE, _et(d, time(0, 0))))
        for d, name in nyse_early_closes(year).items():
            if start <= d <= end:
                at = _et(d, EARLY_CLOSE)
                out.append(Event(d, "market", f"NYSE closes early, 1:00 PM ET ({name})", HOLIDAY_SOURCE, at, at))
    return out


# ---------------------------------------------------------------- economic releases


def key_releases(rows: Iterable[EconRow], countries: Iterable[str]) -> list[Event]:
    """One event per key-release group per day, at the group's earliest listed time."""
    wanted = set(countries)
    groups: dict[tuple[date, str], list[EconRow]] = {}
    for r in rows:
        if r.country not in wanted:
            continue
        for country, label, names in KEY_RELEASES:
            if r.country == country and r.name.casefold() in {n.casefold() for n in names}:
                groups.setdefault((r.day, label), []).append(r)
                break
    out = []
    for (day, label), members in groups.items():
        times = sorted(r.at for r in members if r.at)
        at = _et(day, times[0]) if times else None
        out.append(Event(day, "release", label, ECON_SOURCE, at or _et(day, time(23, 58)), at))
    return out


def econ_date_check(days: dict[date, list[EconRow] | None]) -> str | None:
    """Warn when US jobless claims (a Thursday release, Wednesday in a holiday week) land on another weekday,
    which would mean Nasdaq changed how it dates the calendar."""
    off = sorted(
        d for d, rows in days.items()
        if rows and d.weekday() not in (2, 3) and any(r.country == US and r.name == "Initial Jobless Claims" for r in rows)
    )
    if not off:
        return None
    return (
        f"Check these dates: {ECON_SOURCE} puts US jobless claims on {', '.join(long_day(d) for d in off)} "
        "(normally Thursday). Its dating may have changed, so release days below may be off by one."
    )


def missing_econ_days(missing: list[date], listed: list[date]) -> list[str]:
    """Name weekdays the economic calendar returned nothing for. Days before the last listed day are holes
    (key releases may be missing); days after it are past what Nasdaq has published so far."""
    last = max(listed) if listed else None
    holes = sorted(d for d in missing if last and d < last)
    tail = sorted(d for d in missing if not last or d > last)
    out = []
    if holes:
        out.append(f"{ECON_SOURCE} returned no listing for {', '.join(long_day(d) for d in holes)}; key releases on those days may be missing.")
    if tail:
        out.append(f"{ECON_SOURCE}: no listings from {long_day(tail[0])} on.")
    return out


# ---------------------------------------------------------------- holdings and plans


def relation(day: date, plans: list[Plan], watchlist: bool) -> str:
    """How an event on `day` touches the trader's plans for that ticker."""
    parts = []
    for p in sorted(plans, key=lambda p: (p.is_paper, p.status != "open")):
        prefix = "paper " if p.is_paper else ""
        if p.status == "open":
            if p.out_by is None:
                parts.append(f"{prefix}position, no out-by date")
            elif day <= p.out_by:
                parts.append(f"inside your {prefix}hold, out by {fmt_day(p.out_by)}")
            else:
                parts.append(f"after your {prefix}out-by date, {fmt_day(p.out_by)}")
        else:
            parts.append(f"{prefix}pending idea")
    if not parts and watchlist:
        parts.append("watchlist")
    return "; ".join(parts)


def earnings_events(
    ticker: str, dates: list[date], timing: str | None, source: str, expected: bool, start: date, plans: list[Plan], watchlist: bool
) -> list[Event]:
    """The next earnings report on or after `start`. Two dates from the source mean an estimated range."""
    upcoming = sorted(d for d in dates if d >= start)
    if not upcoming:
        return []
    day = upcoming[0]
    if len(upcoming) > 1:
        text = f"{ticker} earnings expected between {fmt_day(day)} and {fmt_day(upcoming[-1])}"
    else:
        text = f"{ticker} earnings, {TIMING_TEXT[timing]}" + (" (expected date)" if expected else "")
    sort_t = {"before-open": time(9, 29), "after-close": time(16, 1)}.get(timing, time(23, 59))
    return [Event(day, "earnings", text, source, _et(day, sort_t), None, ticker, relation(day, plans, watchlist))]


def dividend_events(ticker: str, dividends: list[Dividend], start: date, plans: list[Plan], watchlist: bool) -> list[Event]:
    out = []
    for d in dividends:
        if d.ex_date < start:
            continue
        text = f"{ticker} ex-dividend"
        if d.amount is not None:
            text += f", ${d.amount:.2f}" + ("" if d.kind.lower() in ("", "cash") else f" {d.kind.lower()}")
        if d.pay_date:
            text += f", paid {fmt_day(d.pay_date)}"
        out.append(Event(d.ex_date, "ex-dividend", text, DIVIDEND_SOURCE, _et(d.ex_date, time(0, 1)), None, ticker, relation(d.ex_date, plans, watchlist)))
    return out


def outby_events(plans: list[Plan], start: date, end: date) -> list[Event]:
    """Each active plan's out-by date inside the window; an open position already past it shows on the first day."""
    out = []
    for p in plans:
        if not p.active or p.out_by is None or p.out_by > end:
            continue
        who = f"{p.ticker} ({'paper' if p.is_paper else p.account}{', idea' if p.status == 'pending' else ''})"
        if p.out_by >= start:
            out.append(Event(p.out_by, "out-by", f"{who} out-by date", PLAN_SOURCE, _et(p.out_by, time(0, 2)), None, p.ticker))
        elif p.status == "open":
            out.append(Event(start, "out-by", f"{who} is past its out-by date, {fmt_day(p.out_by)}", PLAN_SOURCE, _et(start, time(0, 2)), None, p.ticker))
    return out


# ---------------------------------------------------------------- output


def render(events: list[Event], start: date, end: date, tz: str) -> list[str]:
    """Day-by-day lines inside the window, then later events that fall inside a hold."""
    zone = local(_et(start, time(12)), tz).strftime("%Z")
    lines = [f"Calendar {long_day(start)} to {long_day(end)}, {end.year}. Times in {zone}."]
    inside = sorted((e for e in events if start <= e.day <= end), key=lambda e: (e.day, e.sort_at, e.text))
    if not inside:
        lines.append("Nothing found in this window from the sources below.")
    day = None
    for e in inside:
        if e.day != day:
            day = e.day
            lines.append(long_day(day))
        clock = local(e.at, tz).strftime("%-I:%M %p") if e.at else ""
        lines.append(f"  {clock:>8}  {e.text}" + (f" ({e.note})" if e.note else "") + f" [{e.source}]")
    later = sorted((e for e in events if e.day > end and "inside your" in e.note), key=lambda e: (e.day, e.sort_at))
    if later:
        lines.append("Later, inside a hold:")
        for e in later:
            lines.append(f"  {long_day(e.day)}: {e.text} ({e.note}) [{e.source}]")
    return lines
