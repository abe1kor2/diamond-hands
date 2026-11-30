import json
from datetime import date, datetime, timedelta, timezone

import pytest
from helpers import mkbar, mkseries

from diamond_hands import scan as sc
from diamond_hands import setups as su
from diamond_hands.cli import main
from diamond_hands.config import ScanCfg
from diamond_hands.data import nasdaq, yahoo
from diamond_hands.data.http import DataError
from diamond_hands.store import Store

D0 = date(2026, 6, 1)


def bars_from(closes, vols=None, spread=0.5):
    vols = vols or [1_000_000] * len(closes)
    return [mkbar(D0 + timedelta(days=i), c, c + spread, c - spread, c, v) for i, (c, v) in enumerate(zip(closes, vols))]


# ---------------------------------------------------------------- setups


def test_breakout20_needs_volume():
    closes = [100 + (i % 3) for i in range(25)] + [105]
    p = su.Prepared(bars_from(closes, [1_000_000] * 25 + [1_600_000]))
    assert su.breakout20(p, len(closes) - 1, 1.5).startswith("closed 105.00, above the prior 20-day closing high 102.00, on 1.6x")
    p = su.Prepared(bars_from(closes, [1_000_000] * 25 + [1_200_000]))
    assert su.breakout20(p, len(closes) - 1, 1.5) is None


def test_reclaim20_needs_a_rising_ma():
    closes = [100 + i * 0.5 for i in range(22)] + [100, 112]  # dips under the rising MA, then closes back above
    p = su.Prepared(bars_from(closes))
    i = len(closes) - 1
    assert "back above the rising 20-day MA" in su.reclaim20(p, i)
    falling = [120 - i * 0.5 for i in range(22)] + [108, 112]
    assert su.reclaim20(su.Prepared(bars_from(falling)), len(falling) - 1) is None


def test_oversold_bounce():
    closes = [100 - i * 1.5 for i in range(20)] + [72.0]  # a long slide pushes RSI under 30
    bars = bars_from(closes, spread=0.3)
    bars.append(mkbar(D0 + timedelta(days=21), 72.2, 73.5, 72.0, 73.2))  # closes above the prior high 72.30
    p = su.Prepared(bars)
    text = su.oversold_bounce(p, len(bars) - 1)
    assert text and "closed 73.20, above the prior day's high 72.30" in text
    bars[-1] = mkbar(D0 + timedelta(days=21), 72.2, 72.4, 71.8, 72.25)
    assert su.oversold_bounce(su.Prepared(bars), len(bars) - 1) is None


def test_bull_flag():
    base = [100.0] * 20
    pole = [100 + 2.5 * i for i in range(1, 7)]  # +15% in 6 sessions
    flag = [114.5, 115.0, 114.2, 114.8, 114.6, 115.1]
    bars = bars_from(base + pole + flag, spread=1.5)
    text = su.bull_flag(su.Prepared(bars), len(bars) - 1, ScanCfg())
    assert text == "rose 12.5% in 5 sessions to 112.50 (Jun 25), then a 7-session range 112.70–116.60 (1.2x ATR(14) 3.23); last close 115.10"
    wide = bars_from(base + pole + [114, 120, 108, 118, 109, 117], spread=1.5)
    assert su.bull_flag(su.Prepared(wide), len(wide) - 1, ScanCfg()) is None


# ---------------------------------------------------------------- caches


def test_bars_cache_fetches_only_new_sessions(tmp_path, monkeypatch):
    store = Store(tmp_path / "state")
    calls = []

    def fake_range(sym, start, end):
        calls.append((start, end))
        days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
        return mkseries(sym, [mkbar(d, 10, 11, 9, 10) for d in days], "USD")

    monkeypatch.setattr(nasdaq, "fetch_daily_range", fake_range)
    now = datetime(2026, 7, 1, 23, 0, tzinfo=timezone.utc)
    bars, _, used = sc.update_bars(store, "AAA", date(2026, 6, 20), now)
    assert used and calls[0][1] == date(2026, 6, 20) and bars[-1].day == date(2026, 6, 20)
    lines_before = (tmp_path / "state" / "bars" / "AAA.jsonl").read_text().count("\n")
    bars, _, used = sc.update_bars(store, "AAA", date(2026, 6, 23), now)
    assert calls[-1] == (date(2026, 6, 21), date(2026, 6, 23))  # only after the last cached day
    text = (tmp_path / "state" / "bars" / "AAA.jsonl").read_text()
    assert text.count("\n") == lines_before + 3  # appended, never rewritten
    _, source, used = sc.update_bars(store, "AAA", date(2026, 6, 23), now)
    assert not used and source == "cache"


def test_universe_falls_back_to_a_stale_cache(tmp_path, monkeypatch):
    store = Store(tmp_path / "state")
    (tmp_path / "state" / "universe").mkdir()
    (tmp_path / "state" / "universe" / "sp500-2026-11-01.json").write_text(json.dumps({"source": "Wikipedia https://x", "fetched": "2026-11-01", "tickers": ["AAA", "BBB"]}))

    def down(*a, **k):
        raise DataError("Wikipedia", "HTTP 503")

    monkeypatch.setattr(sc, "get", down)
    u, err = sc.load_universe(store, "sp500", date(2026, 11, 30), 7)
    assert err is None and u.tickers == ["AAA", "BBB"]
    assert "from a cache 29 days old" in u.note and "refresh failed: no data from Wikipedia: HTTP 503" in u.note
    u, err = sc.load_universe(store, "tsx60", date(2026, 11, 30), 7)
    assert u is None and err == "S&P/TSX 60: no data from Wikipedia: HTTP 503"
    # a fresh cache is used without fetching
    u, _ = sc.load_universe(store, "sp500", date(2026, 11, 5), 7)
    assert "saved Nov 1" in u.note


def test_parse_member_tables():
    html = (
        '<table class="wikitable"><tr><th>Symbol</th><th>Company</th></tr>'
        "<tr><td><a>RY</a></td><td>Royal Bank</td></tr><tr><td>BBD.B</td><td>Bombardier</td></tr></table>"
    )
    assert sc.parse_symbols(html, ".TO") == ["BBD.B.TO", "RY.TO"]
    assert yahoo.yahoo_symbol("BBD.B.TO") == "BBD-B.TO" and yahoo.yahoo_symbol("BRK.B") == "BRK-B"


# ---------------------------------------------------------------- CLI


def test_cli_scan_watchlist(tmp_path, monkeypatch, capsys):
    p = tmp_path / "config.yaml"
    p.write_text("timezone: America/New_York\nwatchlist: [ZZZ, AAA, BBB]\nscan: {throttle_seconds: 0}\n")
    closes = [100 + (i % 3) for i in range(40)] + [105]
    series = {
        "AAA": bars_from(closes, [1_000_000] * 40 + [2_000_000]),
        "ZZZ": bars_from(closes, [1_000_000] * 40 + [2_000_000]),
        "BBB": bars_from([100.0] * 41),
    }

    def fake_range(sym, start, end):
        if sym not in series:
            raise DataError("Nasdaq", "symbol not found")
        return mkseries(sym, [b for b in series[sym] if start <= b.day <= end], "USD")

    monkeypatch.setattr(nasdaq, "fetch_daily_range", fake_range)
    monkeypatch.setattr(nasdaq, "fetch_earnings", lambda s: (None, "Nasdaq: no upcoming earnings date announced"))
    assert main(["--config", str(p), "--now", "2026-07-15T18:00-04:00", "scan", "--universe", "watchlist", "--setup", "breakout20"]) == 0
    out = capsys.readouterr().out
    i, j = out.index("  AAA (Jul 11 close)"), out.index("  ZZZ (Jul 11 close)")
    assert i < j  # alphabetical, not ranked
    assert "Close above the prior 20-day closing high on heavy volume (2):" in out
    assert "next earnings: none listed (Nasdaq)" in out
    assert "not a ranking" in out
    assert not (tmp_path / "state" / "bars").exists()  # a pinned clock is read-only: nothing cached
