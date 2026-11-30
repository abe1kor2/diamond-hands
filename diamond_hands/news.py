"""News watch: SEC filings and headlines for holdings, plans and the watchlist, new items only.

Tags come from fixed keyword and 8-K item rules, never from a guessed meaning. Items already shown are
remembered in state/news_seen.json (entries are only ever added).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta

from . import DISCLAIMER
from .config import is_canadian
from .data import rss
from .data.http import DataError
from .data.sec import ITEM_NAMES, NOT_SET, SOURCE as SEC_SOURCE, SecClient, browse_url
from .indicators import pct
from .timeutil import fmt_day, fmt_time, iso, parse_dt

SEEN = "news_seen.json"
FOLLOW_UP_DAYS = 7
FOLLOW_UP_OVERLAP = 0.5  # share of title words in common
FILING_FORMS = {"8-K", "8-K/A", "6-K", "6-K/A", "40-F", "40-F/A"}
INSIDER_FORMS = {"4", "4/A"}

TAG_SEQUENCE = ("leadership", "earnings", "deal", "legal", "regulatory", "analyst", "insider", "offering/buyback", "other")
KEYWORD_TAGS: tuple[tuple[str, re.Pattern], ...] = tuple(
    (tag, re.compile(rx, re.I))
    for tag, rx in (
        ("leadership", r"\b(ceo|cfo|coo|chief (executive|financial|operating|technology) officer|chair(man|woman|person)?|resign\w*|steps? down|stepping down|appoint\w*|succession|names? new|new (ceo|cfo|president))\b"),
        ("earnings", r"\b(earnings|quarterly results|results|eps|revenue|guidance|outlook|q[1-4]|fiscal (year|quarter))\b"),
        ("deal", r"\b(acquir\w*|acquisition|merger|takeover|buyout|joint venture|divest\w*|spin-?off|to buy|agrees to sell)\b"),
        ("legal", r"\b(lawsuit|sues|sued|court|judge|litigation|class action|verdict|jury|bankruptcy|settles?|settlement)\b"),
        ("regulatory", r"\b(sec probe|ftc|doj|antitrust|regulators?|regulatory|probe|investigation|fda|export (curbs?|controls?|ban|restrictions?)|sanctions?|delist\w*)\b"),
        ("analyst", r"\b(upgrades?|upgraded|downgrades?|downgraded|price target|target price|initiates? coverage|overweight|underweight|outperform|underperform|analysts?)\b"),
        ("insider", r"\b(insider|form 4|sells? shares|buys? shares|bought shares)\b"),
        ("offering/buyback", r"\b(offering|buyback|repurchase\w*|private placement|convertible notes?|share sale)\b"),
    )
)
ITEM_TAGS = {
    "1.01": "deal", "1.03": "legal", "2.01": "deal", "2.02": "earnings", "2.05": "other", "2.06": "other",
    "3.01": "regulatory", "4.01": "other", "4.02": "other", "5.01": "leadership", "5.02": "leadership", "8.01": "other",
}
FORM_TAGS = {"40-F": "earnings", "40-F/A": "earnings", "4": "insider", "4/A": "insider"}
_STOP = {"the", "and", "for", "with", "from", "after", "over", "into", "its", "says", "said", "say", "stock", "shares", "inc", "corp", "new", "its", "this", "that", "are", "was", "will", "what", "why", "how"}


def tags_for(title: str, items: tuple[str, ...] = (), form: str | None = None) -> list[str]:
    found = {ITEM_TAGS[i] for i in items if i in ITEM_TAGS}
    if form in FORM_TAGS:
        found.add(FORM_TAGS[form])
    found |= {tag for tag, rx in KEYWORD_TAGS if rx.search(title)}
    if len(found) > 1:
        found.discard("other")
    return [t for t in TAG_SEQUENCE if t in found] or ["other"]


def fingerprint(source: str, ident: str) -> str:
    return hashlib.sha1(f"{source}|{ident}".encode("utf-8")).hexdigest()[:16]


def title_words(title: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", title.lower()) if len(w) >= 3 and w not in _STOP}


@dataclass
class NewsItem:
    ticker: str
    kind: str  # filing | headline | insider
    source: str
    title: str
    link: str
    at: datetime | None
    tags: list[str]
    idents: list[str]  # one per underlying record (an insider line can stand for several Form 4s)
    via: str | None = None
    follow_up: str | None = None
    new: bool = True

    @property
    def fingerprints(self) -> list[str]:
        return [fingerprint(self.source, i) for i in self.idents]

    def line(self, tz: str) -> str:
        when = fmt_time(self.at, tz) if self.at else "time not given"
        bits = [when, self.title + (f" (via {self.via})" if self.via else ""), "[" + ", ".join(self.tags) + "]", self.source]
        if self.link:
            bits.append(self.link)
        out = "  " + " · ".join(bits)
        if self.follow_up:
            out += f"\n    follow-up to {self.follow_up}"
        if not self.new:
            out += "\n    (shown before)"
        return out

    def to_dict(self, tz: str) -> dict:
        d = asdict(self)
        d["at"] = iso(self.at) if self.at else None
        d["time"] = fmt_time(self.at, tz) if self.at else None
        return d


def filing_title(form: str, items: tuple[str, ...], description: str) -> str:
    if form.startswith("8-K"):
        flagged = [f"Item {i} {ITEM_NAMES[i]}" for i in items if i in ITEM_NAMES]
        other = [i for i in items if i not in ITEM_NAMES]
        if flagged:
            return f"{form}: " + "; ".join(flagged) + (f"; also {', '.join(other)}" if other else "")
        return f"{form}: items {', '.join(items)}" if items else form
    return f"{form}: {description}" if description else form


@dataclass
class TickerNews:
    ticker: str
    data_symbol: str
    items: list[NewsItem] = field(default_factory=list)
    move: str | None = None  # price vs prior close, with source
    moving: bool = False
    plan: str | None = None
    notes: list[str] = field(default_factory=list)


def gather(app, tickers: list[str], hours: float, now: datetime) -> tuple[list[TickerNews], list[str]]:
    """Pull filings and headlines from the last `hours` for each ticker. Returns (per-ticker news, run notes)."""
    cfg = app.cfg
    since = now - timedelta(hours=hours)
    notes: list[str] = []
    sec: SecClient | None = None
    try:
        sec = SecClient(cfg.sec_user_agent)
    except DataError:
        notes.append(NOT_SET)
    out = []
    for t in tickers:
        core = t in cfg.core_holdings
        data_sym = t if core else cfg.underlying(t)
        via = data_sym if data_sym != t else None
        tn = TickerNews(t, data_sym)

        if sec is not None and not core:
            try:
                hit = sec.lookup(data_sym)
                if hit is None:
                    tn.notes.append("SEDAR+ filings: not covered" if is_canadian(data_sym) else f"no SEC filer uses {data_sym}")
                else:
                    cik, _ = hit
                    insiders = []
                    for f in sec.filings(cik):
                        when = f.accepted or datetime.combine(f.filed, datetime.min.time(), tzinfo=now.tzinfo)
                        if when < since or when > now:
                            continue
                        if f.form in INSIDER_FORMS:
                            insiders.append(f)
                        elif f.form in FILING_FORMS:
                            title = filing_title(f.form, f.items, f.description)
                            tn.items.append(NewsItem(t, "filing", SEC_SOURCE, title, f.url, f.accepted, tags_for("" if f.form.startswith("8-K") else title, f.items, f.form), [f.accession], via))
                    if insiders:
                        first = min(x.filed for x in insiders)
                        title = f"Form 4: {len(insiders)} insider filing{'s' if len(insiders) != 1 else ''} since {fmt_day(first)}"
                        latest = max((x.accepted for x in insiders if x.accepted), default=None)
                        tn.items.append(NewsItem(t, "insider", SEC_SOURCE, title, browse_url(cik, "4"), latest, ["insider"], [x.accession for x in insiders], via))
            except DataError as e:
                tn.notes.append(str(e))
        elif core:
            tn.notes.append("core holding: fund-level headlines only")
        elif is_canadian(data_sym):
            tn.notes.append("SEDAR+ filings: not covered")

        feeds = [("yahoo", None)] + [("feed", u) for u in cfg.news_feeds.get(t, []) + (cfg.news_feeds.get(data_sym, []) if via else [])]
        for kind, url in feeds:
            try:
                heads = rss.yahoo_headlines(data_sym) if kind == "yahoo" else rss.feed_headlines(url)
            except DataError as e:
                tn.notes.append(str(e))
                continue
            for h in heads:
                if h.published is not None and (h.published < since or h.published > now):
                    continue
                tn.items.append(NewsItem(t, "headline", h.source, h.title, h.link, h.published, tags_for(h.title), [h.guid or h.link or h.title], via))

        price = None
        try:
            q = app.quote(t)
            price = q.price
            if q.change_pct is not None:
                tn.moving = abs(q.change_pct) >= cfg.alerts.news_move_pct
                tn.move = f"{q.change_pct:+.2f}% vs prior close, {q.price:,.2f} ({q.source}" + (f", last trade {q.last_trade}" if q.last_trade else "") + ")"
        except DataError as e:
            tn.notes.append(f"price move: {e}")
        tn.plan = plan_link(app, t, data_sym, price)
        tn.items.sort(key=lambda i: i.at or now, reverse=True)
        out.append(tn)
    return out, notes


def plan_link(app, ticker: str, data_sym: str, price: float | None) -> str | None:
    """Stop distance, earnings inside the hold and out-by for each active real plan on this ticker."""
    plans = [p for p in app.plans.active("real") if p.ticker == ticker]
    if not plans:
        return None
    parts = []
    for p in plans:
        bits = [f"your plan ({p.account}, {p.status})"]
        if p.stop is not None and price:
            bits.append(f"stop {p.stop:.2f} ({pct(price, p.stop):+.1f}%)")
        if p.out_by:
            start = p.entry_date or app.today()
            try:
                dates, _ = app.earnings(data_sym)
                inside = [d for d in dates or [] if start <= d <= p.out_by]
                bits.append("earnings inside hold: " + (", ".join(fmt_day(d) for d in inside) if inside else "none listed") if dates is not None else "earnings inside hold: no date listed")
            except DataError as e:
                bits.append(f"earnings inside hold: unknown ({e})")
            bits.append(f"out by {fmt_day(p.out_by)}")
        parts.append(" · ".join(bits))
    return " | ".join(parts)


def mark_new(news: list[TickerNews], seen: dict, now: datetime) -> None:
    """Flag items already shown and mark follow-ups: same ticker, a title sharing at least half its words with
    an item shown in the last FOLLOW_UP_DAYS, or an amended filing."""
    recent = [
        (rec, title_words(rec.get("title", "")))
        for rec in seen.values()
        if rec.get("ts") and now - parse_dt(rec["ts"]) <= timedelta(days=FOLLOW_UP_DAYS)
    ]
    for tn in news:
        for it in sorted(tn.items, key=lambda i: i.at or now):
            fps = it.fingerprints
            it.new = any(fp not in seen for fp in fps)
            if not it.new:
                continue
            if it.kind == "filing" and "/A" in it.title.split(":")[0]:
                it.follow_up = "an earlier filing (amendment)"
                continue
            words = title_words(it.title)
            for rec, w in recent:
                if rec.get("ticker") != tn.ticker or not words or not w:
                    continue
                if len(words & w) / min(len(words), len(w)) >= FOLLOW_UP_OVERLAP:
                    when = parse_dt(rec["at"]) if rec.get("at") else parse_dt(rec["ts"])
                    it.follow_up = f'{fmt_day(when.date())} "{rec.get("title")}"'
                    break


def remember(news: list[TickerNews], seen: dict, now: datetime) -> dict:
    """New entries to add to news_seen.json (existing ones are kept as they are)."""
    added = {}
    for tn in news:
        for it in tn.items:
            for fp in it.fingerprints:
                if fp not in seen and fp not in added:
                    added[fp] = {"ts": iso(now), "ticker": tn.ticker, "title": it.title, "kind": it.kind, "at": iso(it.at) if it.at else None, "source": it.source}
    return added


def render(news: list[TickerNews], notes: list[str], hours: float, now: datetime, tz: str, show_all: bool, quiet: bool, move_pct: float) -> list[str]:
    lines: list[str] = []
    shown_any = False
    for tn in news:
        items = [i for i in tn.items if i.new or show_all]
        if quiet and not any(i.new for i in tn.items):
            continue
        head = f"[{tn.ticker}]" + (f" news via {tn.data_symbol}" if tn.data_symbol != tn.ticker else "")
        if tn.move:
            head += (" MOVING" if tn.moving else "") + f" {tn.move}"
        lines.append(head)
        if tn.plan:
            lines.append(f"  {tn.plan}")
        for it in items:
            lines.append(it.line(tz))
            shown_any = True
        if not items:
            lines.append("  no new items")
        for n in tn.notes:
            lines.append(f"  {n}")
    if quiet and not shown_any:
        return []
    header = f"News, {fmt_time(now, tz)} (last {hours:g} hours, {'all items' if show_all else 'new items only'}; MOVING at ±{move_pct:g}% vs prior close)"
    return [header] + lines + notes + ["Tags come from fixed keyword and 8-K item rules. Headlines are as published; open the link before relying on one.", DISCLAIMER]
