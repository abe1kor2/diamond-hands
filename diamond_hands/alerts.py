"""Alerts: one idea each, keyed so each fires once."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from . import DISCLAIMER
from .store import Store
from .timeutil import fmt_time, iso, now_utc

SENT = "alerts_sent.json"


@dataclass
class Alert:
    ticker: str
    rule: str
    level: str
    day: date
    headline: str
    details: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.ticker}|{self.rule}|{self.level}|{self.day.isoformat()}"

    def text(self) -> str:
        out = [f"[{self.ticker}] {self.headline}", *self.details]
        if self.sources:
            out.append("Source: " + "; ".join(self.sources) + ".")
        out.append(DISCLAIMER)
        return "\n".join(out)


class Dispatcher:
    """Filters out alerts already sent, logs the new ones, and remembers them."""

    def __init__(self, store: Store, logs_dir: Path, tz: str):
        self.store = store
        self.logs_dir = Path(logs_dir)
        self.tz = tz
        self.sent: dict[str, str] = store.load_json(SENT, {})

    def fresh(self, alerts: list[Alert]) -> list[Alert]:
        seen: set[str] = set()
        out = []
        for a in alerts:
            if a.key in self.sent or a.key in seen:
                continue
            seen.add(a.key)
            out.append(a)
        return out

    def send(self, alerts: list[Alert], dry_run: bool = False) -> list[Alert]:
        new = self.fresh(alerts)
        if not new or dry_run:
            return new
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        stamp = now_utc()
        with (self.logs_dir / "alerts.log").open("a", encoding="utf-8") as f:
            for a in new:
                f.write(f"--- {fmt_time(stamp, self.tz)} · {a.key}\n{a.text()}\n\n")
                self.sent[a.key] = iso(stamp)
        self.store.save_json(SENT, self.sent)
        return new


# ---- ad-hoc alerts -----------------------------------------------------------
# state/alerts.jsonl holds {"type": "alert", ...} entries; removing one appends {"type": "removed", ...}.
# Close variants fire only on an official close; touch variants fire on the day's range ("touched (intraday)").

ADHOC = "alerts.jsonl"
KINDS = {
    "close_below": "close below",
    "close_above": "close above",
    "below": "trades at or below",
    "above": "trades at or above",
    "move": "moves at least",
}


@dataclass
class AdhocAlert:
    alert_id: str
    ticker: str
    kind: str  # close_below | close_above | below | above | move
    level: float  # price, or percent for "move"
    note: str
    created: str  # ISO time

    def describe(self) -> str:
        lvl = f"±{self.level:g}% vs prior close" if self.kind == "move" else f"{self.level:.2f}"
        return f"{self.alert_id} {self.ticker}: {KINDS[self.kind]} {lvl}" + (f" ({self.note})" if self.note else "")


class AdhocBook:
    def __init__(self, store: Store):
        self.store = store

    def active(self) -> list[AdhocAlert]:
        alerts: dict[str, AdhocAlert] = {}
        for e in self.store.read(ADHOC):
            if e.get("type") == "alert":
                alerts[e["alert_id"]] = AdhocAlert(e["alert_id"], e["ticker"], e["kind"], float(e["level"]), e.get("note") or "", e["ts"])
            elif e.get("type") == "removed":
                alerts.pop(e.get("alert_id"), None)
        return sorted(alerts.values(), key=lambda a: (a.ticker, a.created))

    def add(self, ticker: str, kind: str, level: float, note: str = "") -> AdhocAlert:
        from .store import new_id

        aid = new_id("al")
        rec = self.store.append(ADHOC, {"type": "alert", "alert_id": aid, "ticker": ticker.upper(), "kind": kind, "level": level, "note": note}, prefix="ae")
        return AdhocAlert(aid, ticker.upper(), kind, level, note, rec["ts"])

    def remove(self, alert_id: str) -> bool:
        if alert_id not in {a.alert_id for a in self.active()}:
            return False
        self.store.append(ADHOC, {"type": "removed", "alert_id": alert_id}, prefix="ae")
        return True


def check_adhoc(a: AdhocAlert, last_day: date, close: float, low: float, high: float, prev_close: float | None, final: bool, source: str) -> Alert | None:
    """One Alert when the rule matched, keyed to the alert's id so it fires once."""
    created = date.fromisoformat(a.created[:10])
    tag = f"adhoc:{a.alert_id}"
    note = [f"Your alert: {a.describe()}."]
    if a.kind in ("close_below", "close_above"):
        if not final:
            return None
        hit = close < a.level if a.kind == "close_below" else close > a.level
        if hit:
            word = "below" if a.kind == "close_below" else "above"
            return Alert(a.ticker, tag, f"{a.level:.2f}", created, f"Closed {close:.2f}, {word} your {a.level:.2f} alert level ({last_day:%b %-d} close).", note, [source])
        return None
    if a.kind == "below" and low <= a.level:
        return Alert(a.ticker, tag, f"{a.level:.2f}", created, f"Touched {low:.2f} (intraday), at or below your {a.level:.2f} alert level{'' if not final else f'; closed {close:.2f}'}.", note, [source])
    if a.kind == "above" and high >= a.level:
        return Alert(a.ticker, tag, f"{a.level:.2f}", created, f"Touched {high:.2f} (intraday), at or above your {a.level:.2f} alert level{'' if not final else f'; closed {close:.2f}'}.", note, [source])
    if a.kind == "move" and prev_close:
        chg = (close / prev_close - 1) * 100
        if abs(chg) >= a.level:
            how = "closed" if final else "trading (intraday)"
            return Alert(a.ticker, tag, f"{a.level:g}%", created, f"{how.capitalize()} {close:.2f}, {chg:+.1f}% vs the prior close {prev_close:.2f} (your ±{a.level:g}% alert).", note, [source])
    return None
