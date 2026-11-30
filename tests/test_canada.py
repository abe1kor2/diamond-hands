import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest
import replay_scenario as rs

from diamond_hands import events as ev
from diamond_hands.cli import main
from diamond_hands.data import nasdaq, yahoo
from diamond_hands.data.http import DataError

ET = ZoneInfo("America/New_York")


# ---------------------------------------------------------------- TSX holidays


def test_tsx_holidays_match_published_lists():
    # TSX's published holiday lists, read from https://www.tsx.com/en/trading/calendars-and-trading-hours/calendar
    # (Canadian holidays; Christmas Eve is listed there as a 1:00 PM close, not a full closure)
    assert sorted(ev.tsx_holidays(2026)) == [
        date(2026, 1, 1), date(2026, 2, 16), date(2026, 4, 3), date(2026, 5, 18), date(2026, 7, 1), date(2026, 8, 3),
        date(2026, 9, 7), date(2026, 10, 12), date(2026, 12, 25), date(2026, 12, 28),
    ]
    assert sorted(ev.tsx_holidays(2027)) == [
        date(2027, 1, 1), date(2027, 2, 15), date(2027, 3, 26), date(2027, 5, 24), date(2027, 7, 1), date(2027, 8, 2),
        date(2027, 9, 6), date(2027, 10, 11), date(2027, 12, 27), date(2027, 12, 28),
    ]
    assert ev.tsx_holidays(2026)[date(2026, 12, 28)] == "Boxing Day (observed)"
    assert ev.tsx_holidays(2027)[date(2027, 12, 27)] == "Christmas Day (observed)"


def test_tsx_weekend_rules():
    assert date(2023, 7, 3) in ev.tsx_holidays(2023)  # Canada Day on a Saturday moves to Monday
    assert date(2022, 1, 3) in ev.tsx_holidays(2022)  # so does New Year's Day (NYSE doesn't make that one up)
    assert {date(2022, 12, 26), date(2022, 12, 27)} <= set(ev.tsx_holidays(2022))  # Christmas on a Sunday


def test_tsx_early_closes_only_for_published_years():
    assert ev.tsx_early_closes(2026) == {date(2026, 12, 24): "Christmas Eve"}
    assert ev.tsx_early_closes(2028) is None
    assert "not covered for 2028" in ev.tsx_early_close_gap(date(2028, 1, 1), date(2028, 1, 5))
    assert ev.tsx_early_close_gap(date(2026, 12, 1), date(2026, 12, 31)) is None


# ---------------------------------------------------------------- market open


@pytest.mark.parametrize(
    "market, at, is_open, words",
    [
        ("NYSE", datetime(2026, 11, 26, 11, 0, tzinfo=ET), False, "Thanksgiving Day"),
        ("TSX", datetime(2026, 11, 26, 11, 0, tzinfo=ET), True, "TSX open until 4:00 PM ET"),
        ("NYSE", datetime(2026, 11, 27, 14, 0, tzinfo=ET), False, "closed early at 1:00 PM ET (day after Thanksgiving)"),
        ("NYSE", datetime(2026, 11, 27, 12, 0, tzinfo=ET), True, "open until 1:00 PM ET"),
        ("TSX", datetime(2026, 11, 27, 14, 0, tzinfo=ET), True, "TSX open until 4:00 PM ET"),
        ("NYSE", datetime(2026, 11, 25, 11, 0, tzinfo=ET), True, "NYSE open until 4:00 PM ET"),
        ("NYSE", datetime(2026, 11, 25, 9, 0, tzinfo=ET), False, "opens 9:30 AM ET"),
        ("NYSE", datetime(2026, 11, 25, 16, 0, tzinfo=ET), False, "closed at 4:00 PM ET"),
        ("TSX", datetime(2026, 12, 24, 13, 30, tzinfo=ET), False, "closed early at 1:00 PM ET (Christmas Eve)"),
        ("TSX", datetime(2028, 12, 22, 11, 0, tzinfo=ET), True, "TSX early closes not covered for 2028"),
    ],
)
def test_market_status(market, at, is_open, words):
    ok, why = ev.market_status(market, at)
    assert ok is is_open and words in why


def test_cli_market_open_exit_codes(tmp_path, capsys):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("timezone: America/St_Johns\nmarkets: [TSX, NYSE]\n")
    base = ["--config", str(cfg)]
    assert main(base + ["--now", "2026-11-26T12:00-03:30", "market-open", "--market", "NYSE"]) == 1
    assert main(base + ["--now", "2026-11-26T12:00-03:30", "market-open", "--market", "TSX"]) == 0
    assert main(base + ["--now", "2026-11-26T12:00-03:30", "market-open"]) == 0  # any configured market open
    assert main(base + ["--now", "2026-11-27T14:00-05:00", "market-open", "--market", "NYSE"]) == 1
    assert main(base + ["--now", "2026-11-25T11:00-05:00", "market-open", "--market", "NYSE"]) == 0
    capsys.readouterr()
    assert main(base + ["--now", "2026-11-28T11:00-05:00", "market-open", "--quiet"]) == 1
    assert capsys.readouterr().out == ""


# ---------------------------------------------------------------- calendar for a Canadian trader


@pytest.fixture
def ca_cfg(tmp_path, monkeypatch):
    p = tmp_path / "config.yaml"
    p.write_text("timezone: America/St_Johns\nbase_currency: CAD\nwatchlist: [RY.TO]\naliases: {MCD.NE: MCD}\n")

    def no_network(*a, **k):
        raise DataError("test", "offline")

    for name in ("fetch_quote", "fetch_chart"):
        monkeypatch.setattr(yahoo, name, no_network)
    monkeypatch.setattr(nasdaq, "fetch_econ_day", lambda d: [])
    return p


def test_calendar_shows_tsx_holidays_and_published_early_close(ca_cfg, monkeypatch, capsys):
    monkeypatch.setattr(yahoo, "fetch_calendar", lambda s: yahoo.Calendar(s, [], None, yahoo.CAL_SOURCE, datetime(2026, 12, 23, tzinfo=ET)))
    assert main(["--config", str(ca_cfg), "--now", "2026-12-24T09:00-05:00", "calendar", "--days", "5", "--no-macro"]) == 0
    out = capsys.readouterr().out
    assert "Thu Dec 24\n   2:30 PM  NYSE closes early, 1:00 PM ET (Christmas Eve) [NYSE holiday rules]\n   2:30 PM  TSX closes early, 1:00 PM ET (Christmas Eve) [TSX published calendar]" in out
    assert "TSX closed: Christmas Day [TSX holiday rules]" in out and "NYSE closed: Christmas Day [NYSE holiday rules]" in out
    assert "Mon Dec 28\n            TSX closed: Boxing Day (observed) [TSX holiday rules]" in out
    assert "TSX holidays: not built" not in out


def test_canadian_ex_dividend_from_yahoo_calendar(ca_cfg, monkeypatch, capsys):
    cal = yahoo.Calendar("RY.TO", [], date(2027, 1, 26), yahoo.CAL_SOURCE, datetime(2026, 12, 23, tzinfo=ET), date(2027, 2, 24))
    monkeypatch.setattr(yahoo, "fetch_calendar", lambda s: cal)
    assert main(["--config", str(ca_cfg), "--now", "2027-01-20T10:00-05:00", "calendar", "--days", "10", "--no-macro"]) == 0
    out = capsys.readouterr().out
    assert "RY.TO ex-dividend, paid Feb 24 (watchlist) [Yahoo Finance calendar]" in out
    assert "$" not in out.split("RY.TO ex-dividend")[1].split("\n")[0]  # Yahoo gives no amount, so none is shown
    assert "Yahoo Finance calendar (the ex-dividend date Yahoo lists; it gives no amount)" in out


def test_past_yahoo_ex_dividend_is_not_shown(ca_cfg, monkeypatch, capsys):
    cal = yahoo.Calendar("RY.TO", [], date(2026, 10, 27), yahoo.CAL_SOURCE, datetime(2026, 12, 23, tzinfo=ET))
    monkeypatch.setattr(yahoo, "fetch_calendar", lambda s: cal)
    assert main(["--config", str(ca_cfg), "--now", "2026-12-01T10:00-05:00", "calendar", "--days", "5", "--no-macro"]) == 0
    assert "ex-dividend" not in capsys.readouterr().out


def test_cdr_alias_takes_events_from_the_underlying(tmp_path, capsys):
    cfg = rs.make_home(tmp_path / "home")
    capsys.readouterr()
    assert rs.replay(cfg, "2026-11-27", ["calendar", "NVDA.NE", "--days", "10", "--no-macro"]) == 0
    out = capsys.readouterr().out
    assert "NVDA.NE (via NVDA) ex-dividend, $0.25, paid Dec 23 (watchlist) [Nasdaq dividends]" in out
    assert "NVDA.NE via NVDA (Nasdaq: no upcoming earnings date announced)" in out


def test_close_check_json_has_tomorrow(tmp_path, capsys):
    cfg = rs.make_home(tmp_path / "home")
    capsys.readouterr()
    assert rs.replay(cfg, "2026-11-25", ["close-check", "--dry-run", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    days = {(e["day"], e["text"]) for e in data["tomorrow"]["events"]}
    assert ("2026-11-26", "NYSE closed: Thanksgiving Day") in days
    assert ("2026-11-25", "US GDP") in days
    assert (data["tomorrow"]["start"], data["tomorrow"]["end"]) == ("2026-11-25", "2026-11-26")
