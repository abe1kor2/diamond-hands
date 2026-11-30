"""RSS headline feeds: Yahoo Finance per ticker, plus any company newsroom feed in config `news_feeds`."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

from .http import DataError, get
from .yahoo import yahoo_symbol

YAHOO_SOURCE = "Yahoo Finance headlines"
YAHOO_RSS = "https://feeds.finance.yahoo.com/rss/2.0/headline"


@dataclass(frozen=True)
class Headline:
    title: str
    link: str
    published: datetime | None
    guid: str
    source: str


def _when(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        dt = parsedate_to_datetime(text.strip())
    except (TypeError, ValueError):
        try:
            dt = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def parse_feed(xml_text: str, source: str) -> list[Headline]:
    """RSS 2.0 items (Atom entries too), newest first."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        raise DataError(source, f"feed was not XML ({e})") from e
    out = []
    atom = "{http://www.w3.org/2005/Atom}"
    for it in root.iter("item"):
        title = " ".join((it.findtext("title") or "").split())
        link = (it.findtext("link") or "").strip()
        if title:
            out.append(Headline(title, link, _when(it.findtext("pubDate")), (it.findtext("guid") or link).strip(), source))
    for it in root.iter(f"{atom}entry"):
        title = " ".join((it.findtext(f"{atom}title") or "").split())
        link_el = it.find(f"{atom}link")
        link = (link_el.get("href") if link_el is not None else "") or ""
        if title:
            when = _when(it.findtext(f"{atom}published") or it.findtext(f"{atom}updated"))
            out.append(Headline(title, link, when, (it.findtext(f"{atom}id") or link).strip(), source))
    return sorted(out, key=lambda h: h.published or datetime.min.replace(tzinfo=timezone.utc), reverse=True)


def yahoo_headlines(ticker: str) -> list[Headline]:
    r = get(YAHOO_RSS, YAHOO_SOURCE, params={"s": yahoo_symbol(ticker), "region": "US", "lang": "en-US"})
    return parse_feed(r.text, YAHOO_SOURCE)


def feed_headlines(url: str) -> list[Headline]:
    source = f"{urlsplit(url).hostname or url} feed"
    return parse_feed(get(url, source).text, source)
