"""Reported financials from SEC XBRL company facts: revenue, margins, net income, diluted EPS, YoY and TTM.

Every value is a fact the company filed, or arithmetic on filed facts:
  - Q4 is derived as the fiscal-year value (10-K / 40-F) minus Q1-Q3, and labelled "derived".
  - Q4 diluted EPS is never derived (share counts differ between quarters); it shows "—".
  - Gross profit falls back to revenue minus cost of revenue when only those are filed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from . import DISCLAIMER
from .data.sec import XBRL_SOURCE
from .indicators import pct

CONCEPTS: dict[str, dict[str, list[str]]] = {
    "us-gaap": {
        "revenue": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet"],
        "gross_profit": ["GrossProfit"],
        "cost_of_revenue": ["CostOfRevenue", "CostOfGoodsAndServicesSold"],
        "operating_income": ["OperatingIncomeLoss"],
        "net_income": ["NetIncomeLoss", "ProfitLoss"],
        "eps_diluted": ["EarningsPerShareDiluted"],
    },
    "ifrs-full": {
        "revenue": ["Revenue", "RevenueFromContractsWithCustomers"],
        "gross_profit": ["GrossProfit"],
        "cost_of_revenue": ["CostOfSales"],
        "operating_income": ["ProfitLossFromOperatingActivities"],
        "net_income": ["ProfitLossAttributableToOwnersOfParent", "ProfitLoss"],
        "eps_diluted": ["DilutedEarningsLossPerShare", "BasicAndDilutedEarningsLossPerShare"],
    },
}
FLOWS = ("revenue", "gross_profit", "cost_of_revenue", "operating_income", "net_income")
LABELS = {"revenue": "revenue", "gross_profit": "gross profit", "operating_income": "operating income", "net_income": "net income", "eps_diluted": "diluted EPS"}
NONE = "—"


@dataclass(frozen=True)
class Fact:
    start: date
    end: date
    val: float
    form: str
    filed: date
    concept: str
    derived: bool = False

    @property
    def days(self) -> int:
        return (self.end - self.start).days

    def cite(self) -> str:
        return f"{XBRL_SOURCE}, {self.form} filed {self.filed.isoformat()}" + (" minus Q1–Q3 (derived)" if self.derived else "")


def _is_quarter(f: Fact) -> bool:
    return 80 <= f.days <= 100


def _is_year(f: Fact) -> bool:
    return 350 <= f.days <= 380


def _near(a: date, b: date, days: int = 6) -> bool:
    return abs((a - b).days) <= days


def _unit_rows(units: dict, per_share: bool) -> tuple[str | None, list[dict]]:
    keys = [k for k in units if ("/shares" in k) == per_share and (per_share or (len(k) == 3 and k.isalpha()))]
    if not keys:
        return None, []
    best = max(keys, key=lambda k: len(units[k]))
    return best, units[best]


def period_facts(tax: dict, concepts: list[str], per_share: bool = False) -> tuple[dict[tuple[date, date], Fact], str | None, dict[tuple[date, date], Fact]]:
    """Per (start, end): the value from the highest-priority concept, latest filing (restatements win).
    Also returns the unit and, per period, the earliest filing (the report where the period was current)."""
    best: dict[tuple[date, date], tuple[int, Fact]] = {}
    first: dict[tuple[date, date], Fact] = {}
    unit_used = None
    for prio, concept in enumerate(concepts):
        unit, rows = _unit_rows(((tax.get(concept) or {}).get("units")) or {}, per_share)
        if not rows:
            continue
        unit_used = unit_used or unit
        for r in rows:
            try:
                f = Fact(date.fromisoformat(r["start"]), date.fromisoformat(r["end"]), float(r["val"]), str(r.get("form") or ""), date.fromisoformat(r["filed"]), concept)
            except (KeyError, TypeError, ValueError):
                continue
            key = (f.start, f.end)
            cur = best.get(key)
            if cur is None or prio < cur[0] or (prio == cur[0] and f.filed > cur[1].filed):
                best[key] = (prio, f)
            if key not in first or f.filed < first[key].filed:
                first[key] = f
    return {k: v for k, (_, v) in best.items()}, unit_used, first


def derive_q4(periods: dict[tuple[date, date], Fact]) -> dict[tuple[date, date], Fact]:
    """Add a derived Q4 for each fiscal year that has Q1-Q3 but no filed Q4."""
    quarters = sorted((f for f in periods.values() if _is_quarter(f)), key=lambda f: f.start)
    out = dict(periods)
    for year in (f for f in periods.values() if _is_year(f)):
        if any(_is_quarter(q) and _near(q.end, year.end, 3) for q in quarters):
            continue
        chain, cursor = [], year.start
        for _ in range(3):
            q = next((q for q in quarters if _near(q.start, cursor)), None)
            if q is None:
                break
            chain.append(q)
            cursor = q.end + timedelta(days=1)
        if len(chain) != 3 or chain[-1].end >= year.end:
            continue
        start = chain[-1].end + timedelta(days=1)
        out[(start, year.end)] = Fact(start, year.end, year.val - sum(q.val for q in chain), year.form, year.filed, year.concept, derived=True)
    return out


@dataclass
class Row:
    start: date
    end: date
    fiscal: str  # e.g. "Q2 FY2027" when the original filing says so
    values: dict[str, float | None]
    yoy: dict[str, float | None]
    derived: bool
    cite: str


@dataclass
class Report:
    ticker: str
    company: str
    taxonomy: str
    currency: str | None
    rows: list[Row]
    annual: list[Row]
    ttm: dict[str, float | None] | None
    ttm_note: str | None
    notes: list[str] = field(default_factory=list)
    latest_filing: str | None = None


def build(ticker: str, company: str, facts: dict, quarters: int = 6) -> Report | None:
    """None when the company files neither us-gaap nor ifrs-full facts."""
    all_facts = (facts or {}).get("facts") or {}
    taxonomy = next((t for t in ("us-gaap", "ifrs-full") if t in all_facts), None)
    if taxonomy is None:
        return None
    tax = all_facts[taxonomy]
    series: dict[str, dict[tuple[date, date], Fact]] = {}
    firsts: dict[tuple[date, date], Fact] = {}
    currency = None
    for metric, names in CONCEPTS[taxonomy].items():
        per, unit, first = period_facts(tax, names, per_share=metric == "eps_diluted")
        if metric in FLOWS:
            per = derive_q4(per)
            currency = currency or unit
        series[metric] = per
        for k, f in first.items():
            if k not in firsts or f.filed < firsts[k].filed:
                firsts[k] = f

    def value(metric: str, key: tuple[date, date]) -> Fact | None:
        return series[metric].get(key)

    def gross(key) -> float | None:
        gp = value("gross_profit", key)
        if gp:
            return gp.val
        rev, cost = value("revenue", key), value("cost_of_revenue", key)
        return rev.val - cost.val if rev and cost else None

    anchor = "revenue" if series["revenue"] else "net_income"
    q_keys = sorted((k for k, f in series[anchor].items() if _is_quarter(f)), key=lambda k: k[1], reverse=True)
    y_keys = sorted((k for k, f in series[anchor].items() if _is_year(f)), key=lambda k: k[1], reverse=True)
    notes: list[str] = []
    if not series["gross_profit"] and not series["cost_of_revenue"]:
        notes.append(f"gross margin: {NONE} ({taxonomy} has no gross profit or cost of revenue concept for this company)")
    for metric in ("revenue", "operating_income", "net_income", "eps_diluted"):
        if not series[metric]:
            notes.append(f"{LABELS[metric]}: {NONE} (none of {', '.join(CONCEPTS[taxonomy][metric])} filed)")

    def row(key: tuple[date, date], keys: list[tuple[date, date]]) -> Row:
        anchor_fact = value(anchor, key)
        vals = {
            "revenue": getattr(value("revenue", key), "val", None),
            "gross_profit": gross(key),
            "operating_income": getattr(value("operating_income", key), "val", None),
            "net_income": getattr(value("net_income", key), "val", None),
            "eps_diluted": None if anchor_fact and anchor_fact.derived else getattr(value("eps_diluted", key), "val", None),
        }
        prior = next((k for k in keys if _near(k[1], key[1] - timedelta(days=364), 10) and _near(k[0], key[0] - timedelta(days=364), 10)), None)
        yoy: dict[str, float | None] = {}
        for m in ("revenue", "net_income", "eps_diluted"):
            now_v = vals[m]
            prev = None
            if prior is not None:
                prev = getattr(value(m, prior), "val", None)
                if m == "eps_diluted" and value(anchor, prior) and value(anchor, prior).derived:
                    prev = None
            yoy[m] = pct(prev, now_v) if now_v is not None and prev not in (None, 0) and prev > 0 else None
        orig = firsts.get(key)
        fiscal = ""
        if anchor_fact and anchor_fact.derived:
            fiscal = "Q4 (derived)"
        return Row(key[0], key[1], fiscal, vals, yoy, bool(anchor_fact and anchor_fact.derived), anchor_fact.cite() if anchor_fact else (orig.cite() if orig else XBRL_SOURCE))

    rows = [row(k, q_keys) for k in q_keys[:quarters]]
    annual = [row(k, y_keys) for k in y_keys[:2]]

    ttm, ttm_note = None, None
    last4 = q_keys[:4]
    if len(last4) == 4 and all(_near(last4[i][0], last4[i + 1][1] + timedelta(days=1)) for i in range(3)):
        ttm = {m: (sum(getattr(value(m, k), "val", 0) for k in last4) if all(value(m, k) for k in last4) else None) for m in ("revenue", "operating_income", "net_income")}
        gps = [gross(k) for k in last4]
        ttm["gross_profit"] = sum(gps) if all(g is not None for g in gps) else None
        year = next((k for k in y_keys if _near(k[0], last4[-1][0]) and _near(k[1], last4[0][1], 3)), None)
        if year and value("eps_diluted", year):
            ttm["eps_diluted"] = value("eps_diluted", year).val
            ttm_note = f"TTM = fiscal year ended {last4[0][1].isoformat()}; diluted EPS as filed for that year"
        else:
            eps = [value("eps_diluted", k) for k in last4]
            ttm["eps_diluted"] = sum(e.val for e in eps) if all(e is not None and not value(anchor, k).derived for e, k in zip(eps, last4)) else None
            ttm_note = f"TTM = the four quarters {last4[-1][0].isoformat()} to {last4[0][1].isoformat()}; diluted EPS is the sum of the four quarters"
    else:
        ttm_note = "TTM: needs four back-to-back quarters, which SEC XBRL doesn't have for this company"
        if annual:
            ttm_note += f"; the latest fiscal year (ended {annual[0].end.isoformat()}) is shown below"

    if any(r.derived for r in rows):
        notes.append(f"Q4 rows are derived: the fiscal-year value minus Q1–Q3. Q4 diluted EPS isn't derivable that way (share counts differ), so it shows {NONE}.")
    if taxonomy == "ifrs-full" and len(q_keys) < 4:
        notes.append("IFRS filer (40-F): annual figures are complete; quarters appear only where a 6-K was tagged in XBRL.")
    latest = max((f for per in series.values() for f in per.values() if not f.derived), key=lambda f: f.filed, default=None)
    return Report(ticker, company, taxonomy, currency, rows, annual, ttm, ttm_note, notes, f"{latest.form} filed {latest.filed.isoformat()}" if latest else None)


def money(v: float | None) -> str:
    if v is None:
        return NONE
    a = abs(v)
    if a >= 1e9:
        return f"{v / 1e9:,.2f}B"
    if a >= 1e6:
        return f"{v / 1e6:,.1f}M"
    return f"{v:,.0f}"


def _pct(v: float | None) -> str:
    return NONE if v is None else f"{v:+.1f}%"


def _margin(num: float | None, den: float | None) -> str:
    return NONE if num is None or not den else f"{num / den * 100:.1f}%"


def row_line(r: Row, annual: bool = False) -> str:
    v, y = r.values, r.yoy
    label = ("FY ended " if annual else "Qtr ended ") + r.end.strftime("%b %-d %Y") + (f" {r.fiscal}" if r.fiscal else "")
    eps = NONE if v["eps_diluted"] is None else f"{v['eps_diluted']:.2f}"
    return (
        f"{label}: revenue {money(v['revenue'])} (YoY {_pct(y['revenue'])}) · gross margin {_margin(v['gross_profit'], v['revenue'])}"
        f" · operating margin {_margin(v['operating_income'], v['revenue'])} · net income {money(v['net_income'])} (YoY {_pct(y['net_income'])})"
        f" · diluted EPS {eps} (YoY {_pct(y['eps_diluted'])}) [{r.cite}]"
    )


def lines(rep: Report, via: str | None = None) -> list[str]:
    head = f"{rep.ticker}" + (f" (via {via})" if via else "") + f": {rep.company}, reported financials ({XBRL_SOURCE} {rep.taxonomy}, {rep.currency or 'currency not stated'})"
    out = [head]
    if rep.rows:
        out += [row_line(r) for r in rep.rows]
    else:
        out.append("No quarterly figures in SEC XBRL.")
    if rep.ttm:
        t = rep.ttm
        eps = NONE if t.get("eps_diluted") is None else f"{t['eps_diluted']:.2f}"
        out.append(
            f"TTM: revenue {money(t.get('revenue'))} · gross margin {_margin(t.get('gross_profit'), t.get('revenue'))} · operating margin "
            f"{_margin(t.get('operating_income'), t.get('revenue'))} · net income {money(t.get('net_income'))} · diluted EPS {eps}"
        )
    if rep.ttm_note:
        out.append(rep.ttm_note + ".")
    if rep.annual and not rep.ttm:
        out += [row_line(r, annual=True) for r in rep.annual]
    out += rep.notes
    if rep.latest_filing:
        out.append(f"Latest filing in SEC XBRL: {rep.latest_filing}. Results announced after it (press release, 8-K item 2.02 or 6-K) aren't here until the next 10-Q/10-K/40-F.")
    out.append(DISCLAIMER)
    return out


def to_dict(rep: Report) -> dict:
    def r(x: Row) -> dict:
        return {"start": x.start.isoformat(), "end": x.end.isoformat(), "fiscal": x.fiscal, "values": x.values, "yoy": x.yoy, "derived": x.derived, "source": x.cite}

    return {
        "ticker": rep.ticker, "company": rep.company, "taxonomy": rep.taxonomy, "currency": rep.currency,
        "quarters": [r(x) for x in rep.rows], "fiscal_years": [r(x) for x in rep.annual], "ttm": rep.ttm, "ttm_note": rep.ttm_note,
        "notes": rep.notes, "latest_filing": rep.latest_filing,
    }
