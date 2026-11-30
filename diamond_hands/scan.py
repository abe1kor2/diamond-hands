"""Daily scanner over a limited universe (S&P 500, S&P/TSX 60, the watchlist).

Index member lists come from Wikipedia and are saved in state/universe/ (one dated file per fetch, reused for
`scan.universe_max_age_days`). Daily bars are cached in state/bars/<TICKER>.jsonl; each run fetches only the
sessions after the last cached day. Both caches only ever add lines or files.
Output lists which names matched each setup, alphabetically. No ranking, no score.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from html.parser import HTMLParser

from . import DISCLAIMER
from .config import Config
from .data import nasdaq, yahoo
from .data.http import DataError, get, replaying
from .indicators import pct, sma, weekly
from .models import Bar, is_final
from .setups import SETUPS, TITLES, Prepared, match
from .store import Store, read_only
from .timeutil import fmt_day, iso, local, parse_date

UNIVERSES = {
    "sp500": ("S&P 500", "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"),
    "tsx60": ("S&P/TSX 60", "https://en.wikipedia.org/wiki/S%26P/TSX_60"),
}
WIKI_SOURCE = "Wikipedia"
WIKI_HEADERS = {"User-Agent": "DiamondHands/0.1 (personal research tool)"}
MIN_BARS = 30
HISTORY_DAYS = 365 * 2 + 7
_SYMBOL = re.compile(r"^[A-Z][A-Z0-9.\-]{0,7}$")


# ---------------------------------------------------------------- universe


class _Tables(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self._depth = 0
        self._cell: list[str] | None = None
        self._row: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._depth += 1
            if "wikitable" in (dict(attrs).get("class") or ""):
                self.tables.append([])
        elif tag == "tr" and self.tables:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None and self.tables:
            if self._row:
                self.tables[-1].append(self._row)
            self._row = None
        elif tag == "table":
            self._depth -= 1

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def parse_symbols(html: str, suffix: str = "") -> list[str]:
    """Symbols from the first wiki table with a 'Symbol' column."""
    p = _Tables()
    p.feed(html)
    for table in p.tables:
        if not table:
            continue
        header = [h.lower() for h in table[0]]
        if "symbol" not in header:
            continue
        col = header.index("symbol")
        out = []
        for row in table[1:]:
            if col < len(row):
                sym = row[col].strip().upper()
                if _SYMBOL.match(sym):
                    out.append(sym + suffix)
        if out:
            return sorted(dict.fromkeys(out))
    return []


@dataclass
class Universe:
    name: str
    tickers: list[str]
    note: str  # where it came from and how old it is


def _cached_lists(store: Store, name: str) -> list[tuple[date, dict]]:
    d = store.path("universe")
    out = []
    if d.is_dir():
        for f in d.glob(f"{name}-*.json"):
            day = parse_date(f.stem[len(name) + 1 :])
            if day:
                out.append((day, json.loads(f.read_text(encoding="utf-8"))))
    return sorted(out, key=lambda x: x[0], reverse=True)


def load_universe(store: Store, name: str, today: date, max_age: int) -> tuple[Universe | None, str | None]:
    title, url = UNIVERSES[name]
    cached = _cached_lists(store, name)
    if cached and (today - cached[0][0]).days < max_age:
        day, rec = cached[0]
        return Universe(name, rec["tickers"], f"{title}: {len(rec['tickers'])} names ({rec['source']}, saved {fmt_day(day)})"), None
    try:
        html = get(url, WIKI_SOURCE, headers=WIKI_HEADERS).text
        tickers = parse_symbols(html, ".TO" if name == "tsx60" else "")
        if not tickers:
            raise DataError(WIKI_SOURCE, f"{title}: no member table found")
    except DataError as e:
        if cached:
            day, rec = cached[0]
            age = (today - day).days
            return Universe(name, rec["tickers"], f"{title}: {len(rec['tickers'])} names from a cache {age} days old ({rec['source']}, saved {fmt_day(day)}); refresh failed: {e}"), None
        return None, f"{title}: {e}"
    rec = {"source": f"{WIKI_SOURCE} {url}", "fetched": today.isoformat(), "tickers": tickers}
    if not read_only():
        store.save_json(f"universe/{name}-{today.isoformat()}.json", rec)
    return Universe(name, tickers, f"{title}: {len(tickers)} names ({WIKI_SOURCE}, fetched {fmt_day(today)})"), None


# ---------------------------------------------------------------- bars cache


def _safe(ticker: str) -> str:
    return re.sub(r"[^A-Za-z0-9.\-]", "_", ticker.upper())


def cached_bars(store: Store, ticker: str) -> list[Bar]:
    by_day: dict[date, Bar] = {}
    for r in store.read(f"bars/{_safe(ticker)}.jsonl"):
        d = date.fromisoformat(r["day"])
        by_day[d] = Bar(datetime.fromisoformat(r["bar_ts"]), d, r["open"], r["high"], r["low"], r["close"], r["volume"])
    return [by_day[d] for d in sorted(by_day)]


def update_bars(store: Store, ticker: str, today: date, now: datetime) -> tuple[list[Bar], str, bool]:
    """(final daily bars, source, whether the network was used). Raises DataError when there's nothing at all."""
    bars = cached_bars(store, ticker)
    bars = [b for b in bars if b.day <= today]
    last = bars[-1].day if bars else None
    if last is not None and last >= today:
        return bars, "cache", False
    start = (last + timedelta(days=1)) if last else today - timedelta(days=HISTORY_DAYS)
    try:
        series = nasdaq.fetch_daily_range(ticker, start, today) if nasdaq.covers(ticker) else yahoo.fetch_chart_range(ticker, start, today)
    except DataError:
        if bars:
            return bars, "cache (refresh failed)", True
        raise
    new = [b for b in series.bars if is_final(series, b, now) and (last is None or b.day > last)]
    if new and not read_only():
        for b in new:
            store.append(f"bars/{_safe(ticker)}.jsonl", {"day": b.day.isoformat(), "bar_ts": iso(b.ts), "open": b.open, "high": b.high, "low": b.low, "close": b.close, "volume": b.volume, "source": series.source}, prefix="bar")
    return bars + new, series.source, True


# ---------------------------------------------------------------- scan


@dataclass
class Match:
    ticker: str
    setup: str
    text: str
    day: date
    context: str


@dataclass
class ScanResult:
    universes: list[Universe]
    scanned: int
    matches: dict[str, list[Match]]
    skipped: dict[str, list[str]] = field(default_factory=dict)  # reason -> tickers
    notes: list[str] = field(default_factory=list)
    sources: set[str] = field(default_factory=set)


def context_line(bars: list[Bar], earnings: str) -> str:
    closes = [b.close for b in bars]
    c = closes[-1]
    bits = []
    for n in (50, 200):
        m = sma(closes, n)
        bits.append(f"{n}-day MA {m:.2f} ({pct(m, c):+.1f}%)" if m else f"{n}-day MA n/a")
    wk = weekly(bars)
    wc = [w.close for w in wk]
    m10 = sma(wc, 10)
    if m10:
        bits.append(f"weekly close {wc[-1]:.2f} {'above' if wc[-1] > m10 else 'below'} the 10-week MA {m10:.2f}")
    bits.append(earnings)
    return " · ".join(bits)


def run(app, universe_names: list[str], setups: list[str], now: datetime, sleep=time.sleep) -> ScanResult:
    cfg: Config = app.cfg
    store: Store = app.store
    today = local(now, "America/New_York").date()
    universes: list[Universe] = []
    notes: list[str] = []
    members: dict[str, None] = {}
    for name in universe_names:
        if name == "watchlist":
            universes.append(Universe("watchlist", list(cfg.watchlist), f"watchlist: {len(cfg.watchlist)} names (config.yaml)"))
            members.update(dict.fromkeys(cfg.watchlist))
            continue
        u, err = load_universe(store, name, today, cfg.scan.universe_max_age_days)
        if u is None:
            notes.append(f"no data from {err}")
            continue
        universes.append(u)
        members.update(dict.fromkeys(u.tickers))

    res = ScanResult(universes, 0, {s: [] for s in setups}, notes=notes)
    throttle = 0 if replaying() else cfg.scan.throttle_seconds
    loaded: dict[str, list[Bar]] = {}
    for t in sorted(members):
        try:
            bars, source, used_net = update_bars(store, t, today, now)
        except DataError as e:
            res.skipped.setdefault(f"no data from {e.source}", []).append(t)
            if throttle:
                sleep(throttle)
            continue
        loaded[t] = bars
        if used_net and throttle:
            sleep(throttle)
        res.sources.add(source)
        if len(bars) < MIN_BARS:
            res.skipped.setdefault(f"fewer than {MIN_BARS} daily bars", []).append(t)
            continue
        res.scanned += 1
        p = Prepared(bars)
        i = len(bars) - 1
        for s in setups:
            text = match(s, p, i, cfg.alerts.relative_volume_flag, cfg.scan)
            if text:
                res.matches[s].append(Match(t, s, text, bars[-1].day, ""))
    for s in setups:
        for m in res.matches[s]:
            m.context = context_line(loaded[m.ticker], _next_earnings(app, m.ticker, today))
    return res


def _next_earnings(app, ticker: str, today: date) -> str:
    sym = app.cfg.underlying(ticker)
    try:
        dates, note = app.earnings(sym)
    except DataError as e:
        return f"next earnings: {e}"
    upcoming = [d for d in dates or [] if d >= today]
    if upcoming:
        return f"next earnings {fmt_day(upcoming[0])} ({note.split(':')[0]})"
    return f"next earnings: none listed ({note.split(':')[0]})" if note else "next earnings: none listed"


def lines(res: ScanResult, setups: list[str], tz: str) -> list[str]:
    out = ["Daily scan (final closes only). " + "; ".join(u.note for u in res.universes) + "."]
    skipped = sum(len(v) for v in res.skipped.values())
    out.append(f"Scanned {res.scanned} names" + (f"; skipped {skipped}: " + "; ".join(f"{len(v)} {k} ({', '.join(v[:8])}{'…' if len(v) > 8 else ''})" for k, v in res.skipped.items()) if skipped else "") + ".")
    for s in setups:
        ms = sorted(res.matches.get(s, []), key=lambda m: m.ticker)
        out.append(f"{TITLES[s]} ({len(ms)}):")
        if not ms:
            out.append("  none")
        for m in ms:
            out.append(f"  {m.ticker} ({fmt_day(m.day)} close): {m.text}")
            out.append(f"    {m.context}")
    out += res.notes
    out.append("Matches are rule matches on daily bars, listed alphabetically; not a ranking. Sources: " + ", ".join(sorted(res.sources)) + " daily bars.")
    out.append(DISCLAIMER)
    return out


def to_dict(res: ScanResult) -> dict:
    return {
        "universes": [{"name": u.name, "count": len(u.tickers), "note": u.note} for u in res.universes],
        "scanned": res.scanned,
        "matches": {s: [{"ticker": m.ticker, "day": m.day.isoformat(), "text": m.text, "context": m.context} for m in sorted(ms, key=lambda m: m.ticker)] for s, ms in res.matches.items()},
        "skipped": res.skipped,
        "notes": res.notes,
    }


ALL_SETUPS = SETUPS
