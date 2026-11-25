"""Earnings: the options-implied move before a report, and the price reaction after it.

Pure functions over bars and option rows, so every number can be traced and tested.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .data.nasdaq import OptionRow
from .indicators import pct, relative_volume
from .models import Bar, Series
from .timeutil import fmt_day, fmt_time, iso, parse_dt

ET = ZoneInfo("America/New_York")
TIMINGS = ("before-open", "after-close")
TIMING_TEXT = {"before-open": "before the open", "after-close": "after the close", None: "time of day not supplied"}
MONTH_SESSIONS = 21
YEAR_SESSIONS = 252
REL_VOLUME_DAYS = 20


def long_day(d: date) -> str:
    return d.strftime("%a %b %-d, %Y")


def timing_from_note(note: str) -> str | None:
    """Timing from an earnings-date note ('... after market close')."""
    if "after market close" in note:
        return "after-close"
    if "before market open" in note:
        return "before-open"
    return None


def first_expiry_for(report: date, timing: str | None) -> date:
    """Earliest expiry that still covers the first session after the report.

    An after-close report needs an expiry after the report day; a before-open report can use
    that day's own expiry. When the time is unknown, take the safe choice (after the day)."""
    return report if timing == "before-open" else report + timedelta(days=1)


# ---------------------------------------------------------------- expected move


@dataclass(frozen=True)
class ExpectedMove:
    symbol: str
    expiry: date
    strike: float
    call: float
    put: float
    basis: str  # "bid/ask mid" or "last trade" (per leg)
    spot: float
    at: datetime
    source: str

    @property
    def straddle(self) -> float:
        return self.call + self.put

    @property
    def pct(self) -> float:
        return self.straddle / self.spot * 100

    def line(self, tz: str) -> str:
        return (
            f"{self.symbol} options price a move of ±{self.pct:.1f}% (±${self.straddle:.2f}) by the {long_day(self.expiry)} expiry: "
            f"{self.strike:g} straddle = call {self.call:.2f} + put {self.put:.2f} ({self.basis}) vs last {self.spot:.2f}, "
            f"{fmt_time(self.at, tz)}."
        )

    def record(self) -> dict:
        return {
            "ticker": self.symbol,
            "expiry": self.expiry.isoformat(),
            "strike": self.strike,
            "call": self.call,
            "put": self.put,
            "basis": self.basis,
            "spot": self.spot,
            "pct": round(self.pct, 2),
            "at": iso(self.at),
            "source": self.source,
        }

    @classmethod
    def from_record(cls, r: dict) -> ExpectedMove:
        return cls(
            r["ticker"], date.fromisoformat(r["expiry"]), float(r["strike"]), float(r["call"]), float(r["put"]),
            r.get("basis", ""), float(r["spot"]), parse_dt(r["at"]), r.get("source", ""),
        )


def _leg(bid: float | None, ask: float | None, last: float | None) -> tuple[float | None, str]:
    if bid is not None and ask is not None and 0 < bid <= ask:
        return (bid + ask) / 2, "mid"
    if last:
        return last, "last"
    return None, ""


def straddle(symbol: str, rows: list[OptionRow], spot: float, not_before: date, at: datetime, source: str) -> ExpectedMove | None:
    """At-the-money straddle on the first expiry on or after `not_before`."""
    expiries = sorted({r.expiry for r in rows if r.expiry >= not_before})
    for expiry in expiries:
        priced = []
        for r in rows:
            if r.expiry != expiry:
                continue
            call, cb = _leg(r.call_bid, r.call_ask, r.call_last)
            put, pb = _leg(r.put_bid, r.put_ask, r.put_last)
            if call is not None and put is not None:
                priced.append((abs(r.strike - spot), r.strike, call, put, cb, pb))
        if priced:
            _, strike, call, put, cb, pb = min(priced)
            name = {"mid": "bid/ask mid", "last": "last trade"}
            basis = "bid/ask mids" if cb == pb == "mid" else f"call {name[cb]}, put {name[pb]}"
            return ExpectedMove(symbol, expiry, strike, call, put, basis, spot, at, source)
    return None


def snapshot_before(records: list[dict], symbol: str, report: date, timing: str | None) -> ExpectedMove | None:
    """Latest saved expected move taken before the report and expiring on or after the first session after it."""
    cutoff = datetime.combine(report, time(16, 0) if timing == "after-close" else time(9, 30), ET)
    need = first_expiry_for(report, timing)
    best = None
    for r in records:
        if str(r.get("ticker", "")).upper() != symbol.upper():
            continue
        try:
            em = ExpectedMove.from_record(r)
        except (KeyError, ValueError, TypeError):
            continue
        if em.at < cutoff and em.expiry >= need and (best is None or em.at > best.at):
            best = em
    return best


# ---------------------------------------------------------------- reaction


def _index_on_or_before(bars: list[Bar], day: date) -> int | None:
    idx = None
    for i, b in enumerate(bars):
        if b.day <= day:
            idx = i
    return idx


def pre_report_index(bars: list[Bar], report: date, timing: str | None) -> int | None:
    """Index of the last close before the news hit: the report day itself for after-close, else the day before."""
    if timing == "after-close":
        return _index_on_or_before(bars, report)
    return _index_on_or_before(bars, report - timedelta(days=1))


def session_line(label: str, bars: list[Bar], i: int) -> str:
    b, prev = bars[i], bars[i - 1].close
    vols = [x.volume for x in bars]
    rv = relative_volume(vols, REL_VOLUME_DAYS, i)
    live = b.provisional
    parts = [
        f"open {b.open:.2f} ({pct(prev, b.open):+.1f}% vs prior close {prev:.2f})",
        f"high {b.high:.2f}",
        f"low {b.low:.2f}",
        f"{'last' if live else 'close'} {b.close:.2f} ({pct(prev, b.close):+.1f}%)",
    ]
    if rv is not None:
        parts.append(f"volume {'so far ' if live else ''}{rv:.1f}x the {REL_VOLUME_DAYS}-day average")
    return f"{label} {long_day(b.day)}{' (live, not final)' if live else ''}: " + ", ".join(parts)


def context_line(bars: list[Bar], i: int) -> str:
    """Where the pre-report close sat: change over the prior month and against its 52-week closing range."""
    b = bars[i]
    out = f"Before the report: closed {b.close:.2f} on {long_day(b.day)}"
    if i >= MONTH_SESSIONS:
        m = bars[i - MONTH_SESSIONS]
        out += f", {pct(m.close, b.close):+.1f}% over the prior {MONTH_SESSIONS} sessions (from {m.close:.2f} on {fmt_day(m.day)})"
    window = bars[max(0, i - YEAR_SESSIONS + 1) : i + 1]
    if len(window) >= YEAR_SESSIONS:
        lo = min(window, key=lambda x: x.close)
        hi = max(window, key=lambda x: x.close)
        if b.close <= lo.close:
            out += "; lowest close in 52 weeks"
        elif b.close >= hi.close:
            out += "; highest close in 52 weeks"
        else:
            out += f"; 52-week closing range {lo.close:.2f} ({fmt_day(lo.day)}) to {hi.close:.2f} ({fmt_day(hi.day)})"
    return out + "."


@dataclass
class Reaction:
    lines: list[str]
    pre_close: float | None
    reaction_day: date | None  # first session after the report, when timing is known and it has traded
    reaction_pct: float | None  # that session's close (or last) vs the pre-report close


def reaction(series: Series, report: date, timing: str | None) -> Reaction:
    bars = series.bars
    pi = pre_report_index(bars, report, timing)
    if pi is None:
        return Reaction([f"No {series.symbol} bars before {long_day(report)} from {series.source}."], None, None, None)
    pre = bars[pi]
    lines = [context_line(bars, pi)]
    after = list(range(pi + 1, len(bars)))
    if timing is None:
        lines.append("The source doesn't say whether the report came before the open or after the close, so both sessions are shown.")
        shown = after[:2]
        for i in shown:
            lines.append(session_line("Report day" if bars[i].day == report else "Next session", bars, i))
        if not shown:
            lines.append("No session has traded since the report yet.")
        last_shown = shown[-1] if shown else None
        r_day = r_pct = None
    else:
        if not after:
            lines.append("First session after the report: not traded yet.")
            return Reaction(lines, pre.close, None, None)
        ri = after[0]
        lines.append(session_line("First session after the report,", bars, ri))
        last_shown = ri
        r_day, r_pct = bars[ri].day, pct(pre.close, bars[ri].close)
    if last_shown is not None and last_shown < len(bars) - 1:
        b = bars[-1]
        lines.append(
            f"Since the report: {'last' if b.provisional else 'close'} {b.close:.2f} on {long_day(b.day)}"
            f"{' (live)' if b.provisional else ''}, {pct(pre.close, b.close):+.1f}% vs the pre-report close {pre.close:.2f}."
        )
    return Reaction(lines, pre.close, r_day, r_pct)


def day_change(series: Series, day: date) -> tuple[float, bool] | None:
    """(% change that session vs the prior close, provisional?) for the bar on `day`."""
    for i, b in enumerate(series.bars):
        if b.day == day and i > 0:
            return pct(series.bars[i - 1].close, b.close), b.provisional
    return None


MAX_SESSION_ROWS = 15


def session_table(groups: list[list[Series]], base_day: date, max_rows: int = MAX_SESSION_ROWS) -> list[str]:
    """Every session after `base_day`, close vs prior close, for each group (the stock first, then peers, then the index).

    One row per session of the first group's stock, so a large single-day move can't hide inside the total."""
    groups = [g for g in groups if g]
    if not groups:
        return []
    main = groups[0][0]
    days = [b for b in main.bars if b.day > base_day]
    if not days:
        return []
    out = ["Session by session, close vs prior close:"]
    if len(days) > max_rows:
        out.append(f"  ({len(days) - max_rows} earlier sessions not shown)")
        days = days[-max_rows:]
    for bar in days:
        cells = []
        for g in groups:
            parts = []
            for s in g:
                dc = day_change(s, bar.day)
                parts.append(f"{s.symbol} {dc[0]:+.1f}%" if dc else f"{s.symbol} no bar")
            cells.append(", ".join(parts))
        out.append(f"  {fmt_day(bar.day)}{' (live)' if bar.provisional else ''}: " + " | ".join(cells))
    since = []
    for g in groups:
        parts = [f"{s.symbol} {ch[0]:+.1f}%" for s in g if (ch := change_since(s, base_day))]
        if parts:
            since.append(", ".join(parts))
    if since:
        out.append(f"Since the pre-report close ({fmt_day(base_day)}): " + " | ".join(since))
    return out


def change_since(series: Series, base_day: date) -> tuple[float, date, bool] | None:
    """% change from the close on `base_day` to the latest bar, if a later bar exists."""
    i = _index_on_or_before(series.bars, base_day)
    if i is None or series.bars[i].day != base_day or i == len(series.bars) - 1:
        return None
    last = series.bars[-1]
    return pct(series.bars[i].close, last.close), last.day, last.provisional
