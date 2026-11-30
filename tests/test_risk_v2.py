from datetime import date, timedelta

import pytest
from helpers import mkbar

from diamond_hands import cli
from diamond_hands.cli import App, card_context, main
from diamond_hands.config import Rules, load_config
from diamond_hands.data import nasdaq
from diamond_hands.plans import CardContext, Plan, level_candidates, level_lines, risk_card, sized_shares


def plan(**kw):
    base = dict(plan_id="p", account="real", ticker="XYZ", status="pending", trigger={"type": "close_above", "price": 100.0},
                stop=92.0, t1=111.0, out_by=date(2026, 12, 31), shares=10, currency="CAD")
    base.update(kw)
    return Plan(**base)


def ctx(**kw):
    base = dict(equity_base=50000, base_currency="CAD", fx_to_base=1.0, fx_note=None, open_ideas=1, earnings=[], earnings_note="test", today=date(2026, 11, 20))
    base.update(kw)
    return CardContext(**base)


def check(text: str, label: str) -> str:
    line = next(l for l in text.splitlines() if l.startswith("Rule check:"))
    i = line.index(label)
    return line[i : line.index(" ", i + len(label) + 1) + 2].strip()


# ---------------------------------------------------------------- new checks


def test_stop_at_or_above_entry_blocks():
    text, verdict = risk_card(plan(stop=100.0), Rules(), ctx())
    assert "stop at/above entry ✗" in text and verdict == "BLOCK"
    text, verdict = risk_card(plan(), Rules(), ctx())
    assert "stop below entry ✓" in text and verdict == "PASS"


def test_min_reward_risk():
    _, verdict = risk_card(plan(t1=105.0), Rules(), ctx())  # 5 / 8 = 0.62R
    assert verdict == "BLOCK"
    text, verdict = risk_card(plan(t1=110.0), Rules(min_reward_risk=1.25), ctx())  # 10 / 8 = 1.25R
    assert "R:R 1.25/1.25 ✓" in text and verdict == "PASS"
    text, _ = risk_card(plan(t1=None), Rules(), ctx())
    assert "R:R ?" in text


def test_earnings_inside_hold_needs_acknowledgement():
    text, verdict = risk_card(plan(), Rules(), ctx(earnings=[date(2026, 12, 3)]))
    assert "earnings in hold (save with --ack-earnings to accept) ✗" in text and verdict == "BLOCK"
    text, verdict = risk_card(plan(ack_earnings=True), Rules(), ctx(earnings=[date(2026, 12, 3)]))
    assert "earnings in hold: acknowledged ✓" in text and "YES (Dec 3), acknowledged" in text and verdict == "PASS"
    text, verdict = risk_card(plan(), Rules(), ctx(earnings=None, earnings_note="no data from Nasdaq: HTTP 500"))
    assert "earnings in hold ?" in text and verdict == "PASS"
    text, verdict = risk_card(plan(), Rules(), ctx(earnings=[date(2027, 2, 1)]))
    assert "earnings in hold: none ✓" in text and verdict == "PASS"


def test_duplicate_blocks():
    text, verdict = risk_card(plan(), Rules(), ctx(duplicates=["XYZ.NE (FHSA, open)"]))
    assert "duplicate: XYZ.NE (FHSA, open) ✗" in text and verdict == "BLOCK"


def test_total_open_risk():
    # this plan risks 8 x 10 = 80; others 2,900 → 2,980 / 50,000 = 5.96%
    text, verdict = risk_card(plan(), Rules(), ctx(others_risk_base=2900.0))
    assert "total open risk 5.96%/6% ✓" in text and verdict == "PASS"
    text, verdict = risk_card(plan(), Rules(), ctx(others_risk_base=2950.0))
    assert "total open risk 6.06%/6% ✗" in text and verdict == "BLOCK"
    text, _ = risk_card(plan(), Rules(), ctx(others_risk_base=None, others_risk_note="ABC risk not converted"))
    assert "total open risk ?" in text and "Total open risk: ABC risk not converted" in text


# ---------------------------------------------------------------- sizing


def test_sized_shares_each_limit():
    r = Rules()
    assert sized_shares(100.0, 80.0, r, 50000, 1.0) == (25, "risk %")  # 500 / 20
    assert sized_shares(100.0, 92.0, r, 50000, 1.0) == (50, "position cap")
    assert sized_shares(100.0, 92.0, r, 50000, 1.0, cash=3000, cash_buffer_pct=2) == (20, "cash available")  # (3000 - 1000) / 100
    assert sized_shares(100.0, 92.0, Rules(min_order=6000), 50000, 1.0) == (0, "min order")
    assert sized_shares(100.0, 100.0, r, 50000, 1.0) == (None, None)


def test_card_prints_binding_limit():
    text, _ = risk_card(plan(), Rules(), ctx())
    assert "size to your rules: 50 sh (limited by: position cap)" in text


# ---------------------------------------------------------------- context from config: accounts, aliases, FX


@pytest.fixture
def app(tmp_path, monkeypatch):
    p = tmp_path / "config.yaml"
    p.write_text(
        "timezone: America/St_Johns\nbase_currency: CAD\naccount_equity: 99999\n"
        "accounts:\n  TFSA: {equity: 40000, cash: 6000, cash_buffer_pct: 5}\n  FHSA: {equity: 20000}\n"
        "aliases: {NVDA.NE: NVDA}\n"
    )
    a = App(load_config(p))
    monkeypatch.setattr(a.fx, "rate", lambda cur, on=None: (1.0, None) if cur == "CAD" else (1.40, None))
    monkeypatch.setattr(a, "earnings", lambda s: ([], "test: no dates"))
    return a


def test_accounts_equity_cash_and_multi_currency_total_risk(app):
    # open USD position in TFSA: 10 x (150 - 138) = 120 USD = 168 CAD at the fixed 1.40
    nvda = Plan("p1", "TFSA", "NVDA", status="open", entry=150.0, stop=138.0, t1=166.0, shares=10, currency="USD", out_by=date(2026, 12, 31))
    app.plans.save(nvda, "test")
    idea = Plan("p2", "FHSA", "SHOP.TO", status="pending", trigger={"type": "limit", "price": 200.0}, stop=184.0, t1=220.0, shares=20, currency="CAD")
    app.plans.save(idea, "test")
    c = card_context(app, idea, offline=False)
    assert c.equity_base == 20000 and c.cash_base is None
    assert c.others_risk_base == pytest.approx(168.0)
    assert c.total_equity_base == 60000  # TFSA + FHSA
    text, _ = risk_card(idea, app.cfg.rules, c)
    assert "total open risk 0.81%/6% ✓" in text  # (168 + 320) / 60000

    c = card_context(app, nvda, offline=True)
    assert (c.equity_base, c.cash_base, c.cash_buffer_pct) == (40000, 6000, 5)


def test_duplicate_through_alias(app):
    app.plans.save(Plan("p1", "TFSA", "NVDA", status="open", entry=150.0, stop=138.0, shares=10, currency="USD"), "test")
    cdr = Plan("p2", "FHSA", "NVDA.NE", status="pending", trigger={"type": "limit", "price": 30.0}, stop=27.6, t1=33.3, shares=50, currency="CAD")
    app.plans.save(cdr, "test")
    c = card_context(app, cdr, offline=True)
    assert c.duplicates == ["NVDA (TFSA, open)"]
    paper = Plan("p3", "paper", "NVDA", status="pending", trigger={"type": "limit", "price": 150.0}, stop=138.0, shares=5, currency="USD")
    assert card_context(app, paper, offline=True).duplicates == []  # paper and real are checked separately


# ---------------------------------------------------------------- paper cap


def test_paper_buy_refused_at_max_open_ideas(tmp_path, monkeypatch, capsys):
    p = tmp_path / "config.yaml"
    p.write_text("timezone: America/New_York\nbase_currency: USD\nrules: {max_open_ideas: 2}\n")
    monkeypatch.setattr(nasdaq, "fetch_earnings", lambda s: ([], "Nasdaq: test"))
    base = ["--config", str(p), "paper", "buy"]
    assert main(base + ["AAA", "--limit", "10", "--stop", "9", "--shares", "10", "--offline"]) == 0
    assert main(base + ["BBB", "--limit", "10", "--stop", "9", "--shares", "10", "--offline"]) == 0
    capsys.readouterr()
    assert main(base + ["CCC", "--limit", "10", "--stop", "9", "--shares", "10", "--offline"]) == 1
    out = capsys.readouterr()
    assert "idea count 3/2 ✗" in out.out and "→ BLOCK" in out.out
    assert "Paper order not placed: idea count 3/2" in out.err
    assert "CCC" not in (tmp_path / "state" / "ledger.jsonl").read_text()
    # adding to an existing paper idea doesn't raise the count
    assert main(base + ["AAA", "--limit", "9.5", "--stop", "9", "--shares", "5", "--offline"]) == 0


# ---------------------------------------------------------------- stop and T1 candidates


def rising_bars(n=80, start=50.0):
    out, d = [], date(2026, 6, 1)
    price = start
    for i in range(n):
        price *= 1.004
        dip = 2.5 if i % 9 == 4 else 0.6
        out.append(mkbar(d + timedelta(days=i), price - 0.2, price + 0.6, price - dip, price))
    return out


def test_level_candidates_and_refusals():
    bars = rising_bars()
    entry = bars[-1].close
    cands, atr = level_candidates(entry, bars, Rules(), atr_mult=2.0, t1_r=1.5)
    by = {c["name"].split(" ")[0]: c for c in cands}
    for c in cands:
        if c["stop"] is not None and c["stop"] >= entry:
            assert c["refused"] == "at or above the entry"
    seven = next(c for c in cands if c["name"] == "7% rule")
    ten = next(c for c in cands if c["name"] == "10% rule")
    assert seven["in_rule"] and ten["in_rule"]
    assert [t["r"] for t in ten["t1"]] == [1.0, 1.5, 2.0]
    assert ten["t1"][0]["in_rule"] is True and ten["t1"][2]["in_rule"] is False  # +10% ✓, +20% ✗
    atr_c = next(c for c in cands if c["name"].endswith("ATR(14)"))
    assert atr_c["refused"] in ("less than one day's ATR ({:.2f}) below the entry".format(atr), "outside your 7–10% stop rule", None)
    lines = level_lines("XYZ", entry, cands, atr, Rules())
    assert lines[0].startswith("XYZ candidates vs your rules")
    assert "use" not in " ".join(lines).lower().split()
    assert by


def test_level_candidate_closer_than_one_atr_is_refused():
    bars = [mkbar(date(2026, 6, 1) + timedelta(days=i), 100, 106, 94, 100) for i in range(30)]  # ATR ~ 12
    cands, atr = level_candidates(100.0, bars, Rules(stop_distance_pct=(7, 10)))
    seven = next(c for c in cands if c["name"] == "7% rule")
    assert seven["refused"].startswith("less than one day's ATR")
    wide = level_candidates(100.0, bars, Rules(), atr_mult=3)[0][0]
    assert wide["refused"] == "outside your 7–10% stop rule"


def test_cli_plan_levels(tmp_path, monkeypatch, capsys):
    p = tmp_path / "config.yaml"
    p.write_text("timezone: America/New_York\n")
    from helpers import mkseries

    series = mkseries("XYZ", rising_bars(), "USD")
    monkeypatch.setattr(cli.App, "daily", lambda self, s: series)
    assert main(["--config", str(p), "plan", "levels", "XYZ", "--entry", f"{series.bars[-1].close:.2f}"]) == 0
    out = capsys.readouterr().out
    assert "candidates vs your rules" in out and "Candidates only: the trader sets the stop and T1" in out
    assert "Source: Yahoo Finance daily bars" in out


def test_ack_earnings_is_stored_on_the_plan(tmp_path, capsys):
    p = tmp_path / "config.yaml"
    p.write_text("timezone: America/New_York\n")
    assert main(["--config", str(p), "plan", "new", "XYZ", "--limit", "100", "--stop", "92", "--t1", "111", "--ack-earnings", "--offline"]) == 0
    assert '"ack_earnings": true' in (tmp_path / "state" / "plans.jsonl").read_text()


def test_sell_prints_realized_pnl(tmp_path, capsys):
    p = tmp_path / "config.yaml"
    p.write_text("timezone: America/New_York\nbase_currency: USD\n")
    main(["--config", str(p), "trade", "buy", "XYZ", "--shares", "10", "--price", "100", "--offline"])
    capsys.readouterr()
    assert main(["--config", str(p), "trade", "sell", "XYZ", "--shares", "4", "--price", "112.5", "--offline"]) == 0
    assert "Realized P&L on this sale: +50.00 USD (4 sh, 112.50 vs your average cost 100.00)." in capsys.readouterr().out

