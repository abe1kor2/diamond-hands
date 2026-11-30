import json
from datetime import timedelta

import pytest
import replay_scenario as rs

from diamond_hands import news as nw
from diamond_hands.cli import App, main
from diamond_hands.config import load_config
from diamond_hands.data import http
from diamond_hands.data.sec import SecClient
from diamond_hands.store import set_read_only
from diamond_hands.timeutil import iso, now_utc, parse_now, pin_now

DAY = "2026-11-27"
UA = "DiamondHands test-fixtures admin@example.com"


@pytest.fixture
def app(tmp_path, capsys):
    cfg = rs.make_home(tmp_path / "home")
    capsys.readouterr()
    http.configure(replay=rs.FIXTURES / DAY)
    pin_now(parse_now(rs.DATES[DAY]))
    return App(load_config(cfg))


def test_cik_lookup_from_recorded_ticker_list():
    http.configure(replay=rs.FIXTURES / DAY)
    sec = SecClient(UA)
    assert sec.lookup("NVDA") == (1045810, "NVIDIA CORP")
    assert sec.lookup("dis")[0] == 1744489
    assert sec.lookup("L.TO") is None  # Loblaw isn't an SEC filer (and isn't Loews, which trades as L)
    assert sec.lookup("BRK.B") is not None  # EDGAR writes class shares with a dash


def test_sec_needs_a_user_agent():
    from diamond_hands.data.http import DataError

    with pytest.raises(DataError, match="sec_user_agent"):
        SecClient(None)


def test_8k_items_are_flagged_with_their_names():
    http.configure(replay=rs.FIXTURES / DAY)
    filings = SecClient(UA).filings(1045810)
    k502 = next(f for f in filings if f.form == "8-K" and "5.02" in f.items)
    assert nw.filing_title(k502.form, k502.items, k502.description) == "8-K: Item 5.02 Departure or Appointment of Directors or Officers; also 9.01"
    assert nw.tags_for("", k502.items, k502.form) == ["leadership"]
    k202 = next(f for f in filings if f.form == "8-K" and "2.02" in f.items)
    assert nw.tags_for("", k202.items, k202.form) == ["earnings"]
    assert k202.url.startswith("https://www.sec.gov/Archives/edgar/data/1045810/")
    assert k202.accepted.isoformat() == "2026-11-17T21:20:51+00:00"  # 4:20 PM ET, after the close


def test_keyword_tags_are_rule_based():
    assert nw.tags_for("NVIDIA Board Reinstates Jensen Huang as President, CEO and Board Director") == ["leadership"]
    assert nw.tags_for("Analyst upgrades Disney, raises price target") == ["analyst"]
    assert nw.tags_for("Company announces $5 billion share repurchase") == ["offering/buyback"]
    assert nw.tags_for("Holiday gift ideas") == ["other"]
    assert nw.tags_for("", (), "4") == ["insider"]


def test_gather_filings_headlines_alias_and_plan(app):
    news, notes = nw.gather(app, ["NVDA", "NVDA.NE", "L.TO", "VFV.TO"], 120, now_utc())
    by = {tn.ticker: tn for tn in news}
    nvda = by["NVDA"]
    titles = [i.title for i in nvda.items]
    assert "8-K: Item 5.02 Departure or Appointment of Directors or Officers; also 9.01" in titles
    assert "NVIDIA Board Reinstates Jensen Huang as President, CEO and Board Director" in titles
    assert "Form 4: 1 insider filing since Nov 23" in titles
    assert all(i.at is None or now_utc() - timedelta(hours=120) <= i.at <= now_utc() for i in nvda.items)
    assert nvda.plan.startswith("your plan (TFSA, open) · stop 138.00")
    # the CDR gets its underlying's filings and headlines, labelled via NVDA
    cdr = by["NVDA.NE"]
    assert cdr.data_symbol == "NVDA" and {i.via for i in cdr.items} == {"NVDA"}
    assert len(cdr.items) == len(nvda.items)
    assert "SEDAR+ filings: not covered" in by["L.TO"].notes
    assert "core holding: fund-level headlines only" in by["VFV.TO"].notes
    assert notes == []


def test_dedupe_across_two_runs(app):
    now = now_utc()
    first, _ = nw.gather(app, ["NVDA", "DIS"], 120, now)
    nw.mark_new(first, {}, now)
    assert first[0].items and all(i.new for tn in first for i in tn.items)
    seen = nw.remember(first, {}, now)
    assert len(seen) >= sum(len(i.idents) for tn in first for i in tn.items) - 1

    second, _ = nw.gather(app, ["NVDA", "DIS"], 120, now)
    nw.mark_new(second, seen, now)
    assert not any(i.new for tn in second for i in tn.items)
    assert nw.render(second, [], 120, now, "America/St_Johns", show_all=False, quiet=True, move_pct=3) == []
    assert nw.remember(second, seen, now) == {}  # nothing new to add; existing entries stay as they are


def test_follow_up_marking(app):
    now = now_utc()
    earlier = now - timedelta(days=3)
    seen = {"aaaa": {"ts": iso(earlier), "ticker": "NVDA", "title": "Jensen Huang reinstated as NVIDIA president and CEO", "at": iso(earlier), "kind": "headline"}}
    news, _ = nw.gather(app, ["NVDA"], 120, now)
    nw.mark_new(news, seen, now)
    item = next(i for i in news[0].items if i.title.startswith("NVIDIA Board Reinstates Jensen Huang"))
    assert item.new and item.follow_up == f'{earlier:%b %-d} "Jensen Huang reinstated as NVIDIA president and CEO"'
    other = next(i for i in news[0].items if i.title.startswith("Merry Making"))
    assert other.follow_up is None


def test_moving_flag_at_threshold(app):
    q = app.quote("NVDA")
    app.cfg.alerts.news_move_pct = abs(q.change_pct)
    news, _ = nw.gather(app, ["NVDA"], 120, now_utc())
    assert news[0].moving
    app.cfg.alerts.news_move_pct = abs(q.change_pct) + 0.01
    news, _ = nw.gather(app, ["NVDA"], 120, now_utc())
    assert not news[0].moving


def test_cli_news_and_quiet(tmp_path, capsys):
    cfg = rs.make_home(tmp_path / "home")
    capsys.readouterr()
    assert rs.replay(cfg, DAY, ["news", "NVDA", "--hours", "120"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("News, Nov 27 5:35 PM NST (last 120 hours, new items only; MOVING at ±3% vs prior close)")
    assert "8-K: Item 5.02 Departure or Appointment of Directors or Officers; also 9.01 · [leadership] · SEC EDGAR" in out
    assert "Seen items not recorded: read-only run" in out

    # mark everything seen (a normal, writable run would do this), then a quiet replay prints nothing
    http.configure(replay=rs.FIXTURES / DAY)
    pin_now(parse_now(rs.DATES[DAY]))
    app = App(load_config(cfg))
    news, _ = nw.gather(app, ["NVDA"], 120, now_utc())
    pin_now(None)
    http.configure(None)
    set_read_only(None)
    app.store.save_json(nw.SEEN, nw.remember(news, {}, now_utc()))
    assert rs.replay(cfg, DAY, ["news", "NVDA", "--hours", "120", "--quiet"]) == 0
    assert capsys.readouterr().out == ""
    assert rs.replay(cfg, DAY, ["news", "NVDA", "--hours", "120", "--all", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["tickers"][0]["items"] and not any(i["new"] for i in data["tickers"][0]["items"])
