"""Official rate-decision schedules, published a year or more ahead (no key).

  Federal Reserve  federalreserve.gov/monetarypolicy/fomccalendars.htm  FOMC meetings by year
  Bank of Canada   bankofcanada.ca/core-functions/monetary-policy/key-interest-rate/  "Schedule for <year>" tables

Neither page gives a time of day, so these dates carry none. Every failure surfaces as DataError.
"""

from __future__ import annotations

import html as htmlmod
import re
from dataclasses import dataclass
from datetime import date

from .http import DataError, get

FED_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
BOC_URL = "https://www.bankofcanada.ca/core-functions/monetary-policy/key-interest-rate/"
FED_SOURCE = "Federal Reserve FOMC calendar"
BOC_SOURCE = "Bank of Canada schedule"

MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"], 1)}
MONTHS.update({m[:3]: i for m, i in list(MONTHS.items())})

_FED_PANEL = re.compile(r"<h4>\s*<a[^>]*>\s*(\d{4}) FOMC Meetings")
_FED_ROW = re.compile(
    r'fomc-meeting__month[^>]*>\s*(?:<strong>)?\s*([A-Za-z/]+)\s*(?:</strong>)?\s*</div>\s*'
    r'<div[^>]*fomc-meeting__date[^>]*>\s*([^<]+?)\s*</div>'
)
_FED_DAYS = re.compile(r"(\d{1,2})-(\d{1,2})(\*?)")
_BOC_TABLE = re.compile(r"Schedule for (\d{4})\s*</caption>(.*?)</tbody", re.S)
_BOC_ROW = re.compile(r"<td[^>]*>\s*([A-Za-z]+)(?:&nbsp;|\s|\xa0)+(\d{1,2})\s*</td>\s*<td[^>]*>(.*?)</td>", re.S)


@dataclass(frozen=True)
class Meeting:
    bank: str  # "Fed" | "BoC"
    day: date  # decision day: the last day of an FOMC meeting, the announcement day for the BoC
    first_day: date
    detail: str  # "with economic projections", "with the Monetary Policy Report", or ""
    source: str


def parse_fomc(page: str) -> list[Meeting]:
    """Scheduled two-day FOMC meetings for every year on the page. Notation votes and unscheduled meetings are skipped."""
    heads = list(_FED_PANEL.finditer(page))
    out = []
    for i, h in enumerate(heads):
        year = int(h.group(1))
        panel = page[h.end(): heads[i + 1].start() if i + 1 < len(heads) else len(page)]
        for label, days in _FED_ROW.findall(panel):
            m = _FED_DAYS.fullmatch(days.strip())
            months = [MONTHS.get(x.strip().lower()) for x in label.split("/")]
            if not m or None in months:
                continue
            first_month, last_month = months[0], months[-1]
            try:
                first = date(year, first_month, int(m.group(1)))
                last = date(year, last_month, int(m.group(2)))
            except ValueError:
                continue
            detail = "with economic projections" if m.group(3) else ""
            out.append(Meeting("Fed", last, first, detail, FED_SOURCE))
    return sorted(set(out), key=lambda x: x.day)


def parse_boc(page: str) -> list[Meeting]:
    """Interest rate announcement dates from each 'Schedule for <year>' table."""
    out = []
    for year, body in _BOC_TABLE.findall(page):
        for month, day, what in _BOC_ROW.findall(body):
            text = " ".join(htmlmod.unescape(re.sub(r"<[^>]+>", " ", what)).split())
            mon = MONTHS.get(month.lower())
            if mon is None or "interest rate announcement" not in text.lower():
                continue
            try:
                d = date(int(year), mon, int(day))
            except ValueError:
                continue
            detail = "with the Monetary Policy Report" if "monetary policy report" in text.lower() else ""
            out.append(Meeting("BoC", d, d, detail, BOC_SOURCE))
    return sorted(set(out), key=lambda x: x.day)


def _page(url: str, source: str) -> str:
    return get(url, source, headers={"Accept": "text/html"}).text


def fetch_fomc() -> list[Meeting]:
    meetings = parse_fomc(_page(FED_URL, FED_SOURCE))
    if not meetings:
        raise DataError(FED_SOURCE, "no meetings found on the page (its layout may have changed)")
    return meetings


def fetch_boc() -> list[Meeting]:
    meetings = parse_boc(_page(BOC_URL, BOC_SOURCE))
    if not meetings:
        raise DataError(BOC_SOURCE, "no announcement dates found on the page (its layout may have changed)")
    return meetings
