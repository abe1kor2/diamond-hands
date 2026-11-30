"""Trade plans, the append-only plan log, risk cards and trailing-stop proposals."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field, fields
from datetime import date

import yaml

from .config import Config, Rules, infer_currency
from .indicators import pct, sma, swing_points, weekly, wilder_atr
from .models import Bar
from .store import Store, new_id
from .timeutil import fmt_day, iso, now_utc, parse_date

PAPER = "paper"
PLANS = "plans.jsonl"
HOLDINGS = "holdings.yaml"
MARK = {True: "✓", False: "✗", None: "?"}


def in_group(account: str, group: str | None) -> bool:
    """group: 'paper', 'real' (every non-paper account), or None for all."""
    if group is None:
        return True
    return account == PAPER if group == PAPER else account != PAPER


def trigger_label(trigger: dict | None) -> str:
    if not trigger:
        return "Entry: NOT SET"
    kind = trigger.get("type")
    if kind == "limit":
        return f"Buy limit {trigger['price']:.2f}"
    if kind == "close_above":
        return f"Buy on first close above {trigger['price']:.2f}"
    if kind == "zone":
        return f"Buy zone {trigger['low']:.2f}–{trigger['high']:.2f}"
    if kind == "moc":
        return "Buy at the next close"
    return f"Trigger {trigger}"


@dataclass
class Plan:
    plan_id: str
    account: str
    ticker: str
    status: str = "pending"  # pending | open | closed
    entry: float | None = None  # average cost once open
    stop: float | None = None  # close-based
    t1: float | None = None
    out_by: date | None = None
    shares: float | None = None
    entry_date: date | None = None
    trigger: dict | None = None
    currency: str | None = None
    t1_hit: bool = False
    effective_at: str | None = None  # stop/T1 apply to prices after this moment
    reason: str = ""
    ack_earnings: bool = False  # the trader saved this plan knowing earnings fall inside the hold
    supersedes: str | None = None  # id of the log entry this one replaces
    entry_id: str | None = None  # id of this log entry (not stored in the record)

    @classmethod
    def from_entry(cls, e: dict) -> Plan:
        names = {f.name for f in fields(cls)}
        kw = {k: v for k, v in e.items() if k in names}
        kw["entry_id"] = e.get("id")
        kw["out_by"] = parse_date(kw.get("out_by"))
        kw["entry_date"] = parse_date(kw.get("entry_date"))
        return cls(**kw)

    def to_record(self) -> dict:
        d = asdict(self)
        d.pop("entry_id")
        d["out_by"] = self.out_by.isoformat() if self.out_by else None
        d["entry_date"] = self.entry_date.isoformat() if self.entry_date else None
        return {"type": "plan", **d}

    @property
    def is_paper(self) -> bool:
        return self.account == PAPER

    @property
    def active(self) -> bool:
        return self.status in ("pending", "open")

    def risk_native(self) -> float | None:
        """Risk to the stop in the plan's own currency (0 once the stop is at or above the entry)."""
        entry = self.planned_entry()
        if entry is None or self.stop is None or not self.shares:
            return None
        return max(entry - self.stop, 0.0) * self.shares

    def planned_entry(self) -> float | None:
        if self.entry is not None:
            return self.entry
        t = self.trigger or {}
        if t.get("type") == "zone":
            return t.get("high")  # worst-case fill inside the zone
        return t.get("price")


@dataclass
class CardContext:
    equity_base: float | None
    base_currency: str
    fx_to_base: float | None  # 1.0 for same currency; None if unknown
    fx_note: str | None
    open_ideas: int  # including this plan
    earnings: list[date] | None  # None means no data
    earnings_note: str | None
    today: date
    cash_base: float | None = None  # cash in the account, when known
    cash_buffer_pct: float = 0.0  # share of equity always kept in cash
    duplicates: list[str] = field(default_factory=list)  # other active plans in the same company
    others_risk_base: float | None = 0.0  # risk-to-stop of the other open positions; None when it can't be converted
    total_equity_base: float | None = None  # equity the total-risk check measures against (default: equity_base)
    others_risk_note: str | None = None


def sized_shares(
    entry: float | None, stop: float | None, rules: Rules, equity: float | None, fx: float | None, cash: float | None = None, cash_buffer_pct: float = 0.0
) -> tuple[int | None, str | None]:
    """(whole shares, the limit that decided it): the smallest of risk %, position cap and cash available.
    Returns (0, 'min order') when that size is under rules.min_order. Sizing never places anything."""
    if entry is None or stop is None or not equity or fx is None or entry <= stop:
        return None, None
    limits = {
        "risk %": equity * rules.risk_per_trade_pct / 100 / ((entry - stop) * fx),
        "position cap": equity * rules.max_position_pct / 100 / (entry * fx),
    }
    if cash is not None:
        limits["cash available"] = max(cash - equity * cash_buffer_pct / 100, 0.0) / (entry * fx)
    name = min(limits, key=lambda k: limits[k])
    shares = max(0, math.floor(limits[name]))
    if rules.min_order and shares * entry * fx < rules.min_order:
        return 0, "min order"
    return shares, name


def risk_card(plan: Plan, rules: Rules, ctx: CardContext) -> tuple[str, str]:
    """Return (card text, 'PASS' | 'BLOCK'). The card reports; it never decides."""
    cur = (plan.currency or infer_currency(plan.ticker)).upper()
    base = ctx.base_currency
    entry = plan.planned_entry()
    stop = plan.stop
    rps = entry - stop if entry is not None and stop is not None else None
    fx, eq, shares = ctx.fx_to_base, ctx.equity_base, plan.shares
    notes: list[str] = []

    name = plan.ticker + (" (paper)" if plan.is_paper else "")
    entry_txt = f"Entry {entry:.2f}" if plan.status == "open" and entry is not None else trigger_label(plan.trigger)
    head = [name, entry_txt, f"Stop (close) {stop:.2f}" if stop is not None else "Stop: NOT SET"]
    if rps is not None:
        head.append(f"Risk/share {rps:.2f}")
        if rps <= 0:
            notes.append("Stop is at or above entry, so risk per share is not positive.")
    lines = ["  |  ".join(head)]

    risk_amt = rps * shares if rps is not None and rps > 0 and shares else None
    l2 = [f"Shares {shares:g}" if shares else "Shares not set"]
    if risk_amt is not None:
        s = f"$ at risk {risk_amt:,.2f} {cur}"
        conv = risk_amt * fx if fx is not None else None
        if cur != base and conv is not None:
            s += f" = {conv:,.2f} {base}"
        if conv is not None and eq:
            s += f" ({conv / eq * 100:.1f}% of equity)"
        l2.append(s)
    sized, limit = sized_shares(entry, stop, rules, eq, fx, ctx.cash_base, ctx.cash_buffer_pct)
    if sized is not None:
        l2.append(f"size to your rules: {sized} sh (limited by: {limit})")
    lines.append("  |  ".join(l2))

    l3 = []
    if plan.t1 is not None and entry:
        frac = "sell half" if abs(rules.t1_sell_fraction - 0.5) < 1e-9 else f"sell {rules.t1_sell_fraction:.0%}"
        r_mult = f", {(plan.t1 - entry) / rps:.2f}R" if rps and rps > 0 else ""
        t1 = f"T1 {plan.t1:.2f} ({pct(entry, plan.t1):+.1f}%{r_mult}) {frac}"
        if plan.t1_hit:
            t1 += " (hit: after-T1 rule is breakeven, then trail higher swing lows)"
        l3.append(t1)
    else:
        l3.append("T1: NOT SET")
    l3.append(f"Out by {fmt_day(plan.out_by)}" if plan.out_by else "Out by: NOT SET")
    lines.append("  |  ".join(l3))

    hold_start = plan.entry_date or ctx.today
    inside: list[date] | None = None
    if plan.out_by is None:
        lines.append("Earnings inside hold: unknown (no out-by date)")
    elif ctx.earnings is None:
        lines.append(f"Earnings inside hold: unknown ({ctx.earnings_note})")
    else:
        inside = [d for d in ctx.earnings if hold_start <= d <= plan.out_by]
        lines.append(
            "Earnings inside hold: "
            + (f"YES ({', '.join(fmt_day(d) for d in inside)})" + (", acknowledged" if plan.ack_earnings else "") if inside else "NO")
        )

    checks: list[tuple[str, bool | None]] = []
    if shares and entry and eq and fx is not None:
        size_pct = shares * entry * fx / eq * 100
        checks.append((f"size {size_pct:.2f}%/{rules.max_position_pct:g}%", size_pct <= rules.max_position_pct + 1e-9))
    else:
        checks.append(("size", None))
    if risk_amt is not None and eq and fx is not None:
        risk_pct = risk_amt * fx / eq * 100
        checks.append((f"risk {risk_pct:.2f}%/{rules.risk_per_trade_pct:g}%", risk_pct <= rules.risk_per_trade_pct + 1e-9))
    else:
        checks.append(("risk", None))
    checks.append((f"idea count {ctx.open_ideas}/{rules.max_open_ideas}", ctx.open_ideas <= rules.max_open_ideas))
    if rps is None:
        checks.append(("stop below entry", None))
    else:
        checks.append(("stop below entry" if rps > 0 else "stop at/above entry", rps > 0))
    if rps is not None and rps > 0 and plan.t1 is not None and entry:
        rr = (plan.t1 - entry) / rps
        checks.append((f"R:R {rr:.2f}/{rules.min_reward_risk:g}", rr >= rules.min_reward_risk - 1e-9))
    else:
        checks.append(("R:R", None))
    if inside is None:
        checks.append(("earnings in hold", None))
    elif not inside:
        checks.append(("earnings in hold: none", True))
    elif plan.ack_earnings:
        checks.append(("earnings in hold: acknowledged", True))
    else:
        checks.append(("earnings in hold (save with --ack-earnings to accept)", False))
    checks.append(("duplicate: " + ", ".join(ctx.duplicates) if ctx.duplicates else "duplicate: none", not ctx.duplicates))
    own = plan.risk_native()
    total_eq = ctx.total_equity_base if ctx.total_equity_base is not None else eq
    if own is not None and fx is not None and ctx.others_risk_base is not None and total_eq:
        tr = (ctx.others_risk_base + own * fx) / total_eq * 100
        checks.append((f"total open risk {tr:.2f}%/{rules.max_total_open_risk_pct:g}%", tr <= rules.max_total_open_risk_pct + 1e-9))
    else:
        checks.append(("total open risk", None))
    verdict = "BLOCK" if any(ok is False for _, ok in checks) else "PASS"
    lines.append("Rule check: " + "  ".join(f"{label} {MARK[ok]}" for label, ok in checks) + f"  → {verdict}")

    vs = []
    if rps is not None and rps > 0 and entry:
        sd, (lo, hi) = rps / entry * 100, rules.stop_distance_pct
        vs.append(f"stop {sd:.1f}% under entry (rule {lo:g}–{hi:g}) {MARK[lo <= sd <= hi]}")
    if plan.t1 is not None and entry:
        tp, (lo, hi) = pct(entry, plan.t1), rules.target_1_pct
        vs.append(f"T1 {tp:+.1f}% (rule {lo:g}–{hi:g}) {MARK[lo <= tp <= hi]}")
    if plan.out_by:
        wks, (lo, hi) = (plan.out_by - hold_start).days / 7, rules.hold_weeks
        vs.append(f"hold {wks:.1f} wks (rule {lo:g}–{hi:g}) {MARK[lo <= wks <= hi]}")
    if vs:
        lines.append("Plan vs rules: " + " · ".join(vs))

    if not eq:
        notes.append(
            "Paper equity unavailable, so size and risk are not checked."
            if plan.is_paper
            else "account_equity is not set in config.yaml, so size and risk are not checked."
        )
    if cur != base and ctx.fx_note:
        notes.append(f"FX: {ctx.fx_note}")
    if ctx.earnings is not None and ctx.earnings_note:
        notes.append(f"Earnings dates: {ctx.earnings_note}")
    if ctx.others_risk_note:
        notes.append(f"Total open risk: {ctx.others_risk_note}")
    lines += notes
    return "\n".join(lines), verdict


def propose_trail(plan: Plan, bars: Sequence[Bar], rules: Rules) -> tuple[float, str, date, float] | None:
    """Propose a higher stop once the lock-in gain is reached or T1 was hit.

    Candidates are breakeven and the latest swing low that is higher than the one before it.
    Returns (new_stop, why, origin_day, gain_pct) or None. Never proposes a lower stop.
    `bars` must contain final (closed) sessions only.
    """
    if plan.status != "open" or plan.entry is None or plan.stop is None or len(bars) < 2 * rules.swing_lookback + 2:
        return None
    last = bars[-1].close
    gain = pct(plan.entry, last)
    if not (plan.t1_hit or gain >= rules.trailing_lock_in_after_gain_pct):
        return None
    candidates = [(plan.entry, "breakeven", plan.entry_date or bars[-1].day)]
    _, lows = swing_points(bars, rules.swing_lookback)
    if len(lows) >= 2:
        (_, p1), (i2, p2) = lows[-2], lows[-1]
        if p2 > p1:
            candidates.append((p2, f"under the {fmt_day(bars[i2].day)} higher swing low", bars[i2].day))
    level, why, origin = max(candidates, key=lambda c: c[0])
    if level <= plan.stop + 1e-9 or level >= last:
        return None
    return level, why, origin, gain


# ---- stop and T1 candidates ------------------------------------------------

T1_RS = (1.0, 1.5, 2.0)


def level_candidates(entry: float, bars: Sequence[Bar], rules: Rules, atr_mult: float = 2.0, t1_r: float = 1.5) -> tuple[list[dict], float | None]:
    """Candidate close-based stops under `entry` from final daily bars, each measured against the trader's rules.

    Returns (candidates, ATR(14)). A candidate is refused (with the reason) when it sits at or above the entry,
    less than one day's ATR below it, or outside rules.stop_distance_pct. Nothing here picks one."""
    atr = wilder_atr(bars, 14)
    lo, hi = rules.stop_distance_pct
    raw: list[tuple[str, float | None, str | None]] = []
    raw.append((f"{atr_mult:g}x ATR(14)", entry - atr_mult * atr if atr else None, None if atr else "ATR(14) needs 15 daily bars"))
    _, lows = swing_points(bars, rules.swing_lookback)
    if len(lows) >= 2 and lows[-1][1] > lows[-2][1]:
        i, p = lows[-1]
        raw.append((f"higher swing low {fmt_day(bars[i].day)}", p, None))
    else:
        raw.append(("higher swing low", None, "the latest swing low isn't higher than the one before it"))
    wk = weekly(bars)
    ma10 = sma([w.close for w in wk], 10)
    raw.append(("10-week MA", ma10, None if ma10 else "needs 10 weeks of bars"))
    raw.append((f"{lo:g}% rule", entry * (1 - lo / 100), None))
    raw.append((f"{hi:g}% rule", entry * (1 - hi / 100), None))

    rs = sorted({*T1_RS, t1_r})
    out = []
    for name, stop, missing in raw:
        c: dict = {"name": name, "stop": stop, "refused": missing}
        if stop is None:
            out.append(c)
            continue
        dist = (entry - stop) / entry * 100
        c["distance_pct"] = dist
        c["in_rule"] = lo - 1e-9 <= dist <= hi + 1e-9
        if stop >= entry:
            c["refused"] = "at or above the entry"
        elif atr and entry - stop < atr:
            c["refused"] = f"less than one day's ATR ({atr:.2f}) below the entry"
        elif not c["in_rule"]:
            c["refused"] = f"outside your {lo:g}–{hi:g}% stop rule"
        if not c["refused"]:
            risk = entry - stop
            c["t1"] = [
                {"r": r, "price": entry + r * risk, "pct": r * risk / entry * 100,
                 "in_rule": rules.target_1_pct[0] - 1e-9 <= r * risk / entry * 100 <= rules.target_1_pct[1] + 1e-9}
                for r in rs
            ]
        out.append(c)
    return out, atr


def level_lines(ticker: str, entry: float, cands: list[dict], atr: float | None, rules: Rules) -> list[str]:
    lo, hi = rules.stop_distance_pct
    t_lo, t_hi = rules.target_1_pct
    out = [f"{ticker} candidates vs your rules, entry {entry:.2f} (stop rule {lo:g}–{hi:g}% under entry, close-based; T1 rule +{t_lo:g}–{t_hi:g}%)"]
    for c in cands:
        if c["stop"] is None:
            out.append(f"  {c['name']}: none ({c['refused']})")
            continue
        head = f"  {c['name']}: stop {c['stop']:.2f} ({-c['distance_pct']:+.1f}% vs entry) stop rule {MARK[c['in_rule']]}"
        if c["refused"]:
            out.append(f"{head} | refused: {c['refused']}")
            continue
        t1 = " · ".join(f"{t['r']:g}R {t['price']:.2f} (+{t['pct']:.1f}%) {MARK[t['in_rule']]}" for t in c["t1"])
        out.append(f"{head} | T1 {t1}")
    if atr:
        out.append(f"ATR(14) {atr:.2f}.")
    out.append("Candidates only: the trader sets the stop and T1 (dh plan new / dh plan update).")
    return out


def plan_line(p: Plan) -> str:
    bits = [p.ticker, p.account, p.status]
    if p.status == "open" and p.entry is not None:
        bits.append(f"{(p.shares or 0):g} sh @ {p.entry:.2f}")
    elif p.trigger:
        bits.append(trigger_label(p.trigger))
    bits.append(f"stop {p.stop:.2f}" if p.stop is not None else "stop NOT SET")
    if p.t1 is not None:
        bits.append(f"T1 {p.t1:.2f}" + (" (hit)" if p.t1_hit else ""))
    if p.out_by:
        bits.append(f"out by {fmt_day(p.out_by)}")
    return " | ".join(bits)


class PlanBook:
    """Reads and appends state/plans.jsonl. Nothing in it is ever edited."""

    def __init__(self, store: Store, cfg: Config):
        self.store = store
        self.cfg = cfg

    def entries(self) -> list[dict]:
        return self.store.read(PLANS)

    def plans(self) -> dict[str, Plan]:
        latest: dict[str, Plan] = {}
        for e in self.entries():
            if e.get("type") == "plan":
                latest[e["plan_id"]] = Plan.from_entry(e)
        return latest

    def history(self, plan_id: str) -> list[dict]:
        return [e for e in self.entries() if e.get("type") == "plan" and e.get("plan_id") == plan_id]

    def active(self, group: str | None = None) -> list[Plan]:
        out = [p for p in self.plans().values() if p.active and in_group(p.account, group)]
        return sorted(out, key=lambda p: (p.account, p.ticker))

    def find(self, ticker: str, account: str) -> Plan | None:
        t = ticker.upper()
        for p in self.plans().values():
            if p.active and p.ticker == t and p.account == account:
                return p
        return None

    def save(self, plan: Plan, reason: str, effective_at: str | None = None) -> Plan:
        """Append a new snapshot of the plan that references the one it replaces."""
        plan.reason = reason
        plan.supersedes = plan.entry_id
        plan.effective_at = effective_at or iso(now_utc())
        rec = self.store.append(PLANS, plan.to_record(), prefix="pe")
        plan.entry_id = rec["id"]
        return plan

    def record_trade(self, *, account: str, ticker: str, side: str, shares: float, price: float, currency: str, reported_time: str | None, note: str = "") -> dict:
        return self.store.append(
            PLANS,
            {
                "type": "trade",
                "account": account,
                "ticker": ticker.upper(),
                "side": side,
                "shares": shares,
                "price": price,
                "currency": currency,
                "reported_time": reported_time,
                "note": note,
            },
            prefix="tr",
        )

    def positions(self, group: str | None = "real") -> dict[tuple[str, str], dict]:
        """Shares and average cost per (account, ticker), replayed from reported trades."""
        pos: dict[tuple[str, str], dict] = {}
        for e in self.entries():
            if e.get("type") != "trade" or not in_group(e["account"], group):
                continue
            p = pos.setdefault((e["account"], e["ticker"]), {"shares": 0.0, "avg_cost": 0.0, "currency": e.get("currency"), "realized": 0.0})
            sh, px = float(e["shares"]), float(e["price"])
            if e["side"] == "buy":
                total = p["shares"] * p["avg_cost"] + sh * px
                p["shares"] += sh
                p["avg_cost"] = total / p["shares"] if p["shares"] else 0.0
            else:
                p["realized"] += (px - p["avg_cost"]) * sh
                p["shares"] -= sh
                if abs(p["shares"]) < 1e-9:
                    p["shares"] = 0.0
        return pos

    def write_holdings(self) -> None:
        """Regenerate state/holdings.yaml (a derived view) from the log."""
        plans = {(p.account, p.ticker): p for p in self.active("real")}
        rows = []
        for (acct, t), p in sorted(self.positions("real").items()):
            if p["shares"] <= 0:
                continue
            pl = plans.get((acct, t))
            rows.append(
                {
                    "ticker": t,
                    "account": acct,
                    "shares": p["shares"],
                    "avg_cost": round(p["avg_cost"], 4),
                    "currency": p["currency"],
                    "stop_close_below": pl.stop if pl else None,
                    "target_1": pl.t1 if pl else None,
                    "out_by": pl.out_by.isoformat() if pl and pl.out_by else None,
                }
            )
        header = "# Generated from state/plans.jsonl. Do not edit by hand;\n# report trades with `dh trade buy|sell ...` instead.\n"
        self.store.path(HOLDINGS).write_text(header + yaml.safe_dump({"swing_holdings": rows}, sort_keys=False), encoding="utf-8")

    def seed_from_config(self) -> int:
        """Import config.yaml swing_holdings once, when the log has no trades or plans yet."""
        if any(e.get("type") in ("trade", "plan") for e in self.entries()):
            return 0
        for h in self.cfg.swing_holdings:
            cur = infer_currency(h.ticker)
            self.record_trade(
                account=h.account,
                ticker=h.ticker,
                side="buy",
                shares=h.shares,
                price=h.avg_cost,
                currency=cur,
                reported_time=h.entry_date.isoformat() if h.entry_date else None,
                note="imported from config.yaml",
            )
            plan = Plan(
                plan_id=new_id("plan"),
                account=h.account,
                ticker=h.ticker,
                status="open",
                entry=h.avg_cost,
                stop=h.stop_close_below,
                t1=h.target_1,
                out_by=h.out_by,
                shares=h.shares,
                entry_date=h.entry_date,
                currency=cur,
            )
            self.save(plan, "imported from config.yaml")
        self.write_holdings()
        return len(self.cfg.swing_holdings)

    def config_drift(self) -> list[str]:
        in_cfg = {(h.account, h.ticker) for h in self.cfg.swing_holdings}
        in_log = {(p.account, p.ticker) for p in self.active("real") if p.status == "open"}
        return [
            f"config.yaml lists {t} ({a}) but the trade log has no open position. "
            f"config.yaml is only read by `dh init`; record it with `dh trade buy {t} ...`."
            for a, t in sorted(in_cfg - in_log)
        ]
