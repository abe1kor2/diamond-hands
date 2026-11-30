"""Daily-bar setup rules shared by `dh scan` and `dh odds`. Each looks only at bars up to index i.

A match returns one plain sentence of facts; no match returns None. Nothing here ranks or scores.
"""

from __future__ import annotations

from collections.abc import Sequence

from .config import ScanCfg
from .indicators import atr_series, rsi_series, sma
from .models import Bar
from .timeutil import fmt_day

SETUPS = ("breakout20", "reclaim20", "bull-flag", "oversold-bounce")
TITLES = {
    "breakout20": "Close above the prior 20-day closing high on heavy volume",
    "reclaim20": "Close back above a rising 20-day MA",
    "bull-flag": "Bull flag",
    "oversold-bounce": "Oversold bounce",
}


class Prepared:
    """Bars plus the series every rule reads, computed once."""

    def __init__(self, bars: Sequence[Bar]):
        self.bars = list(bars)
        self.closes = [b.close for b in self.bars]
        self.vols = [b.volume for b in self.bars]
        self.rsi = rsi_series(self.closes, 14)
        self.atr = atr_series(self.bars, 14)


def breakout20(p: Prepared, i: int, relvol: float) -> str | None:
    if i < 20:
        return None
    hi = max(p.closes[i - 20 : i])
    avg = sum(p.vols[i - 20 : i]) / 20
    c = p.closes[i]
    if c > hi and avg > 0 and p.vols[i] / avg >= relvol:
        return f"closed {c:.2f}, above the prior 20-day closing high {hi:.2f}, on {p.vols[i] / avg:.1f}x 20-day volume"
    return None


def reclaim20(p: Prepared, i: int) -> str | None:
    if i < 20:
        return None
    ma, ma_prev = sma(p.closes, 20, i), sma(p.closes, 20, i - 1)
    if ma is None or ma_prev is None:
        return None
    if p.closes[i - 1] <= ma_prev and p.closes[i] > ma and ma > ma_prev:
        return f"closed {p.closes[i]:.2f}, back above the rising 20-day MA {ma:.2f} (prior close {p.closes[i - 1]:.2f} was at or below it)"
    return None


def oversold_bounce(p: Prepared, i: int) -> str | None:
    if i < 1:
        return None
    window = [(r, j) for j, r in enumerate(p.rsi[max(0, i - 4) : i + 1], start=max(0, i - 4)) if r is not None]
    if not window:
        return None
    low, j = min(window)
    prior_high = p.bars[i - 1].high
    if low < 30 and p.closes[i] > prior_high:
        return f"RSI(14) was {low:.1f} on {fmt_day(p.bars[j].day)}; closed {p.closes[i]:.2f}, above the prior day's high {prior_high:.2f}"
    return None


def bull_flag(p: Prepared, i: int, sc: ScanCfg) -> str | None:
    """A rise of at least flag_pole_pct within flag_pole_max_sessions, then a flag_min..flag_max-session range
    no wider than flag_range_atr x ATR(14). The longest qualifying range is reported."""
    atr = p.atr[i]
    if atr is None:
        return None
    for n in range(int(sc.flag_max_sessions), int(sc.flag_min_sessions) - 1, -1):
        start = i - n + 1
        pole_end = start - 1
        pole_from = pole_end - int(sc.flag_pole_max_sessions)
        if pole_from < 0:
            continue
        flag = p.bars[start : i + 1]
        hi, lo = max(b.high for b in flag), min(b.low for b in flag)
        if hi - lo > sc.flag_range_atr * atr:
            continue
        window = p.closes[pole_from:pole_end]
        base = min(window)
        b_idx = pole_from + len(window) - 1 - window[::-1].index(base)  # the most recent low starts the rise
        rise = (p.closes[pole_end] / base - 1) * 100
        if rise >= sc.flag_pole_pct:
            return (
                f"rose {rise:.1f}% in {pole_end - b_idx} sessions to {p.closes[pole_end]:.2f} ({fmt_day(p.bars[pole_end].day)}), "
                f"then a {n}-session range {lo:.2f}–{hi:.2f} ({(hi - lo) / atr:.1f}x ATR(14) {atr:.2f}); last close {p.closes[i]:.2f}"
            )
    return None


def close_above(p: Prepared, i: int, level: float) -> str | None:
    if i < 1:
        return None
    if p.closes[i] > level >= p.closes[i - 1]:
        return f"closed {p.closes[i]:.2f}, above {level:.2f} (prior close {p.closes[i - 1]:.2f})"
    return None


def match(name: str, p: Prepared, i: int, relvol: float, sc: ScanCfg) -> str | None:
    if name == "breakout20":
        return breakout20(p, i, relvol)
    if name == "reclaim20":
        return reclaim20(p, i)
    if name == "bull-flag":
        return bull_flag(p, i, sc)
    if name == "oversold-bounce":
        return oversold_bounce(p, i)
    raise ValueError(f"unknown setup {name}")
