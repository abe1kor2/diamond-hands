import gzip
import json
from datetime import datetime, timezone

import pytest
import replay_scenario as rs

from diamond_hands import timeutil
from diamond_hands.cli import main
from diamond_hands.data import http
from diamond_hands.data.http import DataError

# ---------------------------------------------------------------- the clock


def test_parse_now_needs_an_offset():
    assert timeutil.parse_now("2026-11-27T16:05-05:00") == datetime(2026, 11, 27, 21, 5, tzinfo=timezone.utc)
    with pytest.raises(ValueError):
        timeutil.parse_now("2026-11-27T16:05")
    with pytest.raises(ValueError):
        timeutil.parse_now("yesterday")


def test_pin_now_drives_now_utc():
    timeutil.pin_now(timeutil.parse_now("2026-11-26T12:00-03:30"))
    assert timeutil.now_utc() == datetime(2026, 11, 26, 15, 30, tzinfo=timezone.utc)
    timeutil.pin_now(None)
    assert timeutil.pinned() is None


def test_now_flag_and_env_pin_app_today(tmp_path, monkeypatch, capsys):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("timezone: America/St_Johns\n")
    assert main(["--config", str(cfg), "--now", "2026-11-26T12:00-03:30", "market-open", "--market", "TSX"]) == 0
    assert "Thu Nov 26 10:30 AM ET" in capsys.readouterr().out
    monkeypatch.setenv("DH_NOW", "2026-11-28T12:00-05:00")
    assert main(["--config", str(cfg), "market-open", "--market", "NYSE"]) == 1
    assert "weekend" in capsys.readouterr().out


def test_bad_now_is_an_error(tmp_path, capsys):
    assert main(["--now", "noon", "market-open"]) == 2
    assert "ISO datetime" in capsys.readouterr().err


# ---------------------------------------------------------------- record and replay


def test_request_key_ignores_param_order_and_session_tokens():
    a = http.request_key("https://x.test/a", {"b": 2, "a": 1, "crumb": "abc"})
    b = http.request_key("https://x.test/a", {"a": 1, "b": 2, "crumb": "zzz"})
    assert a == b and len(a) == 16
    assert a != http.request_key("https://x.test/a", {"a": 1, "b": 3})
    assert http.request_label("https://api.nasdaq.com/api/quote/NVDA/info") == "nasdaq-quote-NVDA-info"


def test_replay_serves_saved_responses_and_refuses_the_rest(tmp_path):
    url, params = "https://api.nasdaq.com/api/quote/NVDA/info", {"assetclass": "stocks"}
    key = http.request_key(url, params)
    rec = {"url": url, "params": params, "status": 200, "content_type": "application/json", "body": '{"ok": 1}'}
    (tmp_path / f"nasdaq-quote-NVDA-info-{key}.json.gz").write_bytes(gzip.compress(json.dumps(rec).encode()))
    http.configure(replay=tmp_path)
    assert http.get(url, "Nasdaq", params=params).json() == {"ok": 1}
    with pytest.raises(DataError, match="not in replay data"):
        http.get(url, "Nasdaq", params={"assetclass": "etf"})


def test_replayed_error_status_is_a_data_error(tmp_path):
    url = "https://api.nasdaq.com/api/quote/ZZZZ/info"
    key = http.request_key(url, None)
    (tmp_path / f"x-{key}.json").write_text(json.dumps({"url": url, "params": {}, "status": 404, "body": "nope"}))
    http.configure(replay=tmp_path)
    with pytest.raises(DataError, match="HTTP 404"):
        http.get(url, "Nasdaq")


def test_record_saves_body_and_status(tmp_path, monkeypatch):
    import requests

    class Fake:
        status_code = 200
        text = '{"data": [1, 2]}'
        headers = {"Content-Type": "application/json"}

    monkeypatch.setattr(requests.Session, "get", lambda self, url, **k: Fake())
    http.configure(record=tmp_path)
    http.get("https://www.bankofcanada.ca/valet/observations/FXUSDCAD/json", "BoC", params={"recent": 1})
    (f,) = list(tmp_path.iterdir())
    assert f.name.startswith("boc-FXUSDCAD-") and f.suffix == ".json"
    saved = json.loads(f.read_text())
    assert saved["status"] == 200 and saved["body"] == '{"data": [1, 2]}' and saved["params"] == {"recent": 1}


def test_tests_cannot_reach_the_network():
    from diamond_hands.data import nasdaq

    with pytest.raises(RuntimeError, match="network call during tests"):
        nasdaq.fetch_quote("NVDA")


# ---------------------------------------------------------------- read-only runs


def test_pinned_clock_never_writes_state(tmp_path, capsys):
    cfg = rs.make_home(tmp_path / "home")
    capsys.readouterr()
    before = (tmp_path / "home" / "state" / "plans.jsonl").read_text()
    rc = main(["--config", str(cfg), "--now", "2026-11-27T16:05-05:00", "trade", "buy", "DIS", "--shares", "1", "--price", "120", "--offline"])
    assert rc == 2
    assert "backdated" in capsys.readouterr().err
    assert (tmp_path / "home" / "state" / "plans.jsonl").read_text() == before


# ---------------------------------------------------------------- golden output on recorded days


@pytest.fixture
def home(tmp_path, capsys):
    cfg = rs.make_home(tmp_path / "home")
    capsys.readouterr()
    return cfg


def test_replay_quote(home, capsys):
    assert rs.replay(home, "2026-11-27", ["quote", "NVDA", "DIS"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("NVDA (NVIDIA Corporation Common Stock) ")
    assert "Source: Nasdaq, fetched Nov 27 5:35 PM NST." in out
    assert "You hold 10 sh @ 150.00 (TFSA)" in out
    assert "DIS (Walt Disney Company (The) Common Stock)" in out


def test_replay_analytics(home, capsys):
    assert rs.replay(home, "2026-11-27", ["analytics", "NVDA"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("NVDA analytics, Nov 25 close: 149.30 (-3.91%)")
    assert "Relative strength: vs SPY" in out
    assert "Source: Nasdaq daily bars, fetched Nov 27 5:35 PM NST" in out


def test_replay_watch_dry_run(home, capsys):
    assert rs.replay(home, "2026-11-25", ["watch", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "NVDA 149.30 (Nov 25 close, -3.91% vs prior close 155.38)" in out
    assert "stop 138.00 (-7.6%, -11.30)" in out
    assert "UBER 66.35 (Nov 25 close" in out and "buy on close above 70.00" in out
    assert "Paper fills not processed: read-only run" in out


def test_replay_close_check_dry_run(home, capsys):
    assert rs.replay(home, "2026-11-27", ["close-check", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("After-close check, Nov 27 5:35 PM NST")
    assert "Analytics run on 5 symbol(s)" in out
    assert "[DIS] Closed 125.60, above the prior 20-day high 123.37 on 1.6x 20-day volume." in out
    assert "Tomorrow (same as `dh calendar --days 2`):" in out
    assert "NYSE closes early, 1:00 PM ET (day after Thanksgiving)" in out
    assert not (home.parent / "logs" / "alerts.log").exists()  # dry run: nothing marked as sent


def test_replay_calendar_thanksgiving(home, capsys):
    assert rs.replay(home, "2026-11-26", ["calendar", "--days", "3"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Calendar Thu Nov 26 to Sat Nov 28, 2026. Times in NST.")
    assert "Thu Nov 26\n            NYSE closed: Thanksgiving Day [NYSE holiday rules]" in out
    assert "Fri Nov 27\n   2:30 PM  NYSE closes early, 1:00 PM ET (day after Thanksgiving) [NYSE holiday rules]" in out
    assert "NVDA ex-dividend, $0.25, paid Dec 23 (inside your hold, out by Dec 31) [Nasdaq dividends]" in out


def test_replay_calendar_key_releases(home, capsys):
    assert rs.replay(home, "2026-11-25", ["calendar", "--days", "3"]) == 0
    out = capsys.readouterr().out
    assert "Wed Nov 25\n  10:00 AM  US GDP [Nasdaq economic calendar]\n  10:00 AM  US PCE inflation [Nasdaq economic calendar]" in out


def test_replay_missing_request_is_reported_not_fetched(home, capsys):
    assert rs.replay(home, "2026-11-27", ["quote", "AAPL"]) == 0
    assert "[AAPL] no data from Nasdaq: not in replay data" in capsys.readouterr().out
