import gzip
import json
from datetime import date

import pytest
import replay_scenario as rs

from diamond_hands import financials as fin
from diamond_hands.data import http

DAY = "2026-11-27"


def recorded_facts(cik: int) -> dict:
    url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
    key = http.request_key(url, None)
    (path,) = (rs.FIXTURES / DAY).glob(f"*-{key}.json*")
    raw = path.read_bytes()
    rec = json.loads(gzip.decompress(raw) if path.suffix == ".gz" else raw)
    return json.loads(rec["body"])


@pytest.fixture(scope="module")
def nvda():
    return fin.build("NVDA", "NVIDIA CORP", recorded_facts(1045810), 6)


@pytest.fixture(scope="module")
def tri():
    return fin.build("TRI", "THOMSON REUTERS CORP", recorded_facts(1075124), 6)


def test_us_filer_quarters_and_q4_derivation(nvda):
    assert nvda.taxonomy == "us-gaap" and nvda.currency == "USD"
    latest = nvda.rows[0]
    assert (latest.start, latest.end) == (date(2026, 4, 27), date(2026, 7, 26))
    assert latest.values["revenue"] == 96_221_000_000 and latest.cite == "SEC XBRL, 10-Q filed 2026-08-26"
    q4 = next(r for r in nvda.rows if r.derived)
    assert q4.end == date(2026, 1, 25) and q4.fiscal == "Q4 (derived)"
    assert "minus Q1–Q3 (derived)" in q4.cite
    assert q4.values["eps_diluted"] is None  # never derived by subtraction


def test_q4_equals_year_minus_three_quarters(nvda):
    facts = recorded_facts(1045810)["facts"]["us-gaap"]
    per, _, _ = fin.period_facts(facts, fin.CONCEPTS["us-gaap"]["revenue"])
    year = per[(date(2025, 1, 27), date(2026, 1, 25))].val
    quarters = [f.val for (s, e), f in per.items() if date(2025, 1, 26) <= s and e < date(2026, 1, 25) and fin._is_quarter(f)]
    q4 = next(r for r in nvda.rows if r.derived)
    assert len(quarters) == 3 and q4.values["revenue"] == year - sum(quarters)


def test_yoy_and_ttm(nvda):
    latest, year_ago = nvda.rows[0], next(r for r in nvda.rows if r.end == date(2025, 7, 27))
    assert latest.yoy["revenue"] == pytest.approx((latest.values["revenue"] / year_ago.values["revenue"] - 1) * 100)
    assert nvda.ttm["revenue"] == pytest.approx(sum(r.values["revenue"] for r in nvda.rows[:4]))
    assert nvda.ttm["eps_diluted"] is None  # one of the four quarters is a derived Q4
    assert "TTM = the four quarters" in nvda.ttm_note
    text = "\n".join(fin.lines(nvda))
    assert "Latest filing in SEC XBRL: 10-Q filed 2026-08-26." in text
    assert "Q4 diluted EPS isn't derivable that way" in text


def test_ifrs_40f_filer_and_missing_concept(tri):
    assert tri.taxonomy == "ifrs-full"
    assert all(r.values["gross_profit"] is None for r in tri.rows)
    assert any(n.startswith("gross margin: — (ifrs-full has no gross profit or cost of revenue concept") for n in tri.notes)
    assert tri.ttm is None and tri.annual[0].end == date(2025, 12, 31)
    assert tri.annual[0].cite == "SEC XBRL, 40-F filed 2026-03-05"
    lines = fin.lines(tri)
    assert any(l.startswith("FY ended Dec 31 2025: revenue 7.48B (YoY +3.0%) · gross margin —") for l in lines)


def test_handbuilt_q4_derivation():
    def fact(start, end, val, form="10-Q", filed="2026-01-01"):
        return {"start": start, "end": end, "val": val, "form": form, "filed": filed}

    facts = {"facts": {"us-gaap": {
        "Revenues": {"units": {"USD": [
            fact("2025-01-01", "2025-03-31", 100), fact("2025-04-01", "2025-06-30", 110), fact("2025-07-01", "2025-09-30", 120),
            fact("2025-01-01", "2025-12-31", 470, "10-K", "2026-02-20"),
        ]}},
        "NetIncomeLoss": {"units": {"USD": [fact("2025-01-01", "2025-03-31", 10), fact("2025-04-01", "2025-06-30", 11),
                                            fact("2025-07-01", "2025-09-30", 12), fact("2025-01-01", "2025-12-31", 50, "10-K", "2026-02-20")]}},
    }}}
    rep = fin.build("ABC", "ABC Corp", facts, 6)
    q4 = rep.rows[0]
    assert q4.derived and q4.values["revenue"] == 140 and q4.values["net_income"] == 17
    assert (q4.start, q4.end) == (date(2025, 10, 1), date(2025, 12, 31))
    assert rep.ttm["revenue"] == 470 and rep.ttm["net_income"] == 50
    assert any("operating income: —" in n for n in rep.notes) and any("diluted EPS: —" in n for n in rep.notes)


def test_cli_financials_not_covered_and_alias(tmp_path, capsys):
    cfg = rs.make_home(tmp_path / "home")
    capsys.readouterr()
    assert rs.replay(cfg, DAY, ["financials", "L.TO"]) == 0
    assert capsys.readouterr().out.strip() == "L.TO: not covered (no SEC filings; Canadian-only issuers file on SEDAR+)."
    assert rs.replay(cfg, DAY, ["financials", "NVDA.NE"]) == 0  # alias → NVDA's filings
    out = capsys.readouterr().out
    assert out.startswith("NVDA.NE (via NVDA): NVIDIA CORP, reported financials (SEC XBRL us-gaap, USD)")
    assert rs.replay(cfg, DAY, ["financials", "NVDA", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["quarters"][0]["source"] == "SEC XBRL, 10-Q filed 2026-08-26"
