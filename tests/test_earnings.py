from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest

from diamond_hands import cli, earnings as earn
from diamond_hands.cli import main
from diamond_hands.data import nasdaq, yahoo
from diamond_hands.data.http import DataError
from diamond_hands.data.nasdaq import OptionRow, Report
from diamond_hands.models import Bar, Series
from diamond_hands.store import Store

from helpers import mkbar
from test_holdings_quote import fake_quote

ET = earn.ET
REPORT = date(2026, 11, 17)  # a Tuesday


def weekdays_ending(last: date, n: int) -> list[date]:
    out, d = [], last
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


def nvda_like(live_last: bool = True, upto: date = date(2026, 11, 19)) -> Series:
    """260 sessions of steady decline into the report, then the reaction day and one more (live) session."""
    days = weekdays_ending(date(2026, 11, 19), 260)  # [-3] Nov 17, [-2] Nov 18, [-1] Nov 19
    bars = [mkbar(d, 200 - 0.5 * i, 201 - 0.5 * i, 199 - 0.5 * i, 200 - 0.5 * i) for i, d in enumerate(days)]
    bars[-2] = mkbar(days[-2], 74.0, 75.0, 69.0, 70.0, 3_000_000)
    bars[-1] = replace(mkbar(days[-1], 70.5, 72.5, 70.0, 72.0, 500_000), provisional=live_last)
    bars = [b for b in bars if b.day <= upto]
    return Series("NVDA", "Nasdaq", datetime.now(timezone.utc), "USD", "America/New_York", bars, {})


def peer(symbol: str, closes: dict[date, float]) -> Series:
    days = weekdays_ending(date(2026, 11, 19), 30)
    bars = [mkbar(d, 50, 51, 49, closes.get(d, 50.0)) for d in days]
    return Series(symbol, "Nasdaq", datetime.now(timezone.utc), "USD", "America/New_York", bars, {})


# ---------------------------------------------------------------- parsing


def test_parse_reports_newest_first():
    payload = {"data": {"earningsSurpriseTable": {"rows": [
        {"fiscalQtrEnd": "Jul 2026", "dateReported": "8/26/2026", "eps": 2.22, "consensusForecast": "2.09", "percentageSurprise": "6.22"},
        {"fiscalQtrEnd": "Oct 2026", "dateReported": "11/17/2026", "eps": 2.68, "consensusForecast": "2.47", "percentageSurprise": "8.5"},
        {"fiscalQtrEnd": "bad", "dateReported": "N/A"},
    ]}}}
    reports = nasdaq.parse_reports(payload)
    assert [r.reported for r in reports] == [REPORT, date(2026, 8, 26)]
    assert (reports[0].eps, reports[0].consensus, reports[0].surprise_pct) == (2.68, 2.47, 8.5)


def test_parse_chain_uses_group_dates_and_skips_blanks():
    payload = {"data": {"table": {"rows": [
        {"expirygroup": "November 20, 2026", "strike": None},
        {"expirygroup": "", "expiryDate": "Nov 20", "strike": "152.50", "c_Bid": "3.75", "c_Ask": "3.80", "c_Last": "3.78",
         "p_Bid": "1.67", "p_Ask": "1.70", "p_Last": "--"},
        {"expirygroup": "", "expiryDate": "Nov 20", "strike": None},
    ]}}}
    (row,) = nasdaq.parse_chain(payload)
    assert row.expiry == date(2026, 11, 20) and row.strike == 152.5
    assert (row.call_bid, row.call_ask, row.put_last) == (3.75, 3.80, None)


def test_parse_ext_session_reads_session_date():
    data = {
        "lastUpdateInfo": ["Data last updated Nov 17, 2026 08:00 PM ET.", "This page will resume updating on Nov 18, 2026 04:00 PM ET."],
        "infoTable": {"rows": [{"consolidated": "$151.9", "volume": "25,347,895", "highPrice": "$154.55 (04:04:56 PM)", "lowPrice": "$149.88 (04:57:28 PM)"}]},
    }
    x = nasdaq.parse_ext_session("after-hours", data)
    assert x.day == REPORT and (x.last, x.high, x.low, x.volume) == (151.9, 154.55, 149.88, 25347895)
    assert x.text() == "after-hours last $151.9, volume 25,347,895, high $154.55 (04:04:56 PM), low $149.88 (04:57:28 PM) (Nov 17, 2026 08:00 PM ET)"
    assert nasdaq.parse_ext_session("pre-market", {"infoTable": {"rows": []}}) is None


# ---------------------------------------------------------------- expected move


CHAIN = [
    OptionRow(date(2026, 11, 20), 150.0, 5.50, 5.60, 5.56, 0.94, 0.96, 0.96),
    OptionRow(date(2026, 11, 20), 152.5, 3.75, 3.80, 3.78, 1.67, 1.70, 1.69),
    OptionRow(date(2026, 11, 20), 155.0, 2.38, 2.41, 2.39, 2.79, 2.82, 2.80),
    OptionRow(date(2026, 11, 27), 152.5, None, None, 5.00, 3.00, 3.10, 3.05),
]
AT = datetime(2026, 11, 17, 20, 0, tzinfo=timezone.utc)  # 3:00 PM ET


def test_straddle_takes_first_covering_expiry_and_nearest_strike():
    em = earn.straddle("NVDA", CHAIN, 152.2, date(2026, 11, 18), AT, "test")
    assert (em.expiry, em.strike, em.basis) == (date(2026, 11, 20), 152.5, "bid/ask mids")
    assert em.straddle == pytest.approx(3.775 + 1.685)
    assert f"{em.pct:.1f}" == "3.6"
    assert "±3.6% (±$5.46) by the Fri Nov 20, 2026 expiry" in em.line("America/New_York")


def test_straddle_falls_back_to_last_trade_per_leg():
    em = earn.straddle("NVDA", CHAIN, 152.2, date(2026, 11, 21), AT, "test")
    assert em.expiry == date(2026, 11, 27) and em.call == 5.00 and em.basis == "call last trade, put bid/ask mid"
    assert earn.straddle("NVDA", CHAIN, 152.2, date(2026, 12, 1), AT, "test") is None


def test_first_expiry_for_report_timing():
    assert earn.first_expiry_for(REPORT, "after-close") == date(2026, 11, 18)
    assert earn.first_expiry_for(REPORT, "before-open") == REPORT
    assert earn.first_expiry_for(REPORT, None) == date(2026, 11, 18)
    assert earn.timing_from_note("Nasdaq: Nov 17 after market close") == "after-close"


def test_snapshot_before_respects_cutoff_and_expiry():
    em = earn.straddle("NVDA", CHAIN, 152.2, date(2026, 11, 18), AT, "test")
    late = replace(em, at=datetime(2026, 11, 17, 22, 0, tzinfo=timezone.utc))  # 5 PM ET, after the report
    short = replace(em, expiry=REPORT, at=datetime(2026, 11, 16, 20, 0, tzinfo=timezone.utc))  # expires before the reaction
    records = [r.record() for r in (em, late, short)]
    assert earn.snapshot_before(records, "nvda", REPORT, "after-close") == em
    # Before the open: only the Nov 16 snapshot predates 9:30 AM, and its same-day expiry covers that session
    assert earn.snapshot_before(records, "NVDA", REPORT, "before-open") == short
    assert earn.snapshot_before(records[:2], "NVDA", REPORT, "before-open") is None


# ---------------------------------------------------------------- reaction


def test_reaction_after_close():
    r = earn.reaction(nvda_like(), REPORT, "after-close")
    assert r.pre_close == 71.5 and r.reaction_day == date(2026, 11, 18)
    assert r.reaction_pct == pytest.approx((70.0 / 71.5 - 1) * 100)
    context, session, since = r.lines
    assert context == "Before the report: closed 71.50 on Tue Nov 17, 2026, -12.8% over the prior 21 sessions (from 82.00 on Oct 19); lowest close in 52 weeks."
    assert session == (
        "First session after the report, Wed Nov 18, 2026: open 74.00 (+3.5% vs prior close 71.50), high 75.00, low 69.00, "
        "close 70.00 (-2.1%), volume 3.0x the 20-day average"
    )
    assert since == "Since the report: last 72.00 on Thu Nov 19, 2026 (live), +0.7% vs the pre-report close 71.50."


def test_reaction_live_session_and_before_open():
    r = earn.reaction(nvda_like(upto=date(2026, 11, 18)), date(2026, 11, 18), "before-open")
    assert r.pre_close == 71.5 and r.reaction_day == date(2026, 11, 18) and len(r.lines) == 2


def test_reaction_not_traded_yet():
    r = earn.reaction(nvda_like(upto=REPORT), REPORT, "after-close")
    assert r.lines[-1] == "First session after the report: not traded yet." and r.reaction_pct is None


def test_reaction_unknown_timing_shows_both_sessions():
    r = earn.reaction(nvda_like(), REPORT, None)
    assert r.pre_close == 72.0 and r.reaction_day is None  # Nov 16 close
    assert r.lines[1].startswith("The source doesn't say")
    assert r.lines[2].startswith("Report day Tue Nov 17, 2026:") and r.lines[3].startswith("Next session Wed Nov 18, 2026:")
    assert r.lines[4].startswith("Since the report: last 72.00")


def test_peer_changes():
    s = peer("AMD", {date(2026, 11, 17): 50.0, date(2026, 11, 18): 51.0, date(2026, 11, 19): 50.5})
    assert earn.day_change(s, date(2026, 11, 18)) == (pytest.approx(2.0), False)
    assert earn.change_since(s, REPORT) == (pytest.approx(1.0), date(2026, 11, 19), False)
    assert earn.change_since(s, date(2026, 11, 19)) is None


def test_session_table_shows_every_session_and_caps_rows():
    nvda = nvda_like()
    amd = peer("AMD", {REPORT: 50.0, date(2026, 11, 18): 51.0, date(2026, 11, 19): 50.5})
    lines = earn.session_table([[nvda], [amd], []], REPORT)
    assert lines[1:3] == ["  Nov 18: NVDA -2.1% | AMD +2.0%", "  Nov 19 (live): NVDA +2.9% | AMD -1.0%"]
    assert lines[-1] == "Since the pre-report close (Nov 17): NVDA +0.7% | AMD +1.0%"

    capped = earn.session_table([[nvda]], date(2026, 11, 10), max_rows=3)
    assert capped[1] == "  (4 earlier sessions not shown)" and capped[2].startswith("  Nov 17:")
    assert earn.session_table([[nvda]], date(2026, 11, 19)) == []


# ---------------------------------------------------------------- CLI


@pytest.fixture
def offline(tmp_path, monkeypatch):
    p = tmp_path / "config.yaml"
    p.write_text("timezone: America/New_York\n")

    def no_network(*a, **k):
        raise DataError("test", "offline")

    for name in ("fetch_quote", "fetch_chart", "fetch_calendar"):
        monkeypatch.setattr(yahoo, name, no_network)
    monkeypatch.setattr(nasdaq, "fetch_quote", fake_quote)
    series = {
        "NVDA": nvda_like(),
        "AMD": peer("AMD", {REPORT: 50.0, date(2026, 11, 18): 51.0, date(2026, 11, 19): 50.5}),
        "SPY": peer("SPY", {REPORT: 50.0, date(2026, 11, 18): 50.25, date(2026, 11, 19): 50.0}),
    }
    monkeypatch.setattr(nasdaq, "fetch_daily", lambda s, *a, **k: series[s] if s in series else no_network())
    monkeypatch.setattr(nasdaq, "fetch_reports", lambda s: [Report("Oct 2026", REPORT, 2.68, 2.47, 8.5)])
    monkeypatch.setattr(nasdaq, "report_timing", lambda s, d: None)
    monkeypatch.setattr(nasdaq, "extended_sessions", lambda s: [
        nasdaq.ExtSession("after-hours", REPORT, 75.0, 76.0, 70.0, 1e6, {"consolidated": "$75.00", "volume": "1,000,000", "highPrice": "$76", "lowPrice": "$70"}, "Nov 17, 2026 08:00 PM ET"),
        nasdaq.ExtSession("pre-market", date(2026, 11, 19), 71.0, 71.5, 70.5, 1e5, {"consolidated": "$71.00"}, ""),
    ])
    monkeypatch.setattr(nasdaq, "fetch_earnings", lambda s: ([date(2026, 11, 20)], "Nasdaq: Nov 20 after market close"))
    monkeypatch.setattr(nasdaq, "fetch_chain", lambda s, start: CHAIN)
    monkeypatch.setattr(cli, "_market_today", lambda: REPORT)
    return p


def test_cli_reaction(offline, capsys):
    em = earn.straddle("NVDA", CHAIN, 152.2, date(2026, 11, 18), AT, "test")
    Store(offline.parent / "state").append("expected_moves.jsonl", em.record(), "em")
    assert main(["--config", str(offline), "reaction", "NVDA", "--timing", "after-close", "--peers", "AMD,NVDA"]) == 0
    out = capsys.readouterr().out
    assert "Report: Tue Nov 17, 2026, after the close (--timing). Fiscal quarter Oct 2026: EPS 2.68 vs consensus 2.47 (+8.5% surprise)." in out
    assert "After-hours Tue Nov 17, 2026: after-hours last $75.00" in out and "+4.9% vs the Nov 17 close 71.50." in out
    assert "Pre-market" not in out  # Nov 19 pre-market is not the first session after the report
    assert (
        "Session by session, close vs prior close:\n"
        "  Nov 18: NVDA -2.1% | AMD +2.0% | SPY +0.5%\n"
        "  Nov 19 (live): NVDA +2.9% | AMD -1.0% | SPY -0.5%\n"
        "Since the pre-report close (Nov 17): NVDA +0.7% | AMD +1.0% | SPY +0.0%\n"
    ) in out
    assert "Options before the report: ±3.6% by the Nov 20 expiry (152.5 straddle 5.46, saved Nov 17 3:00 PM EST); the first session moved -2.1%" in out


def test_cli_reaction_unknown_timing_without_snapshot(offline, capsys):
    assert main(["--config", str(offline), "reaction", "NVDA"]) == 0
    out = capsys.readouterr().out
    assert "Report: Tue Nov 17, 2026, time of day not supplied. Fiscal quarter" in out
    assert "Options before the report: no saved snapshot" in out


def test_cli_expected_move_saves_snapshot(offline, capsys):
    assert main(["--config", str(offline), "expected-move", "NVDA"]) == 0
    out = capsys.readouterr().out
    assert "by the Fri Nov 27, 2026 expiry" in out  # Nov 20 after-close report: the Nov 20 expiry ends before it
    assert "Covers earnings Fri Nov 20, 2026, after the close" in out
    (rec,) = Store(offline.parent / "state").read("expected_moves.jsonl")
    assert rec["ticker"] == "NVDA" and rec["expiry"] == "2026-11-27"
