"""Setup odds: replay the trader's swing rules on a ticker's own daily history.

Per instance: buy on the trigger day's close; the stop exits only on a close below it; when a day's high
reaches T1, sell t1_sell_fraction at T1 (or the open, if it gapped above), move the stop to breakeven and
then trail it under higher swing lows (the same rule as `propose_trail`); time out at the hold length, at
that day's close. Trades never overlap. Past results describe history; they are not a forecast.
"""

from __future__ import annotations

import statistics
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta

from .config import Rules
from .models import Bar
from .plans import Plan, propose_trail
from .setups import Prepared
from .timeutil import fmt_day

SMALL_SAMPLE = 15
FOOTER = "Past results describe history; they are not a forecast."


@dataclass
class Trade:
    entry_day: date
    entry: float
    stop: float  # initial stop
    t1: float
    exit_day: date
    exit_price: float
    outcome: str  # t1 | stopped | timeout
    exit_reason: str  # stop | trail | breakeven | timeout
    sessions: int
    r: float
    drawdown_pct: float  # lowest low vs entry while held


@dataclass
class OddsResult:
    trades: list[Trade]
    open_since: date | None  # a trade still running at the end of the data (not counted)
    first_day: date | None
    last_day: date | None
    notes: list[str] = field(default_factory=list)

    @property
    def n(self) -> int:
        return len(self.trades)

    def count(self, outcome: str) -> int:
        return sum(1 for t in self.trades if t.outcome == outcome)

    def summary(self) -> dict:
        rs = [t.r for t in self.trades]
        return {
            "instances": self.n,
            "small_sample": self.n < SMALL_SAMPLE,
            "t1_first": self.count("t1"),
            "stopped": self.count("stopped"),
            "timed_out": self.count("timeout"),
            "median_sessions": statistics.median([t.sessions for t in self.trades]) if self.trades else None,
            "avg_r": sum(rs) / len(rs) if rs else None,
            "best_r": max(rs) if rs else None,
            "worst_r": min(rs) if rs else None,
            "worst_drawdown_pct": min(t.drawdown_pct for t in self.trades) if self.trades else None,
            "open_since": self.open_since.isoformat() if self.open_since else None,
        }


def simulate(
    bars: Sequence[Bar],
    trigger: Callable[[Prepared, int], bool],
    stop_at: Callable[[Prepared, int, float], float | None],
    t1_pct: float,
    hold_weeks: float,
    rules: Rules,
) -> OddsResult:
    p = Prepared(bars)
    trades: list[Trade] = []
    open_since = None
    frac = rules.t1_sell_fraction
    i = 1
    while i < len(p.bars):
        if not trigger(p, i):
            i += 1
            continue
        entry = p.closes[i]
        stop0 = stop_at(p, i, entry)
        if stop0 is None or stop0 >= entry:
            i += 1
            continue
        risk = entry - stop0
        t1 = entry * (1 + t1_pct / 100)
        deadline = p.bars[i].day + timedelta(weeks=hold_weeks)
        stop, t1_hit, realized, low = stop0, False, 0.0, entry
        plan = Plan("odds", "odds", "X", status="open", entry=entry, stop=stop0, t1=t1)
        exit_ = None
        for j in range(i + 1, len(p.bars)):
            b = p.bars[j]
            low = min(low, b.low)
            if not t1_hit and b.high >= t1:
                realized += frac * (max(t1, b.open) - entry)
                t1_hit = True
                stop = max(stop, entry)
            if b.close < stop:
                reason = "stop" if not t1_hit else ("breakeven" if abs(stop - entry) < 1e-9 else "trail")
                exit_ = (j, b.close, "t1" if t1_hit else "stopped", reason)
                break
            if b.day >= deadline:
                exit_ = (j, b.close, "t1" if t1_hit else "timeout", "timeout")
                break
            if t1_hit:
                plan.stop, plan.t1_hit = stop, True
                prop = propose_trail(plan, p.bars[: j + 1], rules)
                if prop:
                    stop = max(stop, prop[0])
        if exit_ is None:
            open_since = p.bars[i].day
            break
        j, price, outcome, reason = exit_
        rest = 1 - frac if t1_hit else 1.0
        r = (realized + rest * (price - entry)) / risk
        trades.append(Trade(p.bars[i].day, entry, stop0, t1, p.bars[j].day, price, outcome, reason, j - i, r, (low / entry - 1) * 100))
        i = j + 1
    return OddsResult(trades, open_since, p.bars[0].day if p.bars else None, p.bars[-1].day if p.bars else None)


def lines(ticker: str, rule_text: str, setup_text: str, res: OddsResult, source: str) -> list[str]:
    s = res.summary()
    span = f"{fmt_day(res.first_day)} {res.first_day.year} – {fmt_day(res.last_day)} {res.last_day.year}" if res.first_day else "no bars"
    out = [f"{ticker} setup odds: {rule_text}. Daily bars {span} ({source}).", setup_text]
    n = s["instances"]
    head = f"Instances: {n}" + (f" (small sample: under {SMALL_SAMPLE})" if s["small_sample"] else "")
    if res.open_since:
        head += f" · 1 still open since {fmt_day(res.open_since)} {res.open_since.year}, not counted"
    out.append(head)
    if n:
        def share(k: int) -> str:
            return f"{k} ({k / n * 100:.1f}%)"

        out.append(f"T1 first: {share(s['t1_first'])} · stopped before T1: {share(s['stopped'])} · timed out: {share(s['timed_out'])}")
        out.append(
            f"Median held: {s['median_sessions']:g} sessions · average {s['avg_r']:+.2f}R · best {s['best_r']:+.2f}R · worst {s['worst_r']:+.2f}R"
            f" · worst drawdown {s['worst_drawdown_pct']:.1f}% (lowest low vs entry, any trade)"
        )
        out.append("Trades (newest first):")
        for t in reversed(res.trades[-20:]):
            out.append(
                f"  {fmt_day(t.entry_day)} {t.entry_day.year} buy {t.entry:.2f}, stop {t.stop:.2f}, T1 {t.t1:.2f} → "
                f"{'T1 hit, ' if t.outcome == 't1' else ''}out {fmt_day(t.exit_day)} {t.exit_day.year} at {t.exit_price:.2f} ({t.exit_reason}), "
                f"{t.r:+.2f}R, {t.sessions} sessions"
            )
    out += res.notes
    out.append(FOOTER)
    return out


def to_dict(res: OddsResult) -> dict:
    return {"summary": res.summary(), "trades": [{**asdict(t), "entry_day": t.entry_day.isoformat(), "exit_day": t.exit_day.isoformat()} for t in res.trades]}
