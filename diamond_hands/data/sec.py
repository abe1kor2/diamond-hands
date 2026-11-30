"""SEC EDGAR (public, no key; the SEC asks every client for a descriptive User-Agent).

Endpoints used:
  www.sec.gov/files/company_tickers.json          ticker -> CIK for every SEC filer with a ticker
  data.sec.gov/submissions/CIK##########.json     recent filings: form, dates, 8-K items, primary document
  data.sec.gov/api/xbrl/companyfacts/CIK##########.json   every XBRL fact the company has filed
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from .http import DataError, get

SOURCE = "SEC EDGAR"
XBRL_SOURCE = "SEC XBRL"
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
NOT_SET = "SEC: not checked (set sec_user_agent in config.yaml)"
ET = ZoneInfo("America/New_York")

# 8-K items worth a flag, by the SEC's own item names.
ITEM_NAMES = {
    "1.01": "Entry into a Material Definitive Agreement",
    "1.03": "Bankruptcy or Receivership",
    "2.01": "Completion of Acquisition or Disposition of Assets",
    "2.02": "Results of Operations and Financial Condition",
    "2.05": "Costs Associated with Exit or Disposal Activities",
    "2.06": "Material Impairments",
    "3.01": "Notice of Delisting or Failure to Satisfy a Continued Listing Rule",
    "4.01": "Changes in Registrant's Certifying Accountant",
    "4.02": "Non-Reliance on Previously Issued Financial Statements",
    "5.01": "Changes in Control of Registrant",
    "5.02": "Departure or Appointment of Directors or Officers",
    "8.01": "Other Events",
}


def sec_symbol(ticker: str) -> str:
    """EDGAR writes class shares with a dash (BRK-B)."""
    return ticker.upper().replace(".", "-")


@dataclass(frozen=True)
class Filing:
    cik: int
    form: str
    filed: date
    accepted: datetime | None  # acceptance time (UTC), when EDGAR lists one
    accession: str
    items: tuple[str, ...]
    document: str
    description: str

    @property
    def url(self) -> str:
        return f"https://www.sec.gov/Archives/edgar/data/{self.cik}/{self.accession.replace('-', '')}/{self.document}"


def browse_url(cik: int, form: str) -> str:
    return f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik:010d}&type={form}&dateb=&owner=include&count=40"


def parse_tickers(payload: dict) -> dict[str, tuple[int, str]]:
    """{TICKER: (cik, company name)}"""
    out = {}
    for row in (payload or {}).values():
        try:
            out[str(row["ticker"]).upper()] = (int(row["cik_str"]), str(row.get("title") or ""))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _accepted(value: str | None) -> datetime | None:
    """EDGAR's acceptanceDateTime, UTC ('2026-11-17T21:20:51.000Z' is 4:20 PM ET)."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).rstrip("Z").split(".")[0]).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def parse_filings(payload: dict) -> list[Filing]:
    """Recent filings, newest first."""
    cik = int(payload.get("cik") or 0)
    rec = ((payload.get("filings") or {}).get("recent")) or {}
    cols = {k: rec.get(k) or [] for k in ("accessionNumber", "filingDate", "acceptanceDateTime", "form", "items", "primaryDocument", "primaryDocDescription")}
    out = []
    for i, acc in enumerate(cols["accessionNumber"]):
        col = lambda k: cols[k][i] if i < len(cols[k]) else ""  # noqa: E731
        try:
            filed = date.fromisoformat(str(col("filingDate")))
        except ValueError:
            continue
        items = tuple(x.strip() for x in str(col("items") or "").split(",") if x.strip())
        out.append(Filing(cik, str(col("form")), filed, _accepted(col("acceptanceDateTime")), str(acc), items, str(col("primaryDocument")), str(col("primaryDocDescription"))))
    return sorted(out, key=lambda f: (f.filed, f.accepted or datetime.min.replace(tzinfo=timezone.utc)), reverse=True)


class SecClient:
    """One per run. Needs the trader's sec_user_agent ("Name email@example.com")."""

    def __init__(self, user_agent: str | None):
        if not user_agent:
            raise DataError(SOURCE, "not checked (set sec_user_agent in config.yaml)")
        self.headers = {"User-Agent": user_agent, "Accept": "application/json"}
        self._tickers: dict[str, tuple[int, str]] | None = None

    def _json(self, url: str, what: str) -> dict:
        r = get(url, SOURCE, headers=self.headers)
        try:
            return r.json()
        except ValueError as e:
            raise DataError(SOURCE, f"{what}: response was not JSON") from e

    def lookup(self, ticker: str) -> tuple[int, str] | None:
        """(CIK, company name) or None when no SEC filer uses the ticker."""
        if self._tickers is None:
            self._tickers = parse_tickers(self._json(TICKERS_URL, "ticker list"))
        return self._tickers.get(sec_symbol(ticker))

    def filings(self, cik: int) -> list[Filing]:
        return parse_filings(self._json(SUBMISSIONS_URL.format(cik=cik), f"CIK {cik} filings"))

    def companyfacts(self, cik: int) -> dict:
        return self._json(FACTS_URL.format(cik=cik), f"CIK {cik} XBRL facts")
