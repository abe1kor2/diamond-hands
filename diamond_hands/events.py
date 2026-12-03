"""Calendar: earnings, ex-dividend dates, key economic releases, NYSE and TSX holidays and plan out-by dates.

Pure functions over rows the data layer fetched, so every date traces to a source and can be tested.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .data.centralbanks import Meeting
from .data.nasdaq import ECON_SOURCE, Dividend, EconRow
from .earnings import TIMING_TEXT
from .plans import Plan
from .timeutil import fmt_day, local

ET = ZoneInfo("America/New_York")
DEFAULT_DAYS = 14
HOLIDAY_SOURCE = "NYSE holiday rules"
TSX_HOLIDAY_SOURCE = "TSX holiday rules"
TSX_EARLY_SOURCE = "TSX published calendar"
DIVIDEND_SOURCE = "Nasdaq dividends"
YAHOO_DIVIDEND_SOURCE = "Yahoo Finance calendar"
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
    sort_at: datetime  # Eastern; sorts events within a day
    at: datetime | None = None  # exact time, when the source gives one
    ticker: str | None = None
    note: str = ""  # how it touches the trader's plans
    times: tuple[datetime, ...] = ()  # the source's listed times when they disagree; `at` is then None

    def to_dict(self, tz: str) -> dict:
        return {
            "day": self.day.isoformat(),
            "time": local(self.at, tz).strftime("%-I:%M %p %Z") if self.at else None,
            "conflicting_times": [local(t, tz).strftime("%-I:%M %p %Z") for t in self.times],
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


def _monday_if_weekend(d: date) -> date:
    return d + timedelta(days=(7 - d.weekday()) % 7) if d.weekday() >= 5 else d


def _next_weekday(d: date) -> date:
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def tsx_holidays(year: int) -> dict[date, str]:
    """Full-day TSX closures under its standing rules. A holiday on a weekend is observed the next weekday
    (New Year's Day and Canada Day included); Christmas and Boxing Day take the next two weekdays from Dec 25."""
    out: dict[date, str] = {}

    def add(d: date, name: str) -> None:
        obs = _monday_if_weekend(d)
        out[obs] = name if obs == d else f"{name} (observed)"

    add(date(year, 1, 1), "New Year's Day")
    out[_nth_weekday(year, 2, 0, 3)] = "Family Day"
    out[easter(year) - timedelta(days=2)] = "Good Friday"
    may24 = date(year, 5, 24)
    out[may24 - timedelta(days=may24.weekday())] = "Victoria Day"  # the Monday before May 25
    add(date(year, 7, 1), "Canada Day")
    out[_nth_weekday(year, 8, 0, 1)] = "Civic Holiday"
    out[_nth_weekday(year, 9, 0, 1)] = "Labour Day"
    out[_nth_weekday(year, 10, 0, 2)] = "Thanksgiving Day"
    xmas = _next_weekday(date(year, 12, 25))
    out[xmas] = "Christmas Day" if xmas.day == 25 else "Christmas Day (observed)"
    boxing = _next_weekday(max(date(year, 12, 26), xmas + timedelta(days=1)))
    out[boxing] = "Boxing Day" if boxing.day == 26 else "Boxing Day (observed)"
    return out


# TSX publishes its 1:00 PM closes year by year rather than as a standing rule, so only published years are listed.
# Source: https://www.tsx.com/en/trading/calendars-and-trading-hours/calendar (read Nov 30 2026).
TSX_EARLY_CLOSES: dict[date, str] = {
    date(2026, 12, 24): "Christmas Eve",
    date(2027, 12, 24): "Christmas Eve",
}
TSX_EARLY_CLOSE_YEARS = {d.year for d in TSX_EARLY_CLOSES}


def tsx_early_closes(year: int) -> dict[date, str] | None:
    """Published 1:00 PM ET closes for the year, or None when that year isn't covered."""
    if year not in TSX_EARLY_CLOSE_YEARS:
        return None
    return {d: n for d, n in TSX_EARLY_CLOSES.items() if d.year == year}


def market_events(start: date, end: date, tsx: bool = False) -> list[Event]:
    out = []
    for year in range(start.year, end.year + 1):
        for d, name in nyse_holidays(year).items():
            if start <= d <= end:
                out.append(Event(d, "market", f"NYSE closed: {name}", HOLIDAY_SOURCE, _et(d, time(0, 0))))
        for d, name in nyse_early_closes(year).items():
            if start <= d <= end:
                at = _et(d, EARLY_CLOSE)
                out.append(Event(d, "market", f"NYSE closes early, 1:00 PM ET ({name})", HOLIDAY_SOURCE, at, at))
        if not tsx:
            continue
        for d, name in tsx_holidays(year).items():
            if start <= d <= end:
                out.append(Event(d, "market", f"TSX closed: {name}", TSX_HOLIDAY_SOURCE, _et(d, time(0, 0))))
        for d, name in (tsx_early_closes(year) or {}).items():
            if start <= d <= end:
                at = _et(d, EARLY_CLOSE)
                out.append(Event(d, "market", f"TSX closes early, 1:00 PM ET ({name})", TSX_EARLY_SOURCE, at, at))
    return out


def tsx_early_close_gap(start: date, end: date) -> str | None:
    missing = [y for y in range(start.year, end.year + 1) if y not in TSX_EARLY_CLOSE_YEARS]
    if not missing:
        return None
    return f"TSX early closes: not covered for {', '.join(map(str, missing))} (TSX publishes them year by year)."


# ---------------------------------------------------------------- market open / closed

MARKETS = ("NYSE", "TSX")
REGULAR_OPEN, REGULAR_CLOSE = time(9, 30), time(16, 0)


def market_status(market: str, at: datetime) -> tuple[bool, str]:
    """(open now, the reason in words). Hours are Eastern: 9:30 AM to 4:00 PM, 1:00 PM on early-close days."""
    market = market.upper()
    et = at.astimezone(ET)
    d, t = et.date(), et.time()
    when = f"{long_day(d)} {et.strftime('%-I:%M %p')} ET"
    if d.weekday() >= 5:
        return False, f"{market} closed: weekend ({when})"
    hol = (nyse_holidays if market == "NYSE" else tsx_holidays)(d.year).get(d)
    if hol:
        return False, f"{market} closed: {hol} ({when})"
    if market == "NYSE":
        early = nyse_early_closes(d.year).get(d)
        note = ""
    else:
        published = tsx_early_closes(d.year)
        early = (published or {}).get(d)
        note = "" if published is not None else f"; TSX early closes not covered for {d.year}"
    close = EARLY_CLOSE if early else REGULAR_CLOSE
    close_txt = close.strftime("%-I:%M %p") + " ET"
    if t < REGULAR_OPEN:
        return False, f"{market} closed: opens 9:30 AM ET ({when}{note})"
    if t >= close:
        why = f"closed early at {close_txt} ({early})" if early else f"closed at {close_txt}"
        return False, f"{market} closed: {why} ({when}{note})"
    return True, f"{market} open until {close_txt}" + (f" ({early})" if early else "") + f" ({when}{note})"


# ---------------------------------------------------------------- economic releases


def key_releases(rows: Iterable[EconRow], countries: Iterable[str]) -> list[Event]:
    """One event per key-release group per day, at the group's listed time. When the group's listings
    disagree (Nasdaq has put the Fed decision at 1:00 PM and the FOMC statement at 2:00 PM), no time is
    chosen: the event is untimed and carries every listed time."""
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
        times = sorted({r.at for r in members if r.at})
        if len(times) > 1:
            listed = tuple(_et(day, t) for t in times)
            out.append(Event(day, "release", label, ECON_SOURCE, listed[0], None, times=listed))
            continue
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


# ---------------------------------------------------------------- central-bank schedules

RATE_DECISION = {"Fed": "US Fed rate decision", "BoC": "BoC rate decision"}


def central_bank_events(meetings: list[Meeting], start: date, end: date) -> list[Event]:
    """Rate decisions from the official schedules, untimed (the pages give no time of day).

    The Fed says each meeting date is tentative until confirmed at the meeting before it, so a Fed date
    whose preceding meeting hasn't happened by `start` is labelled tentative."""
    out = []
    by_bank: dict[str, list[Meeting]] = {}
    for m in sorted(meetings, key=lambda m: m.day):
        by_bank.setdefault(m.bank, []).append(m)
    for bank, ms in by_bank.items():
        for i, m in enumerate(ms):
            if not start <= m.day <= end:
                continue
            bits = []
            if m.first_day != m.day:
                last = str(m.day.day) if m.day.month == m.first_day.month else fmt_day(m.day)
                bits.append(f"meeting {fmt_day(m.first_day)} to {last}")
            if m.detail:
                bits.append(m.detail)
            if bank == "Fed" and i > 0 and ms[i - 1].day >= start:
                bits.append(f"date tentative until the {fmt_day(ms[i - 1].day)} meeting confirms it")
            text = RATE_DECISION[bank] + (f" ({', '.join(bits)})" if bits else "")
            out.append(Event(m.day, "release", text, m.source, _et(m.day, time(12, 0))))
    return out


def merge_official(events: list[Event], official: list[Event]) -> list[Event]:
    """Add the official rate decisions. When Nasdaq lists the same decision that day, keep its time,
    take the official wording, and cite both; when Nasdaq dropped the day, the official date stands alone."""
    out = list(events)
    for o in official:
        i = next((i for i, e in enumerate(out) if e.kind == "release" and e.day == o.day and o.text.startswith(e.text)), None)
        if i is None:
            out.append(o)
        else:
            out[i] = replace(out[i], text=o.text, source=f"{out[i].source}; {o.source}")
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
    ticker: str, dates: list[date], timing: str | None, source: str, expected: bool, start: date, plans: list[Plan], watchlist: bool,
    via: str | None = None,
) -> list[Event]:
    """The next earnings report on or after `start`. Two dates from the source mean an estimated range.
    `via` names the underlying listing when the ticker is an alias (a CDR reports through its US parent)."""
    upcoming = sorted(d for d in dates if d >= start)
    if not upcoming:
        return []
    day = upcoming[0]
    name = ticker + (f" (via {via})" if via else "")
    if len(upcoming) > 1:
        text = f"{name} earnings expected between {fmt_day(day)} and {fmt_day(upcoming[-1])}"
    else:
        text = f"{name} earnings, {TIMING_TEXT[timing]}" + (" (expected date)" if expected else "")
    sort_t = {"before-open": time(9, 29), "after-close": time(16, 1)}.get(timing, time(23, 59))
    return [Event(day, "earnings", text, source, _et(day, sort_t), None, ticker, relation(day, plans, watchlist))]


def dividend_events(
    ticker: str, dividends: list[Dividend], start: date, plans: list[Plan], watchlist: bool, via: str | None = None, source: str = DIVIDEND_SOURCE
) -> list[Event]:
    """Declared dividends with an ex-date on or after `start`. Nothing is projected."""
    out = []
    for d in dividends:
        if d.ex_date < start:
            continue
        text = f"{ticker}" + (f" (via {via})" if via else "") + " ex-dividend"
        if d.amount is not None:
            text += f", ${d.amount:.2f}" + ("" if d.kind.lower() in ("", "cash") else f" {d.kind.lower()}")
        if d.pay_date:
            text += f", paid {fmt_day(d.pay_date)}"
        out.append(Event(d.ex_date, "ex-dividend", text, source, _et(d.ex_date, time(0, 1)), None, ticker, relation(d.ex_date, plans, watchlist)))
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
        clash = ""
        if e.times:
            listed = [local(t, tz).strftime("%-I:%M %p") for t in e.times]
            clash = f" (time unclear: listed at {', '.join(listed[:-1])} and {listed[-1]})"
        lines.append(f"  {clock:>8}  {e.text}" + (f" ({e.note})" if e.note else "") + clash + f" [{e.source}]")
    later = sorted((e for e in events if e.day > end and "inside your" in e.note), key=lambda e: (e.day, e.sort_at))
    if later:
        lines.append("Later, inside a hold:")
        for e in later:
            lines.append(f"  {long_day(e.day)}: {e.text} ({e.note}) [{e.source}]")
    return lines
