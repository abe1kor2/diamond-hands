"""`dh` command line. Every number Diamond Hands reports comes from here."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path

from . import DISCLAIMER, __version__
from . import earnings as earn
from . import events as ev
from . import financials as fin
from . import home
from . import news as nw
from . import odds as od
from . import scan as sc
from . import setups as su
from .alerts import KINDS as ALERT_KINDS, AdhocBook, Alert, Dispatcher, check_adhoc
from .analytics import Analytics, compute as compute_analytics, ext_hours_summary
from .config import ROOT, Config, ConfigError, data_home, infer_currency, is_canadian, legacy_data, load_config
from .data import centralbanks, http, nasdaq, yahoo
from .data.fx import FxConverter, usdcad
from .data.http import DataError
from .data.sec import SecClient
from .indicators import pct
from .models import Quote, Series, is_final
from .paper import PaperBook
from .plans import PAPER, CardContext, Plan, PlanBook, level_candidates, level_lines, plan_line, risk_card, sized_shares, trigger_label
from .store import ReadOnlyError, Store, new_id, read_only, set_read_only
from .timeutil import fmt_day, fmt_time, local, now_utc, parse_date, parse_dt, parse_now, pin_now, pinned
from .watch import check_plan


class App:
    """Shared state for one command run. Prices come from Nasdaq first (US listings), then Yahoo."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.store = Store(cfg.state_dir)
        self.plans = PlanBook(self.store, cfg)
        self.fx = FxConverter(cfg.base_currency)
        self.paper = PaperBook(self.store, cfg, self.plans, self.fx, fetch=self.series)
        self.dispatcher = Dispatcher(self.store, cfg.logs_dir, cfg.timezone)
        self._cache: dict[tuple, object] = {}

    def _first(self, key: tuple, symbol: str, from_nasdaq: Callable, from_yahoo: Callable):
        """Try Nasdaq (when it covers the symbol), then Yahoo. Caches the result or the combined failure."""
        if key not in self._cache:
            attempts = ([from_nasdaq] if nasdaq.covers(symbol) else []) + [from_yahoo]
            errors: list[DataError] = []
            result: object = None
            for fn in attempts:
                try:
                    result = fn()
                    break
                except DataError as e:
                    errors.append(e)
            if result is None:
                first, rest = errors[0], errors[1:]
                result = DataError(first.source, "; ".join([first.detail] + [f"fallback {e}" for e in rest]))
            self._cache[key] = result
        value = self._cache[key]
        if isinstance(value, DataError):
            raise value
        return value

    def daily(self, symbol: str) -> Series:
        s = symbol.upper()
        return self._first(("daily", s), s, lambda: nasdaq.fetch_daily(s), lambda: yahoo.fetch_chart(s, "2y", "1d"))

    def intraday(self, symbol: str) -> Series:
        s = symbol.upper()
        return self._first(("intraday", s), s, lambda: nasdaq.fetch_intraday(s), lambda: yahoo.fetch_chart(s, "5d", "5m"))

    def quote(self, symbol: str) -> Quote:
        s = symbol.upper()
        return self._first(("quote", s), s, lambda: nasdaq.fetch_quote(s), lambda: yahoo.fetch_quote(s))

    def ext_hours(self, symbol: str) -> tuple[str, str]:
        s = symbol.upper()
        return self._first(
            ("ext", s),
            s,
            lambda: (nasdaq.extended_hours(s), nasdaq.SOURCE),
            lambda: (ext_hours_summary(yahoo.fetch_chart(s, "5d", "5m", True)), yahoo.SOURCE),
        )

    def yahoo_calendar(self, symbol: str) -> yahoo.Calendar:
        s = symbol.upper()
        key = ("ycal", s)
        if key not in self._cache:
            try:
                self._cache[key] = yahoo.fetch_calendar(s)
            except DataError as e:
                self._cache[key] = e
        value = self._cache[key]
        if isinstance(value, DataError):
            raise value
        return value

    def earnings(self, symbol: str) -> tuple[list[date] | None, str]:
        s = symbol.upper()

        def from_yahoo():
            cal = self.yahoo_calendar(s)
            return (cal.earnings or None), (cal.source if cal.earnings else f"{cal.source}: no upcoming earnings date")

        return self._first(("earnings", s), s, lambda: nasdaq.fetch_earnings(s), from_yahoo)

    def daily_years(self, symbol: str, years: int) -> Series:
        """Daily bars covering `years` years (Yahoo's ranges come in 1y/2y/5y/10y steps; extra bars are trimmed)."""
        if years <= 2:
            return self.daily(symbol)
        s = symbol.upper()
        yr = "5y" if years <= 5 else "10y"
        series = self._first(("daily", s, years), s, lambda: nasdaq.fetch_daily(s, years=years), lambda: yahoo.fetch_chart(s, yr, "1d"))
        cutoff = local(now_utc(), series.exchange_tz).date() - timedelta(days=365 * years + 7)
        series.bars = [b for b in series.bars if b.day >= cutoff]
        return series

    def series(self, symbol: str, range_: str = "2y", interval: str = "1d", prepost: bool = False) -> Series:
        """Adapter for the paper book: daily bars, or the latest intraday prices."""
        return self.daily(symbol) if interval == "1d" else self.intraday(symbol)

    def today(self) -> date:
        return local(now_utc(), self.cfg.timezone).date()


def fail(msg: str) -> int:
    print(msg, file=sys.stderr)
    return 1


# ---- risk card -------------------------------------------------------------


def card_context(app: App, plan: Plan, offline: bool) -> CardContext:
    cfg = app.cfg
    group = PAPER if plan.is_paper else "real"
    actives = app.plans.active(group)
    others = [p for p in actives if p.plan_id != plan.plan_id]
    ideas = len(others) + (1 if plan.active else 0)
    acct = None if plan.is_paper else cfg.account(plan.account)
    if plan.is_paper:
        equity, cash, buffer = app.paper.equity_at_cost(), app.paper.state().cash, 0.0
    elif acct is not None and acct.equity is not None:
        equity, cash, buffer = acct.equity, acct.cash, acct.cash_buffer_pct
    else:
        equity, cash, buffer = cfg.account_equity, None, 0.0
    cur = (plan.currency or infer_currency(plan.ticker)).upper()

    def rate(currency: str) -> tuple[float | None, str | None]:
        if currency.upper() == cfg.base_currency:
            return 1.0, None
        if offline:
            return None, "not fetched (offline)"
        try:
            r, info = app.fx.rate(currency)
            return r, f"{info.source} USD/CAD {info.rate:.4f} ({fmt_day(info.day)})" if info else None
        except DataError as e:
            return None, str(e)

    fx, fx_note = rate(cur)

    # duplicates: another active plan on the same company (ticker, alias or underlying) in the same group
    company = cfg.same_company(plan.ticker)
    dupes = [f"{p.ticker} ({p.account}, {p.status})" for p in others if p.ticker in company]

    # total open risk: risk-to-stop across the group's other open positions, in base currency
    others_risk, risk_note = 0.0, None
    for p in others:
        if p.status != "open":
            continue
        r_native = p.risk_native()
        if not r_native:
            continue
        r, note = rate(p.currency or infer_currency(p.ticker))
        if r is None:
            others_risk, risk_note = None, f"{p.ticker} risk not converted ({note})"
            break
        others_risk += r_native * r
    total_eq = equity if plan.is_paper else cfg.total_equity()

    earnings, e_note = None, "not checked (offline)"
    if not offline:
        sym = cfg.underlying(plan.ticker)
        try:
            earnings, e_note = app.earnings(sym)
            e_note += f", fetched {fmt_time(now_utc(), cfg.timezone)}" + (f" (via {sym})" if sym != plan.ticker else "")
        except DataError as e:
            e_note = str(e)
    return CardContext(
        equity, cfg.base_currency, fx, fx_note, ideas, earnings, e_note, app.today(),
        cash_base=cash, cash_buffer_pct=buffer, duplicates=dupes, others_risk_base=others_risk,
        total_equity_base=total_eq, others_risk_note=risk_note,
    )


def print_card(app: App, plan: Plan, offline: bool = False) -> None:
    text, _ = risk_card(plan, app.cfg.rules, card_context(app, plan, offline))
    print(text)
    print(DISCLAIMER)


def _apply_plan_args(plan: Plan, args) -> str | None:
    """Apply --stop/--t1/--out-by. Returns an error message if a stop would move down."""
    if getattr(args, "stop", None) is not None:
        if plan.stop is not None and args.stop < plan.stop and not getattr(args, "override", False):
            return (
                f"New stop {args.stop:.2f} is below the current {plan.stop:.2f}. Your rules say stops only move up. "
                "Re-run with --override to record it anyway."
            )
        plan.stop = args.stop
    if getattr(args, "t1", None) is not None:
        plan.t1 = args.t1
    if getattr(args, "out_by", None) is not None:
        plan.out_by = args.out_by
    if getattr(args, "ack_earnings", False):
        plan.ack_earnings = True
    return None


def _reported_date(value: str | None) -> date | None:
    try:
        return parse_date(value)
    except ValueError:
        return None  # free-form time like "10:32"; the raw text is still recorded


def _trigger(args) -> dict | None:
    if getattr(args, "limit", None) is not None:
        return {"type": "limit", "price": args.limit}
    if getattr(args, "close_above", None) is not None:
        return {"type": "close_above", "price": args.close_above}
    if getattr(args, "zone", None):
        lo, hi = sorted(args.zone)
        return {"type": "zone", "low": lo, "high": hi}
    return None


def _vs(price: float, level: float) -> str:
    return f"{pct(price, level):+.1f}%"


# ---- commands --------------------------------------------------------------


def cmd_init(app: App, args) -> int:
    cfg = app.cfg
    if not cfg.from_file:
        print(f"No config.yaml; using built-in defaults ({cfg.base_currency}, benchmark {cfg.paper_book.benchmark}, time zone {cfg.timezone}).")
    n = app.plans.seed_from_config()
    print(f"State folder: {app.store.dir}")
    if n:
        print(f"Imported {n} swing holding(s) from config.yaml.")
    if cfg.paper_book.enabled and app.paper.start():
        print(f"Paper book started with {cfg.paper_book.starting_capital:,.2f} {cfg.base_currency}.")
    for msg in app.plans.config_drift():
        print(msg)
    return 0


def cmd_trade(app: App, args) -> int:
    t, acct = args.ticker.upper(), args.account
    if acct == PAPER:
        return fail("Paper trades go through `dh paper buy|sell`.")
    cur = (args.currency or infer_currency(t)).upper()
    plan = app.plans.find(t, acct)

    if args.side == "buy":
        if plan is None:
            plan = Plan(plan_id=new_id("plan"), account=acct, ticker=t, currency=cur)
        err = _apply_plan_args(plan, args)
        if err:
            return fail(err + " Nothing was recorded.")
        rec = app.plans.record_trade(account=acct, ticker=t, side="buy", shares=args.shares, price=args.price, currency=cur, reported_time=args.time, note=args.note or "")
        pos = app.plans.positions("real")[(acct, t)]
        plan.status = "open"
        plan.entry = round(pos["avg_cost"], 4)
        plan.shares = pos["shares"]
        plan.currency = cur
        plan.entry_date = plan.entry_date or _reported_date(args.time) or app.today()
        app.plans.save(plan, f"buy {args.shares:g} @ {args.price} recorded ({rec['id']})")
        app.plans.write_holdings()
        print(f"Recorded: BUY {args.shares:g} {t} @ {args.price:.2f} {cur}, account {acct}" + (f", {args.time}" if args.time else "") + ".")
        print_card(app, plan, args.offline)
        return 0

    before = app.plans.positions("real").get((acct, t))
    rec = app.plans.record_trade(account=acct, ticker=t, side="sell", shares=args.shares, price=args.price, currency=cur, reported_time=args.time, note=args.note or "")
    pos = app.plans.positions("real")[(acct, t)]
    notes = []
    if before and before["shares"] > 0:
        sold = min(args.shares, before["shares"])
        realized = (args.price - before["avg_cost"]) * sold
        line = f"Realized P&L on this sale: {realized:+,.2f} {cur} ({sold:g} sh, {args.price:.2f} vs your average cost {before['avg_cost']:.2f})"
        if cur != app.cfg.base_currency:
            if args.offline:
                line += f"; {app.cfg.base_currency} value not fetched (offline)"
            else:
                try:
                    on = _reported_date(args.time) or app.today()
                    r, info = app.fx.rate(cur, on=on)
                    line += f" = {realized * r:+,.2f} {app.cfg.base_currency} ({info.source} USD/CAD {info.rate:.4f}, {fmt_day(info.day)})"
                except DataError as e:
                    line += f"; {app.cfg.base_currency} value not shown: {e}"
        notes.append(line + ".")
    if plan is None:
        notes.append(f"No active plan for {t} in account {acct}; the sale is recorded without one.")
    else:
        plan.shares = max(pos["shares"], 0)
        if pos["shares"] <= 0:
            plan.status = "closed"
        elif plan.t1 is not None and not plan.t1_hit and args.price >= plan.t1:
            plan.t1_hit = True
            if plan.entry is not None and (plan.stop is None or plan.stop < plan.entry):
                notes.append(
                    f"Sold at/above T1 {plan.t1:.2f}. Your after-T1 rule moves the stop to breakeven ({plan.entry:.2f}). "
                    f"Record it with: dh plan update {t} --stop {plan.entry:.2f} --reason 'T1 hit, stop to breakeven'"
                )
        app.plans.save(plan, f"sell {args.shares:g} @ {args.price} recorded ({rec['id']})")
    if pos["shares"] < 0:
        notes.append(f"Sold more shares than the log shows held ({pos['shares']:g} remaining).")
    app.plans.write_holdings()
    print(
        f"Recorded: SELL {args.shares:g} {t} @ {args.price:.2f} {cur}, account {acct}"
        + (f", {args.time}" if args.time else "")
        + f". Remaining {max(pos['shares'], 0):g} shares. Exits are never rule-checked."
    )
    for n in notes:
        print(n)
    return 0


def cmd_plan_new(app: App, args) -> int:
    t, acct = args.ticker.upper(), args.account
    if acct == PAPER:
        return fail("Paper ideas go through `dh paper buy`.")
    if app.plans.find(t, acct):
        return fail(f"{t} already has an active plan in account {acct}. Use `dh plan update`.")
    plan = Plan(
        plan_id=new_id("plan"),
        account=acct,
        ticker=t,
        status="pending",
        stop=args.stop,
        t1=args.t1,
        out_by=args.out_by,
        shares=args.shares,
        trigger=_trigger(args),
        currency=infer_currency(t),
        ack_earnings=bool(args.ack_earnings),
    )
    app.plans.save(plan, args.reason or "new idea")
    print(f"Plan written for {t} ({acct}), pending until you report a buy.")
    print_card(app, plan, args.offline)
    return 0


def cmd_plan_update(app: App, args) -> int:
    t = args.ticker.upper()
    plan = app.plans.find(t, args.account)
    if plan is None:
        return fail(f"No active plan for {t} in account {args.account}.")
    before = (plan.stop, plan.t1, plan.out_by, plan.shares, plan.trigger, plan.ack_earnings)
    err = _apply_plan_args(plan, args)
    if err:
        return fail(err)
    if args.shares is not None and plan.status == "pending":
        plan.shares = args.shares
    trig = _trigger(args)
    if trig and plan.status == "pending":
        plan.trigger = trig
    after = (plan.stop, plan.t1, plan.out_by, plan.shares, plan.trigger, plan.ack_earnings)
    labels = ("stop", "T1", "out-by", "shares", "trigger", "earnings acknowledged")
    changes = [f"{lbl} {b} → {a}" for lbl, b, a in zip(labels, before, after) if b != a]
    if not changes:
        return fail("Nothing to change.")
    app.plans.save(plan, args.reason or "; ".join(changes))
    if not plan.is_paper:
        app.plans.write_holdings()
    print(f"{t} plan updated: {'; '.join(changes)}. Logged as a new entry; the previous one is kept.")
    print_card(app, plan, args.offline)
    return 0


def cmd_plan_levels(app: App, args) -> int:
    t = args.ticker.upper()
    if args.entry <= 0:
        return fail("--entry must be a positive price")
    try:
        series = app.daily(t)
    except DataError as e:
        return fail(f"[{t}] {e}")
    now = now_utc()
    bars = [b for b in series.bars if is_final(series, b, now)]
    if len(bars) < 20:
        return fail(f"[{t}] only {len(bars)} final daily bars; candidates need at least 20.")
    cands, atr = level_candidates(args.entry, bars, app.cfg.rules, args.atr_mult, args.t1_r)
    if args.json:
        print(json.dumps({"ticker": t, "entry": args.entry, "atr14": atr, "bars_through": bars[-1].day.isoformat(), "source": series.source, "candidates": cands}, indent=2, default=str))
        return 0
    for line in level_lines(t, args.entry, cands, atr, app.cfg.rules):
        print(line)
    print(f"Source: {series.source} daily bars through the {fmt_day(bars[-1].day)} close, fetched {fmt_time(series.fetched_at, app.cfg.timezone)}.")
    print(DISCLAIMER)
    return 0


def cmd_plan_drop(app: App, args) -> int:
    t = args.ticker.upper()
    plan = app.plans.find(t, args.account)
    if plan is None:
        return fail(f"No active plan for {t} in account {args.account}.")
    if plan.status == "open":
        return fail(f"{t} is an open position. Report the sale with `dh trade sell` and the plan closes itself.")
    plan.status = "closed"
    app.plans.save(plan, f"dropped: {args.reason}")
    print(f"{t} idea dropped ({args.reason}). Logged as a new entry.")
    return 0


def cmd_plan_show(app: App, args) -> int:
    plans = app.plans.active(None)
    if args.ticker:
        plans = [p for p in plans if p.ticker == args.ticker.upper()]
    if not plans:
        print("No active plans.")
    for p in plans:
        print(plan_line(p))
        if args.history:
            for e in reversed(app.plans.history(p.plan_id)):  # newest first
                when = fmt_time(parse_dt(e["ts"]), app.cfg.timezone)
                print(f"    {when}  {e.get('status')}  stop {e.get('stop')}  T1 {e.get('t1')}  out-by {e.get('out_by')}  ({e.get('reason')})")
    for msg in app.plans.config_drift():
        print(msg)
    return 0


def cmd_risk_card(app: App, args) -> int:
    t = args.ticker.upper()
    plan = app.plans.find(t, args.account) or (app.plans.find(t, PAPER) if args.account == "real" else None)
    if plan is None:
        return fail(f"No active plan for {t}. Write one with `dh plan new` or record a buy with `dh trade buy`.")
    print_card(app, plan, args.offline)
    return 0


def quote_lines(q: Quote, tz: str) -> list[str]:
    head = f"{q.symbol}" + (f" ({q.name})" if q.name else "") + f" {q.price:,.2f}"
    if q.change is not None:
        head += f", {q.change:+.2f}" + (f" ({q.change_pct:+.2f}%)" if q.change_pct is not None else "")
    out = [head]
    detail = []
    if q.prev_close is not None:
        detail.append(f"prior close {q.prev_close:,.2f}")
    if q.day_low is not None and q.day_high is not None:
        detail.append(f"day {q.day_low:,.2f}–{q.day_high:,.2f}")
    if q.volume is not None:
        detail.append(f"volume {q.volume:,.0f}")
    if q.low_52w is not None and q.high_52w is not None:
        detail.append(f"52-week {q.low_52w:,.2f}–{q.high_52w:,.2f}")
    if detail:
        out.append(" · ".join(detail))
    status = []
    if q.market_status:
        status.append(f"Market {q.market_status.lower()}")
    if q.last_trade:
        status.append(f"last trade {q.last_trade}" + (" (real-time)" if q.real_time else ""))
    if status:
        out.append(" · ".join(status))
    out += [f"Other session: {x}" for x in q.extra]
    out.append(f"Source: {q.source}, fetched {fmt_time(q.fetched_at, tz)}.")
    return out


def _held_lines(app: App, sym: str, price: float) -> list[str]:
    out = []
    plans = {(p.account, p.ticker): p for p in app.plans.active("real")}
    for (acct, t), pos in sorted(app.plans.positions("real").items()):
        if t != sym or pos["shares"] <= 0:
            continue
        line = f"You hold {pos['shares']:g} sh @ {pos['avg_cost']:.2f} ({acct}): {pct(pos['avg_cost'], price):+.1f}% vs your cost"
        plan = plans.get((acct, t))
        if plan and plan.stop is not None:
            line += f" · stop {plan.stop:.2f} ({_vs(price, plan.stop)})"
        if plan and plan.t1 is not None:
            line += f" · T1 {plan.t1:.2f} ({_vs(price, plan.t1)})" + (" hit" if plan.t1_hit else "")
        out.append(line)
    pp = app.paper.state().positions.get(sym)
    if pp:
        out.append(f"Paper book holds {pp.shares:g} sh @ {pp.avg_local:.2f}: {pct(pp.avg_local, price):+.1f}% vs paper cost")
    return out


def cmd_quote(app: App, args) -> int:
    for i, sym in enumerate(dict.fromkeys(s.upper() for s in args.tickers)):
        if i:
            print()
        try:
            q = app.quote(sym)
        except DataError as e:
            print(f"[{sym}] {e}")
            continue
        for line in quote_lines(q, app.cfg.timezone) + _held_lines(app, sym, q.price):
            print(line)
    print(DISCLAIMER)
    return 0


def cmd_holdings(app: App, args) -> int:
    if args.paper:
        print(app.paper.scorecard())
        return 0
    cfg = app.cfg
    positions = {k: v for k, v in app.plans.positions("real").items() if v["shares"] > 0}
    pending = [p for p in app.plans.active("real") if p.status == "pending"]
    if not positions and not pending:
        print("No holdings recorded yet. Tell Claude what you bought, or run: dh trade buy TICKER --shares N --price P")
        return 0

    plans = {(p.account, p.ticker): p for p in app.plans.active("real")}
    totals: dict[str, dict[str, float]] = {}
    gaps, sources = [], set()
    print(f"Holdings, {fmt_time(now_utc(), cfg.timezone)}")
    for (acct, t), pos in sorted(positions.items()):
        cur = pos["currency"] or infer_currency(t)
        shares, avg = pos["shares"], pos["avg_cost"]
        parts = [f"{t} ({acct}) {shares:g} sh @ {avg:.2f} {cur}"]
        try:
            q = app.quote(t)
            sources.add(q.source)
            value, cost = shares * q.price, shares * avg
            today = f", {q.change_pct:+.2f}% today" if q.change_pct is not None else ""
            parts += [f"last {q.price:,.2f}{today}", f"value {value:,.2f}", f"P&L {value - cost:+,.2f} ({pct(cost, value):+.1f}%)"]
            plan = plans.get((acct, t))
            if plan and plan.stop is not None:
                parts.append(f"stop {plan.stop:.2f} ({_vs(q.price, plan.stop)})")
            if plan and plan.t1 is not None:
                parts.append(f"T1 {plan.t1:.2f} ({_vs(q.price, plan.t1)})" + (" hit" if plan.t1_hit else ""))
            if plan and plan.out_by:
                parts.append(f"out by {fmt_day(plan.out_by)}")
            tot = totals.setdefault(cur, {"value": 0.0, "cost": 0.0})
            tot["value"] += value
            tot["cost"] += cost
        except DataError as e:
            parts.append("no price")
            gaps.append(f"[{t}] {e}")
        print(" | ".join(parts))

    for cur, tot in sorted(totals.items()):
        line = f"Total {cur}: value {tot['value']:,.2f} | P&L {tot['value'] - tot['cost']:+,.2f} ({pct(tot['cost'], tot['value']):+.1f}%)"
        if cur != cfg.base_currency:
            try:
                rate, info = app.fx.rate(cur)
                line += f" = {tot['value'] * rate:,.2f} {cfg.base_currency} ({info.source} USD/CAD {info.rate:.4f}, {fmt_day(info.day)})"
            except DataError as e:
                line += f" ({cfg.base_currency} value not shown: {e})"
        print(line)

    for p in pending:
        line = f"Idea {p.ticker} ({p.account}): {trigger_label(p.trigger)}"
        level = p.planned_entry()
        try:
            q = app.quote(p.ticker)
            sources.add(q.source)
            line += f" | last {q.price:,.2f}" + (f" ({pct(q.price, level):+.1f}% to the trigger)" if level else "")
        except DataError as e:
            gaps.append(f"[{p.ticker}] {e}")
        print(line)

    for g in gaps:
        print(g)
    if sources:
        print(f"Source: {', '.join(sorted(sources))} quotes. Each quote's own last-trade time: dh quote TICKER.")
    print(DISCLAIMER)
    return 0


EXPECTED_MOVES = "expected_moves.jsonl"


def _market_today() -> date:
    return now_utc().astimezone(earn.ET).date()


def cmd_expected_move(app: App, args) -> int:
    sym = args.ticker.upper()
    if not nasdaq.covers(sym):
        return fail(f"{sym}: options data comes from Nasdaq, which covers US listings only.")
    note = ""
    not_before = parse_date(args.after)
    if not_before is None:
        today = _market_today()
        try:
            dates, enote = app.earnings(sym)
        except DataError as e:
            dates, enote = None, str(e)
        upcoming = [d for d in dates or [] if d >= today]
        if upcoming:
            d, timing = upcoming[0], earn.timing_from_note(enote)
            not_before = earn.first_expiry_for(d, timing)
            note = f"Covers earnings {earn.long_day(d)}, {earn.TIMING_TEXT[timing]} ({enote})."
        else:
            not_before = today
            note = f"No upcoming earnings date found ({enote}); nearest expiry shown."
    try:
        q = app.quote(sym)
        rows = nasdaq.fetch_chain(sym, not_before)
    except DataError as e:
        print(f"[{sym}] {e}")
        return 1
    em = earn.straddle(sym, rows, q.price, not_before, now_utc(), f"{nasdaq.SOURCE} option chain")
    if em is None:
        print(f"[{sym}] no priced at-the-money options expiring on or after {earn.long_day(not_before)}")
        return 1
    print(em.line(app.cfg.timezone))
    if note:
        print(note)
    if q.market_status and q.market_status.lower() != "open":
        print(f"Market {q.market_status.lower()}: option quotes may be stale until the next session.")
    if read_only():
        print(f"Not saved: read-only run ({read_only()}).")
    elif not args.no_save:
        app.store.append(EXPECTED_MOVES, em.record(), "em")
        print(f"Saved to state/{EXPECTED_MOVES}; `dh reaction {sym}` compares against it after the report.")
    print(f"Source: {em.source}, {q.source} quote.")
    print(DISCLAIMER)
    return 0


def _ext_lines(sym: str, bars: list, reported: date, timing: str | None, base_day: date) -> list[str]:
    """Earnings-night after-hours (vs that day's close) and next-morning pre-market (vs the prior close)."""
    first_after = next((b.day for b in bars if b.day > base_day), None)
    out = []
    for x in nasdaq.extended_sessions(sym):
        if x.day is None or x.last is None:
            continue
        if x.label == "after-hours" and x.day == reported and timing != "before-open":
            ref = next((b for b in bars if b.day == x.day), None)
        elif x.label == "pre-market" and x.day > base_day and (first_after is None or x.day == first_after):
            ref = next((b for b in reversed(bars) if b.day < x.day), None)
        else:
            continue
        if ref is None:
            continue
        out.append(f"{x.label.capitalize()} {earn.long_day(x.day)}: {x.text()}; last {pct(ref.close, x.last):+.1f}% vs the {fmt_day(ref.day)} close {ref.close:.2f}.")
    return out


def cmd_reaction(app: App, args) -> int:
    sym = args.ticker.upper()
    tz = app.cfg.timezone
    gaps: list[str] = []
    sources: set[str] = set()

    reports: list[nasdaq.Report] = []
    if nasdaq.covers(sym):
        try:
            reports = nasdaq.fetch_reports(sym)
            sources.add(f"{nasdaq.SOURCE} earnings surprise table")
        except DataError as e:
            gaps.append(f"[{sym}] {e}")
    today = _market_today()
    reported = parse_date(args.reported) or next((r.reported for r in reports if r.reported <= today), None)
    if reported is None:
        return fail(f"{sym}: no past earnings report found. Pass --reported YYYY-MM-DD.")
    report = next((r for r in reports if r.reported == reported), None)

    timing, timing_src = args.timing, "--timing"
    if timing is None and nasdaq.covers(sym):
        try:
            timing = nasdaq.report_timing(sym, reported)
            timing_src = f"{nasdaq.SOURCE} earnings calendar"
        except DataError as e:
            gaps.append(f"[{sym}] {e}")

    print(f"{sym} earnings reaction, {fmt_time(now_utc(), tz)}")
    head = f"Report: {earn.long_day(reported)}, {earn.TIMING_TEXT[timing]}" + (f" ({timing_src})" if timing else "")
    if report:
        head += f". Fiscal quarter {report.fiscal_quarter}"
        if report.eps is not None and report.consensus is not None:
            head += f": EPS {report.eps:.2f} vs consensus {report.consensus:.2f}"
            if report.surprise_pct is not None:
                head += f" ({report.surprise_pct:+.1f}% surprise)"
    print(head + ".")

    try:
        series = app.daily(sym)
    except DataError as e:
        print(f"[{sym}] {e}")
        print(DISCLAIMER)
        return 1
    sources.add(f"{series.source} daily bars")
    r = earn.reaction(series, reported, timing)
    for line in r.lines:
        print(line)

    pre_idx = earn.pre_report_index(series.bars, reported, timing)
    base_day = series.bars[pre_idx].day if pre_idx is not None else reported
    if nasdaq.covers(sym) and pre_idx is not None:
        try:
            ext = _ext_lines(sym, series.bars, reported, timing, base_day)
            for line in ext:
                print(line)
            if ext:
                sources.add(f"{nasdaq.SOURCE} extended trading")
        except DataError as e:
            gaps.append(f"[{sym}] {e}")

    peers = [t.strip().upper() for t in (args.peers or "").split(",") if t.strip()]
    index = (args.index or app.cfg.sector_index.get(sym) or app.cfg.index_for(sym)).upper()
    groups: list[list[Series]] = [[series]]
    for group in (peers, [index]):
        loaded = []
        for t in dict.fromkeys(t for t in group if t != sym):
            try:
                loaded.append(app.daily(t))
            except DataError as e:
                gaps.append(f"[{t}] {e}")
        groups.append(loaded)
    for line in earn.session_table(groups, base_day):
        print(line)

    em = earn.snapshot_before(app.store.read(EXPECTED_MOVES), sym, reported, timing)
    if em:
        line = f"Options before the report: ±{em.pct:.1f}% by the {fmt_day(em.expiry)} expiry ({em.strike:g} straddle {em.straddle:.2f}, saved {fmt_time(em.at, tz)})"
        if r.reaction_pct is not None:
            line += f"; the first session moved {r.reaction_pct:+.1f}% vs the pre-report close"
        print(line + ".")
        sources.add("dh expected-move snapshot")
    else:
        print("Options before the report: no saved snapshot (run `dh expected-move` before a report to record one).")

    for line in _held_lines(app, sym, series.bars[-1].close):
        print(line)
    for g in gaps:
        print(g)
    print(f"Source: {', '.join(sorted(sources))}.")
    print(DISCLAIMER)
    return 0


def _ticker_events(app: App, sym: str, start: date, plans: list[Plan], on_watchlist: bool) -> tuple[list[ev.Event], list[str], str | None]:
    """(events, gaps, 'no date' note) for one ticker: its next earnings report and declared ex-dividend dates.
    An aliased ticker (a CDR) takes both from its underlying, labelled "(via NVDA)"."""
    out, gaps, no_date = [], [], None
    data_sym = app.cfg.underlying(sym)
    via = data_sym if data_sym != sym else None
    try:
        dates, note = app.earnings(data_sym)
    except DataError as e:
        dates, note = None, ""
        gaps.append(f"[{sym}] earnings date: {e}")
    if dates is None and note:
        no_date = f"{sym}" + (f" via {via}" if via else "") + f" ({note})"
    elif dates:
        timing = earn.timing_from_note(note)
        upcoming = [d for d in dates if d >= start]
        if timing is None and len(upcoming) == 1 and nasdaq.covers(data_sym):
            try:
                timing = nasdaq.report_timing(data_sym, upcoming[0])
            except DataError:
                pass
        from_nasdaq = note.startswith(nasdaq.SOURCE)
        source = f"{nasdaq.SOURCE} earnings date" if from_nasdaq else note.split(":")[0]
        out += ev.earnings_events(sym, dates, timing, source, from_nasdaq, start, plans, on_watchlist, via)
    if nasdaq.covers(data_sym):
        try:
            out += ev.dividend_events(sym, nasdaq.fetch_dividends(data_sym), start, plans, on_watchlist, via)
        except DataError as e:
            gaps.append(f"[{sym}] dividends: {e}")
    elif is_canadian(data_sym):
        try:
            cal = app.yahoo_calendar(data_sym)
            if cal.ex_dividend:
                pay = cal.dividend_date if cal.dividend_date and cal.dividend_date >= cal.ex_dividend else None
                div = nasdaq.Dividend(cal.ex_dividend, None, pay, None, "")
                out += ev.dividend_events(sym, [div], start, plans, on_watchlist, via, source=ev.YAHOO_DIVIDEND_SOURCE)
        except DataError as e:
            gaps.append(f"[{sym}] dividends: {e}")
    else:
        gaps.append(f"[{sym}] dividends: not checked (no source covers {data_sym})")
    return out, gaps, no_date


def _econ_events(start: date, end: date, countries: list[str]) -> tuple[list[ev.Event], list[str]]:
    """Key releases for each weekday in the window. A day with no listing is reported, not skipped silently;
    Nasdaq sometimes answers "no record" for a day it listed earlier."""
    rows: dict[date, list[nasdaq.EconRow]] = {}
    missing: list[date] = []
    gaps = []
    d = start
    while d <= end:
        if d.weekday() < 5:
            try:
                day_rows = nasdaq.fetch_econ_day(d)
            except DataError as e:
                gaps.append(f"economic calendar from {ev.long_day(d)} on: {e}")
                break
            if day_rows is None:
                missing.append(d)
            else:
                rows[d] = day_rows
        d += timedelta(days=1)
    warn = ev.econ_date_check(rows)
    return ev.key_releases([r for day_rows in rows.values() for r in day_rows], countries), ([warn] if warn else []) + ev.missing_econ_days(missing, list(rows)) + gaps


def _rate_decisions(start: date, end: date, countries: list[str]) -> tuple[list[ev.Event], list[str]]:
    """Fed (and, in Canadian scope, BoC) decisions from the official schedules."""
    out, gaps = [], []
    sources = [centralbanks.fetch_fomc] + ([centralbanks.fetch_boc] if ev.CANADA in countries else [])
    for fetch in sources:
        try:
            out += ev.central_bank_events(fetch(), start, end)
        except DataError as e:
            gaps.append(f"rate-decision schedule: {e}")
    return out, gaps


def _canadian_scope(cfg: Config, tickers: list[str]) -> bool:
    return cfg.base_currency == "CAD" or any(is_canadian(t) for t in tickers) or any(m.upper() == "TSX" for m in cfg.markets)


def build_calendar(app: App, tickers: list[str], start: date, end: date, macro: bool = True) -> dict:
    cfg = app.cfg
    plans = app.plans.active(None)
    tickers = [t.upper() for t in tickers] or list(dict.fromkeys([p.ticker for p in plans] + cfg.watchlist))
    canadian = _canadian_scope(cfg, tickers)
    events: list[ev.Event] = ev.market_events(start, end, tsx=canadian) + ev.outby_events(plans, start, end)
    gaps: list[str] = []
    no_dates: list[str] = []
    for sym in tickers:
        found, g, no_date = _ticker_events(app, sym, start, [p for p in plans if p.ticker == sym], sym in cfg.watchlist)
        events += found
        gaps += g
        if no_date:
            no_dates.append(no_date)
    countries = [ev.US] + ([ev.CANADA] if cfg.base_currency == "CAD" or any(is_canadian(t) for t in tickers) else [])
    if macro:
        found, g = _econ_events(start, end, countries)
        official, g2 = _rate_decisions(start, end, countries)
        events += ev.merge_official(found, official)
        gaps += g + g2
    if canadian:
        gap = ev.tsx_early_close_gap(start, end)
        if gap:
            gaps.append(gap)
    events = [e for e in events if e.day <= end or "inside your" in e.note]  # past the window: only what lands inside a hold
    return {"start": start, "end": end, "events": events, "gaps": gaps, "no_dates": no_dates, "countries": countries}


def calendar_json(data: dict, tz: str) -> dict:
    return {
        "start": data["start"].isoformat(), "end": data["end"].isoformat(), "timezone": tz,
        "events": [e.to_dict(tz) for e in sorted(data["events"], key=lambda e: (e.day, e.sort_at, e.text))],
        "no_earnings_date": data["no_dates"], "gaps": data["gaps"],
    }


def calendar_lines(data: dict, tz: str) -> list[str]:
    lines = ev.render(data["events"], data["start"], data["end"], tz)
    if data["no_dates"]:
        lines.append("No earnings date listed: " + "; ".join(data["no_dates"]) + ".")
    lines += data["gaps"]
    used = {s for e in data["events"] for s in e.source.split("; ")}
    countries = data["countries"]
    notes = {
        nasdaq.ECON_SOURCE: f"{nasdaq.ECON_SOURCE} (key {' and '.join('US' if c == ev.US else c for c in countries)} releases only; its times are Eastern)",
        ev.HOLIDAY_SOURCE: f"{ev.HOLIDAY_SOURCE}, computed (one-off closures aren't included)",
        ev.TSX_HOLIDAY_SOURCE: f"{ev.TSX_HOLIDAY_SOURCE}, computed (matches TSX's published 2026 and 2027 lists; one-off closures aren't included)",
        ev.TSX_EARLY_SOURCE: f"{ev.TSX_EARLY_SOURCE} (1:00 PM closes TSX lists year by year)",
        ev.YAHOO_DIVIDEND_SOURCE: f"{ev.YAHOO_DIVIDEND_SOURCE} (the ex-dividend date Yahoo lists; it gives no amount)",
        f"{nasdaq.SOURCE} earnings date": f"{nasdaq.SOURCE} earnings dates (from Zacks; marked expected until the company reports)",
        centralbanks.FED_SOURCE: f"{centralbanks.FED_SOURCE} (federalreserve.gov; no time of day)",
        centralbanks.BOC_SOURCE: f"{centralbanks.BOC_SOURCE} (bankofcanada.ca; no time of day)",
    }
    if used:
        lines.append("Sources: " + "; ".join(notes.get(s, s) for s in sorted(used)) + ".")
    return lines


def cmd_calendar(app: App, args) -> int:
    if args.days < 1:
        return fail("--days must be at least 1")
    start = app.today()
    data = build_calendar(app, args.tickers, start, start + timedelta(days=args.days - 1), not args.no_macro)
    if args.json:
        print(json.dumps(calendar_json(data, app.cfg.timezone), indent=2))
        return 0
    for line in calendar_lines(data, app.cfg.timezone):
        print(line)
    print(DISCLAIMER)
    return 0


def cmd_market_open(app: App, args) -> int:
    now = now_utc()
    if args.market:
        markets = [args.market.upper()]
    else:
        markets = list(dict.fromkeys("TSX" if m.upper() == "TSX" else "NYSE" for m in app.cfg.markets if m.upper() in ("NYSE", "NASDAQ", "TSX"))) or ["NYSE"]
    results = [ev.market_status(m, now) for m in markets]
    if not args.quiet:
        for _, why in results:
            print(why)
        print(f"Checked {fmt_time(now, app.cfg.timezone)} against {', '.join(sorted({ev.HOLIDAY_SOURCE if m == 'NYSE' else ev.TSX_HOLIDAY_SOURCE for m in markets}))}.")
    return 0 if any(ok for ok, _ in results) else 1


def _adhoc_alerts(app: App, now: datetime) -> tuple[list[Alert], list[str], list[str]]:
    """(alerts, status lines, gaps) for every active ad-hoc alert."""
    alerts, status, gaps = [], [], []
    for a in AdhocBook(app.store).active():
        try:
            s = app.daily(a.ticker)
        except DataError as e:
            gaps.append(f"[{a.ticker}] alert {a.alert_id}: {e}")
            continue
        last = s.bars[-1]
        prev = s.bars[-2].close if len(s.bars) >= 2 else None
        final = is_final(s, last, now)
        src = f"{s.source} {fmt_time(s.market_time() or s.fetched_at, app.cfg.timezone)}"
        status.append(f"alert {a.describe()} | {a.ticker} {last.close:.2f} ({fmt_day(last.day)} {'close' if final else 'live'})")
        hit = check_adhoc(a, last.day, last.close, last.low, last.high, prev, final, src)
        if hit:
            alerts.append(hit)
    return alerts, status, gaps


def _paper_note() -> str:
    return f"Paper fills not processed: read-only run ({read_only()})."


def cmd_watch(app: App, args) -> int:
    now = now_utc()
    dry = args.dry_run or bool(read_only())
    status, alerts, gaps, used = [], [], [], set()
    for p in app.plans.active("real"):
        try:
            s = app.daily(p.ticker)
        except DataError as e:
            gaps.append(f"[{p.ticker}] {e}")
            continue
        used.add(s.source)
        line, al = check_plan(app.cfg, p, s, now)
        status.append(line)
        alerts += al
    a_alerts, a_status, a_gaps = _adhoc_alerts(app, now)
    alerts += a_alerts
    gaps += a_gaps
    if not app.cfg.paper_book.enabled:
        paper = []
    elif read_only():
        paper = [_paper_note()]
    else:
        paper = app.paper.process(now)
    new = app.dispatcher.send(alerts, dry_run=dry)

    if args.json:
        print(json.dumps({"status": status, "alerts": a_status, "new_alerts": [a.text() for a in new], "gaps": gaps, "paper": paper}, indent=2))
        return 0
    if not args.quiet:
        if not status and not gaps and not a_status:
            print("No active plans in a real account. Record trades with `dh trade` or ideas with `dh plan new`.")
        for line in status + a_status:
            print(line)
        if status or a_status:
            print(f"Source: {', '.join(sorted(used)) or 'see each line'}, checked {fmt_time(now, app.cfg.timezone)}.")
    for a in new:
        print("\n" + a.text())
    for g in gaps:
        print(g)
    for m in paper:
        print(m)
    return 0


def _analytics_symbols(app: App) -> list[str]:
    seen: dict[str, None] = {}
    for p in app.plans.active(None):
        seen.setdefault(p.ticker)
    for t in app.cfg.watchlist:
        seen.setdefault(t)
    return list(seen)


def _run_analytics(app: App, sym: str, now: datetime) -> tuple[Analytics | None, list[str]]:
    gaps: list[str] = []
    try:
        daily = app.daily(sym)
    except DataError as e:
        return None, [f"[{sym}] {e}"]
    benches = {}
    for b in dict.fromkeys(filter(None, [app.cfg.index_for(sym), app.cfg.sector_index.get(sym)])):
        if b == sym:
            continue
        try:
            benches[b] = app.daily(b)
        except DataError as e:
            gaps.append(f"[{sym}] relative strength vs {b} skipped: {e}")
    ext = ext_src = None
    try:
        ext, ext_src = app.ext_hours(sym)
    except DataError as e:
        gaps.append(f"[{sym}] extended-hours data skipped: {e}")
    try:
        return compute_analytics(app.cfg, daily, now, benches, ext, ext_src), gaps
    except ValueError as e:
        return None, gaps + [f"[{sym}] {e}"]


def cmd_analytics(app: App, args) -> int:
    now = now_utc()
    symbols = [s.upper() for s in args.tickers] or _analytics_symbols(app)
    if not symbols:
        return fail("No tickers given, and there are no plans or watchlist names. Try: dh analytics NVDA")
    results, gaps = [], []
    for sym in symbols:
        a, g = _run_analytics(app, sym, now)
        gaps += g
        if a:
            results.append(a)
    if args.json:
        print(json.dumps({"analytics": [a.to_dict() for a in results], "gaps": gaps}, indent=2, default=str))
        return 0
    for a in results:
        print("\n".join(a.lines()))
        print()
    for g in gaps:
        print(g)
    return 0


def _cross_check(sym: str, primary: Series, now: datetime) -> tuple[str | None, str | None]:
    """Compare the primary source's last official close with the other source's.

    Returns (gap message, skip reason); both None when the closes agree within 0.1%.
    """
    final = [b for b in primary.bars if is_final(primary, b, now)]
    if not final:
        return None, None
    pb = final[-1]
    try:
        if primary.source == nasdaq.SOURCE:
            other = yahoo.fetch_chart(sym, "1mo", "1d")
        elif nasdaq.covers(sym):
            other = nasdaq.fetch_daily(sym)
        else:
            return None, None
    except DataError as e:
        return None, str(e)
    ob = next((b for b in reversed(other.bars) if b.day == pb.day and not b.provisional), None)
    if ob is None:
        return None, f"{other.source} has no {fmt_day(pb.day)} close yet"
    gap = pct(pb.close, ob.close)
    if abs(gap) >= 0.1:
        return (
            f"[{sym}] Price gap on {fmt_day(pb.day)}: {primary.source} close {pb.close:.2f} vs {other.source} {ob.close:.2f} "
            f"({gap:+.2f}%). Using {primary.source} (primary).",
            None,
        )
    return None, None


def cmd_close_check(app: App, args) -> int:
    now = now_utc()
    dry = args.dry_run or bool(read_only())
    status, alerts, gaps, checks = [], [], [], []
    skipped: dict[str, list[str]] = {}
    for p in app.plans.active("real"):
        try:
            s = app.daily(p.ticker)
        except DataError as e:
            gaps.append(f"[{p.ticker}] {e}")
            continue
        line, al = check_plan(app.cfg, p, s, now)
        status.append(line)
        alerts += al
        if p.status == "open":
            msg, skip = _cross_check(p.ticker, s, now)
            if msg:
                checks.append(msg)
            if skip:
                skipped.setdefault(skip, []).append(p.ticker)
    for reason, tickers in skipped.items():
        checks.append(f"Price cross-check skipped for {', '.join(tickers)}: {reason}")

    a_alerts, a_status, a_gaps = _adhoc_alerts(app, now)
    alerts += a_alerts
    gaps += a_gaps

    flagged, open_sessions = 0, []
    symbols = _analytics_symbols(app)
    for sym in symbols:
        a, g = _run_analytics(app, sym, now)
        gaps += g
        if a is None:
            continue
        if not a.final:
            open_sessions.append(sym)
        for f in a.flags:
            flagged += 1
            alerts.append(Alert(sym, f["rule"], f["level"], a.as_of, f["text"], [], a.sources[:1]))

    paper = []
    if app.cfg.paper_book.enabled and app.paper.state().started:
        if read_only():
            paper.append(_paper_note())
            paper.append(app.paper.scorecard(now))
        else:
            paper += app.paper.process(now)
            paper.append(app.paper.snapshot(now))
            paper.append(app.paper.scorecard(now))

    today = app.today()
    tomorrow = build_calendar(app, [], today, today + timedelta(days=1))

    new = app.dispatcher.send(alerts, dry_run=dry)
    if args.json:
        print(json.dumps({
            "status": status, "alerts": a_status, "new_alerts": [a.text() for a in new], "checks": checks, "gaps": gaps, "paper": paper,
            "tomorrow": calendar_json(tomorrow, app.cfg.timezone),
        }, indent=2))
        return 0
    print(f"After-close check, {fmt_time(now, app.cfg.timezone)}")
    for line in status + a_status:
        print(line)
    print(f"Analytics run on {len(symbols)} symbol(s); {flagged} rule match(es).")
    if open_sessions:
        print(f"No official close yet for: {', '.join(open_sessions)}. Close-based checks wait for it.")
    for c in checks:
        print(c)
    for a in new:
        print("\n" + a.text())
    for g in gaps:
        print(g)
    for m in paper:
        print("\n" + m if "\n" in m else m)
    print("\nTomorrow (same as `dh calendar --days 2`):")
    for line in calendar_lines(tomorrow, app.cfg.timezone):
        print("  " + line)
    return 0


def cmd_paper(app: App, args) -> int:
    if not app.cfg.paper_book.enabled:
        return fail("paper_book.enabled is false in config.yaml.")
    pb = app.paper
    cmd = args.paper_cmd
    if read_only() and cmd not in ("scorecard", "ledger"):
        return fail(f"Paper {cmd} records entries, so it doesn't run in a read-only run ({read_only()}).")
    if not read_only():
        pb.start()

    if cmd == "buy":
        t = args.ticker.upper()
        kind, price = ("limit", args.limit) if args.limit is not None else ("close_above", args.close_above) if args.close_above is not None else ("moc", None)
        existing = app.plans.find(t, PAPER)
        ideas = len(app.plans.active(PAPER)) + (0 if existing else 1)
        if ideas > app.cfg.rules.max_open_ideas:
            trig = {"type": kind, "price": price} if kind != "moc" else {"type": "moc"}
            preview = Plan(plan_id="preview", account=PAPER, ticker=t, status="pending", stop=args.stop, t1=args.t1, out_by=args.out_by,
                           shares=args.shares, trigger=trig, currency=infer_currency(t), ack_earnings=bool(args.ack_earnings))
            print_card(app, preview, args.offline)
            return fail(f"Paper order not placed: idea count {ideas}/{app.cfg.rules.max_open_ideas} is over rules.max_open_ideas.")
        shares = args.shares
        if shares is None:
            entry = price
            if entry is None:
                try:
                    entry = app.quote(t).price
                except DataError as e:
                    return fail(f"{e}. Pass --shares.")
            try:
                fx, _ = app.fx.rate(infer_currency(t))
            except DataError as e:
                return fail(f"{e}. Pass --shares.")
            shares, limit = sized_shares(entry, args.stop, app.cfg.rules, pb.equity_at_cost(), fx, pb.state().cash)
            if not shares:
                why = f" (limited by: {limit})" if limit else " (the stop must be below entry)"
                return fail(f"Could not size from your rules{why}. Pass --shares.")
        order, plan = pb.place_buy(t, kind, price, shares, args.stop, args.t1, args.out_by)
        if args.ack_earnings and not plan.ack_earnings:
            plan.ack_earnings = True
            app.plans.save(plan, "earnings inside the hold acknowledged")
        print(f"Paper order {order['order_id']}: BUY {shares:g} {t}, {trigger_label(plan.trigger)}. Fills only on real prices.")
        print_card(app, plan, args.offline)
        return 0

    if cmd == "sell":
        kind, price = ("limit", args.limit) if args.limit is not None else ("moc", None)
        try:
            order = pb.place_sell(args.ticker, kind, price, args.shares, args.all)
        except ValueError as e:
            return fail(str(e))
        qty = "all" if args.all else f"{args.shares:g}"
        print(f"Paper order {order['order_id']}: SELL {qty} {args.ticker.upper()} {kind}" + (f" {price:.2f}" if price is not None else "") + ". Exits are never blocked.")
        return 0

    if cmd == "cancel":
        if not pb.cancel(args.order_id):
            return fail(f"No open paper order {args.order_id}.")
        print(f"Cancelled {args.order_id}.")
        return 0

    if cmd == "process":
        now = now_utc()
        msgs = pb.process(now)
        for m in msgs or ["No paper fills."]:
            print(m)
        if args.eod:
            print(pb.snapshot(now))
        return 0

    if cmd == "scorecard":
        print(pb.scorecard())
        return 0

    if cmd == "ledger":
        for line in pb.ledger_lines(args.limit) or ["Ledger is empty."]:
            print(line)
        return 0
    return fail(f"unknown paper command {cmd}")


def cmd_fx(app: App, args) -> int:
    try:
        fx = usdcad()
    except DataError as e:
        return fail(str(e))
    print(f"USD/CAD {fx.rate:.4f} ({fmt_day(fx.day)}), {fx.source}, fetched {fmt_time(fx.fetched_at, app.cfg.timezone)}.")
    return 0


def _news_tickers(app: App) -> list[str]:
    held = [t for (_, t), pos in app.plans.positions("real").items() if pos["shares"] > 0]
    plans = [p.ticker for p in app.plans.active("real")]
    return list(dict.fromkeys(held + plans + app.cfg.watchlist + app.cfg.core_holdings))


def cmd_news(app: App, args) -> int:
    now = now_utc()
    tickers = [t.upper() for t in args.tickers] or _news_tickers(app)
    if not tickers:
        return fail("No tickers given, and there are no holdings, plans or watchlist names. Try: dh news NVDA")
    news, notes = nw.gather(app, tickers, args.hours, now)
    seen = app.store.load_json(nw.SEEN, {})
    nw.mark_new(news, seen, now)
    if not (args.dry_run or read_only()):
        added = nw.remember(news, seen, now)
        if added:
            app.store.save_json(nw.SEEN, {**seen, **added})
    elif read_only():
        notes.append(f"Seen items not recorded: read-only run ({read_only()}).")
    if args.json:
        print(json.dumps({
            "hours": args.hours,
            "tickers": [{"ticker": tn.ticker, "via": tn.data_symbol if tn.data_symbol != tn.ticker else None, "move": tn.move, "moving": tn.moving,
                         "plan": tn.plan, "notes": tn.notes, "items": [i.to_dict(app.cfg.timezone) for i in tn.items if i.new or args.all]} for tn in news],
            "notes": notes,
        }, indent=2))
        return 0
    for line in nw.render(news, notes, args.hours, now, app.cfg.timezone, args.all, args.quiet, app.cfg.alerts.news_move_pct):
        print(line)
    return 0


def cmd_financials(app: App, args) -> int:
    t = args.ticker.upper()
    sym = app.cfg.underlying(t)
    via = sym if sym != t else None
    try:
        client = SecClient(app.cfg.sec_user_agent)
        hit = client.lookup(sym)
        if hit is None:
            where = "Canadian-only issuers file on SEDAR+" if is_canadian(sym) else "SEC lists no filer with this ticker"
            print(f"{t}" + (f" (via {via})" if via else "") + f": not covered (no SEC filings; {where}).")
            return 0
        cik, company = hit
        facts = client.companyfacts(cik)
    except DataError as e:
        return fail(f"[{t}] {e}")
    rep = fin.build(t, company, facts, args.quarters)
    if rep is None:
        print(f"{t}: not covered ({company} files no us-gaap or ifrs-full facts in SEC XBRL).")
        return 0
    if args.json:
        print(json.dumps(fin.to_dict(rep), indent=2, default=str))
        return 0
    for line in fin.lines(rep, via):
        print(line)
    return 0


def cmd_odds(app: App, args) -> int:
    t = args.ticker.upper()
    rules, sc_cfg = app.cfg.rules, app.cfg.scan
    if args.close_above is not None:
        level = args.close_above
        trig = lambda p, i: su.close_above(p, i, level) is not None  # noqa: E731
        rule_text = f"first close above {level:.2f}"
    else:
        name = args.rule
        trig = lambda p, i: su.match(name, p, i, app.cfg.alerts.relative_volume_flag, sc_cfg) is not None  # noqa: E731
        rule_text = {"breakout20": f"close above the prior 20-day closing high on ≥{app.cfg.alerts.relative_volume_flag:g}x 20-day volume",
                     "reclaim20": "close back above a rising 20-day MA",
                     "oversold-bounce": "RSI(14) under 30 within 5 sessions, then a close above the prior day's high"}[name]
    if args.stop_atr is not None:
        mult = args.stop_atr
        stop_at = lambda p, i, entry: entry - mult * p.atr[i] if p.atr[i] else None  # noqa: E731
        stop_text = f"stop {mult:g}x ATR(14) under entry"
    else:
        pct_ = args.stop_pct
        stop_at = lambda p, i, entry: entry * (1 - pct_ / 100)  # noqa: E731
        stop_text = f"stop {pct_:g}% under entry"
    t1_pct = args.t1_pct if args.t1_pct is not None else rules.target_1_pct[0]
    frac = "half" if abs(rules.t1_sell_fraction - 0.5) < 1e-9 else f"{rules.t1_sell_fraction:.0%}"
    setup_text = (
        f"Entry on the trigger day's close · {stop_text}, exits only on a close below · T1 +{t1_pct:g}%: sell {frac}, stop to breakeven, "
        f"then trail under higher swing lows · time out after {args.hold_weeks:g} weeks at that day's close · no overlapping trades"
    )
    try:
        series = app.daily_years(t, args.years)
    except DataError as e:
        return fail(f"[{t}] {e}")
    now = now_utc()
    bars = [b for b in series.bars if is_final(series, b, now)]
    res = od.simulate(bars, trig, stop_at, t1_pct, args.hold_weeks, rules)
    if len(bars) < 252 * args.years * 0.9:
        res.notes.append(f"Only {len(bars)} daily bars were available for the {args.years}-year window.")
    if args.json:
        print(json.dumps({"ticker": t, "rule": rule_text, "setup": setup_text, "source": series.source, **od.to_dict(res)}, indent=2))
        return 0
    for line in od.lines(t, rule_text, setup_text, res, f"{series.source}, final closes"):
        print(line)
    print(DISCLAIMER)
    return 0


def cmd_scan(app: App, args) -> int:
    names = [u.strip().lower() for u in args.universe.split(",") if u.strip()]
    bad = [u for u in names if u not in (*sc.UNIVERSES, "watchlist")]
    if bad:
        return fail(f"unknown universe {', '.join(bad)}; use sp500, tsx60, watchlist")
    setups = [args.setup] if args.setup else list(sc.ALL_SETUPS)
    res = sc.run(app, names, setups, now_utc())
    if args.json:
        print(json.dumps(sc.to_dict(res), indent=2))
        return 0
    for line in sc.lines(res, setups, app.cfg.timezone):
        print(line)
    return 0


def cmd_alert(app: App, args) -> int:
    book = AdhocBook(app.store)
    if args.alert_cmd == "list":
        alerts = book.active()
        for a in alerts:
            print(a.describe() + f" (set {fmt_time(parse_dt(a.created), app.cfg.timezone)})")
        if not alerts:
            print("No alerts set. Add one with: dh alert add TICKER --close-below X")
        return 0
    if read_only():
        return fail(f"dh alert {args.alert_cmd} records an entry, so it doesn't run in a read-only run ({read_only()}).")
    if args.alert_cmd == "remove":
        if not book.remove(args.alert_id):
            return fail(f"No active alert {args.alert_id}. See: dh alert list")
        print(f"Alert {args.alert_id} removed (logged as a new entry; the original stays in state/alerts.jsonl).")
        return 0
    kind, level = next((k, getattr(args, k)) for k in ALERT_KINDS if getattr(args, k) is not None)
    if level <= 0:
        return fail("the alert level must be positive")
    a = book.add(args.ticker, kind, level, args.note or "")
    print(f"Alert set: {a.describe()}. `dh watch` and `dh close-check` check it; it fires once.")
    return 0


def cmd_migrate_home(app: App, args) -> int:
    dest = Path(os.environ.get("DH_HOME") or "~/.diamond-hands").expanduser()
    m = home.migrate(ROOT, dest, args.dry_run)
    print(m.message)
    if args.dry_run and m.files:
        for f in m.files[:50]:
            print(f"  {f}")
        if len(m.files) > 50:
            print(f"  … and {len(m.files) - 50} more")
    return 0 if (m.verified or args.dry_run or not m.files) else 1


# ---- parser ----------------------------------------------------------------


def _plan_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--stop", type=float, help="close-based stop")
    p.add_argument("--t1", type=float, help="first target (sell half)")
    p.add_argument("--out-by", type=date.fromisoformat, help="YYYY-MM-DD")


def _trigger_args(p: argparse.ArgumentParser, required: bool) -> None:
    g = p.add_mutually_exclusive_group(required=required)
    g.add_argument("--limit", type=float, help="buy limit price")
    g.add_argument("--close-above", type=float, help="buy on the first close above this price")
    g.add_argument("--zone", type=float, nargs=2, metavar=("LOW", "HIGH"), help="buy zone")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="dh", description="Diamond Hands: facts-first swing-trading partner. It never places orders.")
    p.add_argument("--config", type=Path, default=None, help="path to config.yaml; its folder holds state/ and logs/ (default: $DH_HOME or ~/.diamond-hands)")
    p.add_argument("--now", help="pin the clock to an ISO time with offset, e.g. 2026-11-27T16:05-05:00 (also DH_NOW); the run is read-only")
    p.add_argument("--replay", help="serve every price/data request from this folder of saved responses (also DH_REPLAY); the run is read-only")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="create state/, import config.yaml swing holdings once, start the paper book")
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("quote", help="current price of any ticker, plus your holding if you have one")
    s.add_argument("tickers", nargs="+")
    s.set_defaults(func=cmd_quote)

    s = sub.add_parser("expected-move", help="options-implied move (at-the-money straddle) before an earnings report; saves a snapshot")
    s.add_argument("ticker")
    s.add_argument("--after", help="first expiry on or after YYYY-MM-DD (default: the one covering the next earnings report)")
    s.add_argument("--no-save", action="store_true", help="print only; don't save the snapshot")
    s.set_defaults(func=cmd_expected_move)

    s = sub.add_parser("reaction", help="how the stock traded around its latest earnings report, vs peers and the index")
    s.add_argument("ticker")
    s.add_argument("--reported", help="report date YYYY-MM-DD (default: the latest report)")
    s.add_argument("--timing", choices=earn.TIMINGS, help="when the report came out, if the source doesn't say")
    s.add_argument("--peers", help="comma-separated peer tickers, e.g. AMD,AVGO,TSM")
    s.add_argument("--index", help="index ETF to compare with (default: the configured benchmark)")
    s.set_defaults(func=cmd_reaction)

    s = sub.add_parser("calendar", help="earnings, ex-dividend dates, key economic releases, NYSE and TSX holidays and early closes, out-by dates; soonest first")
    s.add_argument("tickers", nargs="*", help="default: every active plan plus the watchlist")
    s.add_argument("--days", type=int, default=ev.DEFAULT_DAYS, help=f"window length in days, starting today (default {ev.DEFAULT_DAYS})")
    s.add_argument("--no-macro", action="store_true", help="skip the economic calendar")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_calendar)

    s = sub.add_parser("holdings", help="what you hold, priced now, with P&L and distance to stop and T1")
    s.add_argument("--paper", action="store_true", help="show the paper book instead")
    s.set_defaults(func=cmd_holdings)

    s = sub.add_parser("trade", help="record a trade you made in a real account")
    s.add_argument("side", choices=["buy", "sell"])
    s.add_argument("ticker")
    s.add_argument("--shares", type=float, required=True)
    s.add_argument("--price", type=float, required=True)
    s.add_argument("--account", default="real", help="account label, e.g. TFSA, FHSA or RRSP (default: real)")
    s.add_argument("--time", help="when you traded, as reported (e.g. '2026-11-14 10:32')")
    s.add_argument("--currency", help="override the currency inferred from the ticker")
    s.add_argument("--note")
    _plan_args(s)
    s.add_argument("--ack-earnings", action="store_true", help="record that you know earnings fall inside the hold")
    s.add_argument("--override", action="store_true", help="allow lowering an existing stop")
    s.add_argument("--offline", action="store_true", help="skip FX and earnings lookups on the risk card")
    s.set_defaults(func=cmd_trade)

    plan = sub.add_parser("plan", help="trade plans")
    psub = plan.add_subparsers(dest="plan_cmd", required=True)

    s = psub.add_parser("new", help="write a plan for a new idea (pending until you buy)")
    s.add_argument("ticker")
    _trigger_args(s, required=True)
    _plan_args(s)
    s.add_argument("--ack-earnings", action="store_true", help="record that you know earnings fall inside the hold")
    s.add_argument("--shares", type=float)
    s.add_argument("--account", default="real")
    s.add_argument("--reason")
    s.add_argument("--offline", action="store_true")
    s.set_defaults(func=cmd_plan_new)

    s = psub.add_parser("update", help="change stop / T1 / out-by (logged as a new entry)")
    s.add_argument("ticker")
    _plan_args(s)
    _trigger_args(s, required=False)
    s.add_argument("--shares", type=float, help="planned shares (pending ideas only)")
    s.add_argument("--ack-earnings", action="store_true", help="record that you know earnings fall inside the hold")
    s.add_argument("--account", default="real")
    s.add_argument("--reason")
    s.add_argument("--override", action="store_true", help="allow lowering a stop")
    s.add_argument("--offline", action="store_true")
    s.set_defaults(func=cmd_plan_update)

    s = psub.add_parser("levels", help="candidate close-based stops and T1s for an entry, measured against your rules (picks none)")
    s.add_argument("ticker")
    s.add_argument("--entry", type=float, required=True, help="the entry price you have in mind")
    s.add_argument("--atr-mult", type=float, default=2.0, help="ATR(14) multiple for the ATR candidate (default 2)")
    s.add_argument("--t1-r", type=float, default=1.5, help="extra R multiple to show T1 at, besides 1R and 2R (default 1.5)")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_plan_levels)

    s = psub.add_parser("drop", help="drop a pending idea")
    s.add_argument("ticker")
    s.add_argument("--account", default="real")
    s.add_argument("--reason", required=True)
    s.set_defaults(func=cmd_plan_drop)

    s = psub.add_parser("show", help="list active plans")
    s.add_argument("ticker", nargs="?")
    s.add_argument("--history", action="store_true", help="show every entry, newest first")
    s.set_defaults(func=cmd_plan_show)

    s = sub.add_parser("risk-card", help="print the risk card for a plan")
    s.add_argument("ticker")
    s.add_argument("--account", default="real")
    s.add_argument("--offline", action="store_true")
    s.set_defaults(func=cmd_risk_card)

    s = sub.add_parser("watch", help="price/level watch for real plans and your own alerts; processes paper fills")
    s.add_argument("--json", action="store_true")
    s.add_argument("--quiet", action="store_true", help="print only new alerts, data gaps and paper fills")
    s.add_argument("--dry-run", action="store_true", help="don't mark alerts as sent")
    s.set_defaults(func=cmd_watch)

    s = sub.add_parser("analytics", help="volume, candles, trend and levels")
    s.add_argument("tickers", nargs="*")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_analytics)

    s = sub.add_parser("close-check", help="after-close: close-based stops, your alerts, analytics flags, trailing stops, paper scorecard, tomorrow's events")
    s.add_argument("--json", action="store_true")
    s.add_argument("--dry-run", action="store_true", help="don't mark alerts as sent")
    s.set_defaults(func=cmd_close_check)

    paper = sub.add_parser("paper", help="paper book")
    ppsub = paper.add_subparsers(dest="paper_cmd", required=True)

    s = ppsub.add_parser("buy", help="place a paper buy with its plan")
    s.add_argument("ticker")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--limit", type=float)
    g.add_argument("--close-above", type=float)
    g.add_argument("--moc", action="store_true", help="buy at the next official close")
    s.add_argument("--shares", type=float, help="default: size to your risk and position rules")
    s.add_argument("--stop", type=float, required=True)
    s.add_argument("--t1", type=float)
    s.add_argument("--out-by", type=date.fromisoformat)
    s.add_argument("--ack-earnings", action="store_true", help="record that you know earnings fall inside the hold")
    s.add_argument("--offline", action="store_true")
    s.set_defaults(func=cmd_paper)

    s = ppsub.add_parser("sell", help="place a paper sell")
    s.add_argument("ticker")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--limit", type=float)
    g.add_argument("--moc", action="store_true")
    q = s.add_mutually_exclusive_group(required=True)
    q.add_argument("--shares", type=float)
    q.add_argument("--all", action="store_true")
    s.set_defaults(func=cmd_paper)

    s = ppsub.add_parser("cancel", help="cancel an open paper order")
    s.add_argument("order_id")
    s.set_defaults(func=cmd_paper)

    s = ppsub.add_parser("process", help="check open orders, stops and targets against real prices")
    s.add_argument("--eod", action="store_true", help="also record today's equity")
    s.set_defaults(func=cmd_paper)

    s = ppsub.add_parser("scorecard", help="equity, cash, positions, P&L vs benchmark")
    s.set_defaults(func=cmd_paper)

    s = ppsub.add_parser("ledger", help="ledger entries, newest first")
    s.add_argument("--limit", type=int, default=20)
    s.set_defaults(func=cmd_paper)

    s = sub.add_parser("fx", help="latest Bank of Canada USD/CAD rate")
    s.set_defaults(func=cmd_fx)

    s = sub.add_parser("market-open", help="exit 0 when the market is open now, 1 when closed (weekend, holiday, after the close); prints why")
    s.add_argument("--market", type=str.upper, choices=ev.MARKETS, help="NYSE or TSX (default: any market in config `markets`)")
    s.add_argument("--quiet", action="store_true", help="print nothing; use the exit code")
    s.set_defaults(func=cmd_market_open)

    s = sub.add_parser("news", help="SEC filings and headlines for holdings, plans and the watchlist; new items only")
    s.add_argument("tickers", nargs="*", help="default: holdings, active plans, watchlist and core holdings")
    s.add_argument("--hours", type=float, default=48, help="look back this many hours (default 48)")
    s.add_argument("--all", action="store_true", help="include items already shown")
    s.add_argument("--quiet", action="store_true", help="print only new items; nothing when there are none")
    s.add_argument("--json", action="store_true")
    s.add_argument("--dry-run", action="store_true", help="don't record items as seen")
    s.set_defaults(func=cmd_news)

    s = sub.add_parser("financials", help="reported quarterly financials from SEC XBRL: revenue, margins, net income, diluted EPS, YoY, TTM")
    s.add_argument("ticker")
    s.add_argument("--quarters", type=int, default=6, help="how many quarters to show (default 6)")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_financials)

    s = sub.add_parser("odds", help="replay your swing rules on a ticker's daily history: T1 first vs stopped vs timed out")
    s.add_argument("ticker")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--close-above", type=float, help="trigger: the first close above this price")
    g.add_argument("--rule", choices=("breakout20", "reclaim20", "oversold-bounce"), help="trigger: a daily setup rule")
    g2 = s.add_mutually_exclusive_group()
    g2.add_argument("--stop-atr", type=float, help="stop this many ATR(14) under the entry")
    g2.add_argument("--stop-pct", type=float, default=8.0, help="stop this many percent under the entry (default 8)")
    s.add_argument("--t1-pct", type=float, help="T1 this many percent over the entry (default: the low end of rules.target_1_pct)")
    s.add_argument("--hold-weeks", type=float, default=6.0, help="time out after this many weeks (default 6)")
    s.add_argument("--years", type=int, default=3, help="years of daily history (default 3)")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_odds)

    s = sub.add_parser("scan", help="which names matched daily setups today (facts, alphabetical, no ranking)")
    s.add_argument("--universe", default="sp500,tsx60,watchlist", help="comma-separated: sp500, tsx60, watchlist (default: all three)")
    s.add_argument("--setup", choices=sc.ALL_SETUPS, help="only this setup")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_scan)

    alert = sub.add_parser("alert", help="your own price alerts, checked by watch and close-check (each fires once)")
    asub = alert.add_subparsers(dest="alert_cmd", required=True)
    s = asub.add_parser("add", help="set an alert")
    s.add_argument("ticker")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--close-below", dest="close_below", type=float, help="an official close below this price")
    g.add_argument("--close-above", dest="close_above", type=float, help="an official close above this price")
    g.add_argument("--below", type=float, help="trades at or below this price (intraday touch)")
    g.add_argument("--above", type=float, help="trades at or above this price (intraday touch)")
    g.add_argument("--move", type=float, metavar="PCT", help="moves at least this percent vs the prior close")
    s.add_argument("--note")
    s.set_defaults(func=cmd_alert)
    s = asub.add_parser("list", help="active alerts")
    s.set_defaults(func=cmd_alert)
    s = asub.add_parser("remove", help="remove an alert (appends a 'removed' entry)")
    s.add_argument("alert_id")
    s.set_defaults(func=cmd_alert)

    s = sub.add_parser("migrate-home", help="copy config.yaml, state/ and logs/ from the repo folder to DH_HOME (~/.diamond-hands); never deletes")
    s.add_argument("--dry-run", action="store_true", help="list what would be copied")
    s.set_defaults(func=cmd_migrate_home)
    return p


def _runtime(args) -> None:
    """Per-run settings: the clock, record/replay, and read-only mode. Each run starts from a clean slate."""
    nasdaq.reset()
    yahoo.reset()
    now = args.now or os.environ.get("DH_NOW")
    pin_now(parse_now(now) if now else None)
    replay = args.replay or os.environ.get("DH_REPLAY")
    if replay and not Path(replay).is_dir():
        raise ValueError(f"--replay {replay}: no such folder")
    http.configure(replay, os.environ.get("DH_RECORD"))
    reasons = []
    if pinned() is not None:
        reasons.append("the clock is pinned with --now/DH_NOW, so new entries would be backdated")
    if replay:
        reasons.append("data is replayed from saved responses")
    set_read_only("; ".join(reasons) or None)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        _runtime(args)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2
    if cfg.legacy_home and args.func is not cmd_migrate_home:
        print(f"Note: your data is in the repo folder ({cfg.root}). Run `dh migrate-home` to copy it to ~/.diamond-hands.", file=sys.stderr)
    try:
        return args.func(App(cfg), args) or 0
    except ReadOnlyError as e:
        print(f"{e}. Run without --now/--replay to record anything.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
