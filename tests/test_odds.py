from datetime import date, timedelta

import pytest
import replay_scenario as rs
from helpers import mkbar

from diamond_hands import odds as od
from diamond_hands import setups as su
from diamond_hands.config import Rules

START = date(2026, 1, 5)
PRE = [(97, 99, 96, 98), (98, 100, 97, 99), (99, 100, 98, 99.5)]


def series(rows):
    return [mkbar(START + timedelta(days=i), *r) for i, r in enumerate(rows)]


def above_100(p, i):
    return su.close_above(p, i, 100.0) is not None


def pct_stop(p, i, entry):
    return entry * 0.92


def run(rows, hold_weeks=6):
    return od.simulate(series(rows), above_100, pct_stop, 10.0, hold_weeks, Rules())


def test_t1_then_trail_under_higher_swing_low():
    rows = PRE + [
        (99.5, 102, 99, 101),  # trigger: close 101 above 100 → entry 101, stop 92.92, T1 111.10
        (101, 105, 100.5, 104), (104, 108, 103, 107),
        (107, 112, 106, 111),  # high reaches T1: sell half at 111.10, stop to breakeven 101
        (111, 113, 108, 109), (109, 110, 105, 106),  # swing low 105
        (106, 112, 107, 111), (111, 115, 110, 114), (114, 116, 112, 113),
        (113, 114, 109, 110),  # higher swing low 109
        (110, 118, 111, 117), (117, 119, 115, 118),  # confirmed: stop trails up to 109
        (118, 118, 105, 106),  # close below 109: out
    ]
    res = run(rows)
    (t,) = res.trades
    assert (t.entry, round(t.stop, 2), round(t.t1, 2)) == (101, 92.92, 111.1)
    assert t.outcome == "t1" and t.exit_reason == "trail" and t.exit_price == 106
    assert t.r == pytest.approx((0.5 * (111.1 - 101) + 0.5 * (106 - 101)) / (101 - 92.92))
    assert t.sessions == 12


def test_stopped_only_on_a_close_below():
    rows = PRE + [
        (99.5, 102, 99, 101),
        (100, 102, 92.0, 95),  # low 92.00 is under the 92.92 stop, close 95 isn't: not stopped
        (95, 96, 90, 92.5),  # close 92.50 under the stop: out
    ]
    (t,) = run(rows).trades
    assert t.outcome == "stopped" and t.exit_reason == "stop" and t.exit_price == 92.5 and t.sessions == 2
    assert t.r == pytest.approx((92.5 - 101) / (101 - 92.92))
    assert t.drawdown_pct == pytest.approx((90 / 101 - 1) * 100)


def test_timeout_at_the_hold_length():
    rows = PRE + [(99.5, 102, 99, 101)] + [(101, 104, 100, 102)] * 20
    res = run(rows, hold_weeks=2)
    (t,) = res.trades
    assert t.outcome == "timeout" and t.exit_day == START + timedelta(days=3 + 14) and t.exit_price == 102


def test_no_overlapping_trades_and_open_trade_excluded():
    rows = PRE + [
        (99.5, 102, 99, 101),  # entry 1
        (101, 101, 98, 99), (99, 102, 98.5, 101.5),  # recrosses 100 while held: ignored
        (101, 101, 91, 92),  # close under 92.92: out
        (92, 99, 91, 99), (99, 101, 98, 100.5),  # entry 2
        (100.5, 103, 100, 102),  # still open at the end of the data
    ]
    res = run(rows)
    assert len(res.trades) == 1 and res.trades[0].exit_day == START + timedelta(days=6)
    assert res.open_since == START + timedelta(days=8)
    s = res.summary()
    assert s["instances"] == 1 and s["small_sample"] and s["stopped"] == 1


def test_report_wording():
    res = run(PRE + [(99.5, 102, 99, 101), (100, 102, 92.0, 95), (95, 96, 90, 92.5)])
    lines = od.lines("XYZ", "first close above 100.00", "setup", res, "test bars")
    assert lines[2] == "Instances: 1 (small sample: under 15)"
    assert lines[-1] == "Past results describe history; they are not a forecast."


def test_replay_odds_on_recorded_series(tmp_path, capsys):
    cfg = rs.make_home(tmp_path / "home")
    capsys.readouterr()
    assert rs.replay(cfg, "2026-11-27", ["odds", "NVDA", "--rule", "breakout20", "--years", "2"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("NVDA setup odds: close above the prior 20-day closing high on ≥1.5x 20-day volume. Daily bars Nov 20 2024 – Nov 25 2026 (Nasdaq, final closes).")
    assert "Instances: 3 (small sample: under 15)" in out
    assert "T1 first: 1 (33.3%) · stopped before T1: 1 (33.3%) · timed out: 1 (33.3%)" in out
    assert "Past results describe history; they are not a forecast." in out
