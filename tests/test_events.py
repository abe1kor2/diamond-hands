from datetime import date, time

import pytest

from diamond_hands import cli, events as ev
from diamond_hands.cli import main
from diamond_hands.data import centralbanks, nasdaq, yahoo
from diamond_hands.data.centralbanks import Meeting
from diamond_hands.data.http import DataError
from diamond_hands.data.nasdaq import Dividend, EconRow
from diamond_hands.plans import Plan, PlanBook
from diamond_hands.store import Store

TZ = "America/St_Johns"
START = date(2026, 11, 30)  # a Monday


def plan(ticker: str, status: str = "open", out_by: date | None = None, account: str = "real") -> Plan:
    return Plan(f"plan-{ticker}-{account}", account, ticker, status=status, entry=100.0, stop=92.0, t1=111.0, out_by=out_by, shares=10)


# ---------------------------------------------------------------- holidays


def test_easter():
    assert ev.easter(2025) == date(2025, 4, 20)
    assert ev.easter(2026) == date(2026, 4, 5)
    assert ev.easter(2027) == date(2027, 3, 28)


def test_nyse_holidays_match_published_lists():
    # NYSE's published 2026 and 2027 holidays
    assert sorted(ev.nyse_holidays(2026)) == [
        date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3), date(2026, 5, 25), date(2026, 6, 19),
        date(2026, 7, 3), date(2026, 9, 7), date(2026, 11, 26), date(2026, 12, 25),
    ]
    assert sorted(ev.nyse_holidays(2027)) == [
        date(2027, 1, 1), date(2027, 1, 18), date(2027, 2, 15), date(2027, 3, 26), date(2027, 5, 31), date(2027, 6, 18),
        date(2027, 7, 5), date(2027, 9, 6), date(2027, 11, 25), date(2027, 12, 24),
    ]
    assert ev.nyse_holidays(2026)[date(2026, 7, 3)] == "Independence Day (observed)"
    # Jan 1 2022 was a Saturday: not made up on Dec 31 2021
    assert date(2021, 12, 31) not in ev.nyse_holidays(2021) and date(2022, 1, 1) not in ev.nyse_holidays(2022)


def test_nyse_early_closes():
    assert sorted(ev.nyse_early_closes(2025)) == [date(2025, 7, 3), date(2025, 11, 28), date(2025, 12, 24)]
    assert sorted(ev.nyse_early_closes(2026)) == [date(2026, 11, 27), date(2026, 12, 24)]  # Jul 3 is the holiday
    assert sorted(ev.nyse_early_closes(2027)) == [date(2027, 11, 26)]  # Dec 24 is the holiday


def test_market_events_inside_window_only():
    out = ev.market_events(date(2026, 12, 20), date(2027, 1, 2))
    assert [(e.day, e.text) for e in out] == [
        (date(2026, 12, 25), "NYSE closed: Christmas Day"),
        (date(2026, 12, 24), "NYSE closes early, 1:00 PM ET (Christmas Eve)"),
        (date(2027, 1, 1), "NYSE closed: New Year's Day"),
    ]


# ---------------------------------------------------------------- Nasdaq rows


def test_parse_econ_reads_times_and_null_days():
    payload = {"data": {"rows": [
        {"gmt": "08:30", "country": "United States", "eventName": "Nonfarm  Payrolls"},
        {"gmt": "24H", "country": "India", "eventName": "HSBC India Services PMI"},
        {"gmt": "", "country": "Canada", "eventName": ""},
    ]}}
    rows = nasdaq.parse_econ(payload, date(2026, 12, 4))
    assert rows == [
        EconRow(date(2026, 12, 4), time(8, 30), "United States", "Nonfarm Payrolls"),
        EconRow(date(2026, 12, 4), None, "India", "HSBC India Services PMI"),
    ]
    assert nasdaq.parse_econ({"data": None}, date(2026, 12, 22)) is None


def test_fetch_econ_day_asks_for_the_next_date(monkeypatch):
    seen = {}

    def fake_json(path, params, what):
        seen.update(params)
        return {"data": {"rows": []}}

    monkeypatch.setattr(nasdaq, "_json", fake_json)
    assert nasdaq.fetch_econ_day(date(2026, 12, 4)) == []
    assert seen == {"date": "2026-12-05"}


def test_parse_dividends():
    payload = {"data": {"dividends": {"rows": [
        {"exOrEffDate": "08/10/2026", "type": "Cash", "amount": "$0.27", "declarationDate": "07/30/2026", "paymentDate": "08/13/2026"},
        {"exOrEffDate": "11/12/2026", "type": "Cash", "amount": "$0.27", "declarationDate": "11/02/2026", "paymentDate": "11/16/2026"},
        {"exOrEffDate": "N/A", "type": "Cash", "amount": "$0.25"},
    ]}}}
    divs = nasdaq.parse_dividends(payload)
    assert [d.ex_date for d in divs] == [date(2026, 11, 12), date(2026, 8, 10)]
    assert divs[0] == Dividend(date(2026, 11, 12), 0.27, date(2026, 11, 16), date(2026, 11, 2), "Cash")


# ---------------------------------------------------------------- releases


def econ(day: date, hhmm: str | None, country: str, name: str) -> EconRow:
    return EconRow(day, time.fromisoformat(hhmm) if hhmm else None, country, name)


def test_key_releases_group_and_filter():
    d = date(2026, 12, 10)
    rows = [
        econ(d, "08:30", "United States", "CPI"),
        econ(d, "08:30", "United States", "CPI"),
        econ(d, "08:30", "United States", "Core CPI"),
        econ(d, "11:00", "United States", "Cleveland CPI"),
        econ(d, "08:30", "Canada", "CPI"),
        econ(date(2026, 12, 9), "14:00", "United States", "Fed Interest Rate Decision"),
        econ(date(2026, 12, 9), "14:00", "United States", "FOMC Statement"),
        econ(date(2026, 12, 9), "14:30", "United States", "FOMC Press Conference"),
    ]
    out = ev.key_releases(rows, [ev.US])
    assert sorted((e.day, e.text, e.at.time()) for e in out) == [
        (date(2026, 12, 9), "US Fed press conference", time(14, 30)),
        (date(2026, 12, 9), "US Fed rate decision", time(14, 0)),
        (date(2026, 12, 10), "US CPI", time(8, 30)),
    ]
    assert "Canada CPI" in [e.text for e in ev.key_releases(rows, [ev.US, ev.CANADA])]


def test_conflicting_listed_times_stay_untimed_and_are_all_shown():
    # Nasdaq listed the Jan 27, 2027 decision at 1:00 PM and the FOMC statement at 2:00 PM.
    d = date(2027, 1, 27)
    rows = [econ(d, "13:00", "United States", "Fed Interest Rate Decision"),
            econ(d, "14:00", "United States", "FOMC Statement")]
    (fed,) = ev.key_releases(rows, [ev.US])
    assert fed.at is None and [t.time() for t in fed.times] == [time(13, 0), time(14, 0)]
    (merged,) = ev.merge_official([fed], ev.central_bank_events([FED_DEC, FED_JAN], date(2027, 1, 1), d))
    assert merged.times == fed.times
    lines = ev.render([merged], d, d, "America/New_York")
    assert lines[2] == ("            US Fed rate decision (meeting Jan 26 to 27)"
                        " (time unclear: listed at 1:00 PM and 2:00 PM) [Nasdaq economic calendar; Federal Reserve FOMC calendar]")
    assert merged.to_dict("America/New_York")["conflicting_times"] == ["1:00 PM EST", "2:00 PM EST"]


def test_econ_date_check():
    thursday, wednesday, friday = date(2026, 12, 3), date(2026, 11, 25), date(2026, 12, 4)
    claims = lambda d: [econ(d, "08:30", "United States", "Initial Jobless Claims")]
    assert ev.econ_date_check({thursday: claims(thursday), wednesday: claims(wednesday), date(2026, 12, 22): None}) is None
    warn = ev.econ_date_check({friday: claims(friday)})
    assert "jobless claims on Fri Dec 4" in warn and "off by one" in warn


def test_missing_econ_days_separates_holes_from_the_horizon():
    listed = [date(2026, 12, 8), date(2026, 12, 10)]
    missing = [date(2026, 12, 7), date(2026, 12, 9), date(2026, 12, 11)]
    assert ev.missing_econ_days(missing, listed) == [
        "Nasdaq economic calendar returned no listing for Mon Dec 7, Wed Dec 9; key releases on those days may be missing.",
        "Nasdaq economic calendar: no listings from Fri Dec 11 on.",
    ]
    assert ev.missing_econ_days([], listed) == []
    assert ev.missing_econ_days([date(2026, 12, 7)], []) == ["Nasdaq economic calendar: no listings from Mon Dec 7 on."]


# ---------------------------------------------------------------- central-bank schedules

FED_PAGE = """
<div class="panel-heading"><h4><a id="42828">2026 FOMC Meetings</a></h4></div>
<div class="fomc-meeting__month col-xs-5"><strong>October</strong></div>
<div class="fomc-meeting__date col-xs-4">27-28</div>
<div class="fomc-meeting__month col-xs-5"><strong>December</strong></div>
<div class="fomc-meeting__date col-xs-4">8-9*</div>
<div class="panel-heading"><h4><a id="42827">2024 FOMC Meetings</a></h4></div>
<div class="fomc-meeting__month col-xs-5"><strong>Apr/May</strong></div>
<div class="fomc-meeting__date col-xs-4">30-1</div>
<div class="fomc-meeting__month col-xs-5"><strong>August</strong></div>
<div class="fomc-meeting__date col-xs-4 col-lg-2">22 (notation vote)</div>
"""
BOC_PAGE = """
<table><caption>Schedule for 2026
</caption><tbody>
<tr>
<td>December 9</td>
<td><a href="x">Interest rate announcement</a></td>
</tr></tbody></table>
<table><caption>Schedule for 2027
</caption><tbody>
<tr>
<td>January&nbsp;27</td>
<td>Interest rate announcement and <em>Monetary Policy Report</em></td>
</tr>
<tr>
<td>February&nbsp;3</td>
<td>Financial System Review</td>
</tr></tbody></table>
"""
FED_OCT = Meeting("Fed", date(2026, 10, 28), date(2026, 10, 27), "", centralbanks.FED_SOURCE)
FED_DEC = Meeting("Fed", date(2026, 12, 9), date(2026, 12, 8), "with economic projections", centralbanks.FED_SOURCE)
FED_JAN = Meeting("Fed", date(2027, 1, 27), date(2027, 1, 26), "", centralbanks.FED_SOURCE)


def test_parse_fomc_takes_the_decision_day_and_skips_notation_votes():
    assert centralbanks.parse_fomc(FED_PAGE) == [
        Meeting("Fed", date(2024, 5, 1), date(2024, 4, 30), "", centralbanks.FED_SOURCE),
        FED_OCT,
        FED_DEC,
    ]


def test_parse_boc_reads_announcements_only():
    assert centralbanks.parse_boc(BOC_PAGE) == [
        Meeting("BoC", date(2026, 12, 9), date(2026, 12, 9), "", centralbanks.BOC_SOURCE),
        Meeting("BoC", date(2027, 1, 27), date(2027, 1, 27), "with the Monetary Policy Report", centralbanks.BOC_SOURCE),
    ]


def test_central_bank_events_mark_unconfirmed_fed_dates():
    out = ev.central_bank_events([FED_OCT, FED_DEC, FED_JAN], START, date(2027, 1, 31))
    assert [(e.day, e.text, e.at) for e in out] == [
        (date(2026, 12, 9), "US Fed rate decision (meeting Dec 8 to 9, with economic projections)", None),
        (date(2027, 1, 27), "US Fed rate decision (meeting Jan 26 to 27, date tentative until the Dec 9 meeting confirms it)", None),
    ]
    # once the Dec 9 meeting has happened, the January date is confirmed
    (jan,) = ev.central_bank_events([FED_OCT, FED_DEC, FED_JAN], date(2026, 12, 10), date(2027, 1, 31))
    assert "tentative" not in jan.text


def test_merge_official_keeps_nasdaq_time_and_fills_dropped_days():
    nasdaq_fed = ev.key_releases([econ(date(2026, 12, 9), "14:00", "United States", "Fed Interest Rate Decision")], [ev.US])
    official = ev.central_bank_events([FED_OCT, FED_DEC], START, date(2026, 12, 13))
    (merged,) = ev.merge_official(nasdaq_fed, official)
    assert merged.at.time() == time(14, 0)
    assert merged.text == "US Fed rate decision (meeting Dec 8 to 9, with economic projections)"
    assert merged.source == "Nasdaq economic calendar; Federal Reserve FOMC calendar"
    (alone,) = ev.merge_official([], official)  # Nasdaq returned no listing for Dec 9
    assert alone.at is None and alone.source == "Federal Reserve FOMC calendar"


# ---------------------------------------------------------------- tickers and plans


def test_relation():
    d = date(2026, 12, 9)
    assert ev.relation(d, [plan("NVDA", out_by=date(2026, 12, 18))], False) == "inside your hold, out by Dec 18"
    assert ev.relation(d, [plan("NVDA", out_by=date(2026, 12, 4))], False) == "after your out-by date, Dec 4"
    assert ev.relation(d, [plan("NVDA")], True) == "position, no out-by date"
    assert ev.relation(d, [plan("NVDA", "pending", account="paper")], True) == "paper pending idea"
    assert ev.relation(d, [], True) == "watchlist"
    assert ev.relation(d, [], False) == ""


def test_earnings_events():
    (e,) = ev.earnings_events("AVGO", [date(2026, 12, 9)], "after-close", "Nasdaq earnings date", True, START, [], True)
    assert (e.day, e.text, e.note) == (date(2026, 12, 9), "AVGO earnings, after the close (expected date)", "watchlist")
    (e,) = ev.earnings_events("X.TO", [date(2027, 1, 27), date(2027, 2, 2)], None, "Yahoo Finance calendar", False, START, [], False)
    assert e.text == "X.TO earnings expected between Jan 27 and Feb 2"
    assert ev.earnings_events("NVDA", [date(2026, 11, 20)], "after-close", "Nasdaq", True, START, [], False) == []


def test_dividend_events_skip_past_ex_dates():
    divs = [Dividend(date(2026, 12, 7), 0.27, date(2026, 12, 10), None, "Cash"), Dividend(date(2026, 11, 12), 0.27, None, None, "Cash")]
    (e,) = ev.dividend_events("AAPL", divs, START, [plan("AAPL", out_by=date(2027, 1, 8))], False)
    assert e.text == "AAPL ex-dividend, $0.27, paid Dec 10" and e.note == "inside your hold, out by Jan 8"


def test_outby_events():
    plans = [
        plan("NVDA", out_by=date(2026, 12, 11)),
        plan("AMD", out_by=date(2026, 11, 20)),
        plan("TSM", "pending", out_by=date(2026, 11, 20)),
        plan("AAPL", out_by=date(2027, 2, 1)),
        plan("MSFT", out_by=date(2026, 12, 2), account="paper"),
    ]
    out = ev.outby_events(plans, START, date(2026, 12, 13))
    assert sorted((e.day, e.text) for e in out) == [
        (START, "AMD (real) is past its out-by date, Nov 20"),
        (date(2026, 12, 2), "MSFT (paper) out-by date"),
        (date(2026, 12, 11), "NVDA (real) out-by date"),
    ]


def test_render_orders_by_day_and_time_and_lists_later_holds():
    held = [plan("NVDA", out_by=date(2027, 3, 5))]
    events = (
        ev.market_events(START, date(2026, 12, 13))
        + ev.key_releases([econ(date(2026, 12, 9), "14:00", "United States", "FOMC Statement"),
                           econ(date(2026, 12, 9), "09:45", "Canada", "BoC Interest Rate Decision")], [ev.US, ev.CANADA])
        + ev.earnings_events("AVGO", [date(2026, 12, 9)], "after-close", "Nasdaq earnings date", True, START, [], True)
        + ev.earnings_events("NVDA", [date(2027, 2, 24)], "after-close", "Nasdaq earnings date", True, START, held, False)
    )
    assert ev.render(events, START, date(2026, 12, 13), TZ) == [
        "Calendar Mon Nov 30 to Sun Dec 13, 2026. Times in NST.",
        "Wed Dec 9",
        "  11:15 AM  BoC rate decision [Nasdaq economic calendar]",
        "   3:30 PM  US Fed rate decision [Nasdaq economic calendar]",
        "            AVGO earnings, after the close (expected date) (watchlist) [Nasdaq earnings date]",
        "Later, inside a hold:",
        "  Wed Feb 24: NVDA earnings, after the close (expected date) (inside your hold, out by Mar 5) [Nasdaq earnings date]",
    ]
    assert ev.render([], START, START, TZ)[1] == "Nothing found in this window from the sources below."


# ---------------------------------------------------------------- CLI


@pytest.fixture
def offline(tmp_path, monkeypatch):
    p = tmp_path / "config.yaml"
    p.write_text(f"timezone: {TZ}\nbase_currency: CAD\nwatchlist: [AVGO]\n")

    def no_network(*a, **k):
        raise DataError("test", "offline")

    for name in ("fetch_quote", "fetch_chart", "fetch_calendar"):
        monkeypatch.setattr(yahoo, name, no_network)
    earnings = {
        "AVGO": ([date(2026, 12, 9)], "Nasdaq: Dec 9 after market close"),
        "NVDA": ([date(2027, 2, 24)], "Nasdaq: Feb 24 after market close"),
        "AAPL": (None, "Nasdaq: no upcoming earnings date announced"),
    }
    monkeypatch.setattr(nasdaq, "fetch_earnings", lambda s: earnings[s])
    monkeypatch.setattr(nasdaq, "report_timing", lambda s, d: None)
    divs = {"AAPL": [Dividend(date(2026, 12, 7), 0.27, date(2026, 12, 10), None, "Cash")]}
    monkeypatch.setattr(nasdaq, "fetch_dividends", lambda s: divs.get(s, []))
    econ_days = {
        date(2026, 12, 3): [econ(date(2026, 12, 3), "08:30", "United States", "Initial Jobless Claims")],
        date(2026, 12, 4): [econ(date(2026, 12, 4), "08:30", "United States", "Nonfarm Payrolls"),
                            econ(date(2026, 12, 4), "08:30", "Canada", "Employment Change")],
        date(2026, 12, 9): [econ(date(2026, 12, 9), "09:45", "Canada", "BoC Interest Rate Decision"),
                            econ(date(2026, 12, 9), "14:00", "United States", "Fed Interest Rate Decision")],
    }
    # Dec 7: Nasdaq answers "no record" for a day inside its range; Dec 11 on: past what it has published
    monkeypatch.setattr(nasdaq, "fetch_econ_day", lambda d: None if d >= date(2026, 12, 11) or d == date(2026, 12, 7) else econ_days.get(d, []))
    monkeypatch.setattr(centralbanks, "fetch_fomc", lambda: [FED_OCT, FED_DEC, FED_JAN])
    monkeypatch.setattr(centralbanks, "fetch_boc", lambda: [Meeting("BoC", date(2026, 12, 9), date(2026, 12, 9), "", centralbanks.BOC_SOURCE)])
    monkeypatch.setattr(cli.App, "today", lambda self: START)

    cfg = cli.load_config(p)
    book = PlanBook(Store(cfg.state_dir), cfg)
    book.save(plan("NVDA", out_by=date(2027, 3, 5)), "test")
    book.save(plan("AAPL", out_by=date(2026, 12, 11)), "test")
    return p


def test_cli_calendar(offline, capsys):
    assert main(["--config", str(offline), "calendar"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Calendar Mon Nov 30 to Sun Dec 13, 2026. Times in NST.\n")
    assert (
        "Fri Dec 4\n"
        "  10:00 AM  Canada jobs report [Nasdaq economic calendar]\n"
        "  10:00 AM  US jobs report [Nasdaq economic calendar]\n"
    ) in out
    assert "Mon Dec 7\n            AAPL ex-dividend, $0.27, paid Dec 10 (inside your hold, out by Dec 11) [Nasdaq dividends]\n" in out
    assert (
        "  11:15 AM  BoC rate decision [Nasdaq economic calendar; Bank of Canada schedule]\n"
        "   3:30 PM  US Fed rate decision (meeting Dec 8 to 9, with economic projections) [Nasdaq economic calendar; Federal Reserve FOMC calendar]\n"
    ) in out
    assert "Federal Reserve FOMC calendar (federalreserve.gov; no time of day)" in out
    assert "            AVGO earnings, after the close (expected date) (watchlist) [Nasdaq earnings date]" in out
    assert "Fri Dec 11\n            AAPL (real) out-by date [your plan]\n" in out
    assert "Later, inside a hold:\n  Wed Feb 24: NVDA earnings, after the close (expected date) (inside your hold, out by Mar 5)" in out
    assert "No earnings date listed: AAPL (Nasdaq: no upcoming earnings date announced)." in out
    assert "Nasdaq economic calendar returned no listing for Mon Dec 7; key releases on those days may be missing." in out
    assert "Nasdaq economic calendar: no listings from Fri Dec 11 on." in out
    assert "key US and Canada releases only" in out
    assert out.rstrip().endswith("Analysis only, not financial advice.")


def test_cli_calendar_json_and_tickers(offline, capsys):
    import json

    assert main(["--config", str(offline), "calendar", "AVGO", "--days", "3", "--no-macro", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert (data["start"], data["end"]) == ("2026-11-30", "2026-12-02")
    assert data["events"] == []  # AVGO reports Dec 9, after this window; no holidays or out-by dates in it
