---
name: earnings-recap
description: Recap a company's latest earnings report. Covers the reported numbers (from SEC filings), what management said on the call, how the stock, its peers and the index are trading, and what analysts and traders are saying, with sources. Use for "how was NVDA's earnings call," "how is the market taking X's earnings," "recap the earnings," "what were X's numbers," "is revenue growing," or when a holding has just reported. Before a report, records the options-implied move.
argument-hint: "TICKER [peers or notes]"
---

# Earnings recap

Facts from the call and the coverage, plus the trading reaction from `dh`. Every number is either printed by `dh` or quoted from a page you read this run, with its link. You report what was said and how the stock traded; you don't grade the quarter.

## Before the report
If the company hasn't reported yet, run `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh expected-move TICKER`. It prints the options-implied move (at-the-money straddle on the first expiry after the report) and saves it, so the recap can compare against it later. Relay it and stop unless the trader asked for more.

## 1. Trading reaction (`dh`)
```
uv run --project "${CLAUDE_PLUGIN_ROOT}" dh reaction TICKER --peers A,B,C [--index QQQ] [--timing after-close|before-open]
```
- **Peers:** 2–4 companies the coverage names as moving with it, or same-industry names from the trader's watchlist. Say which peers you chose.
- **Index:** `--index QQQ` for Nasdaq-100 names; otherwise leave the default (the configured benchmark).
- **Timing:** if `dh` prints "time of day not supplied", get it from the company's release or the transcript ("after the close" / "before the open"), then rerun with `--timing`.
- It prints EPS against consensus, the pre-report close against the prior month and the 52-week range, the earnings-night after-hours trade (available until 4 PM ET the next day), the first session after the report, every session since for the stock, its peers and the index, the change since the pre-report close, the saved options-implied move, and the trader's stop and T1 distances. Report any large single-session move and find its cause in the coverage; it may have nothing to do with the earnings.
- If the trader holds another listing of the same company (a Canadian depositary receipt, for example), also run `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh quote <that ticker>`.

## 2. Reported numbers (`dh`)
```
uv run --project "${CLAUDE_PLUGIN_ROOT}" dh financials TICKER [--quarters 6]
```
- Revenue, gross margin, operating margin, net income and diluted EPS by quarter, each against the same quarter a year earlier, plus TTM, from SEC XBRL. Every line cites the filing (`SEC XBRL, 10-Q filed 2026-08-26`). A Q4 row is the fiscal year minus Q1–Q3 and is labelled "derived"; its diluted EPS shows "—".
- US filers (us-gaap) and 40-F filers (ifrs-full, mostly annual). A ticker with no SEC filings prints "not covered"; a CDR uses its underlying (`aliases:`).
- Use these first. The press release is the fallback only for a quarter SEC doesn't have yet: `dh` prints the latest filing date, so say "the 10-Q isn't filed yet (latest in SEC XBRL: 10-Q filed <date>); these numbers are from the press release" and cite it.

## 3. Research (web)
Use WebSearch to find each item, then WebFetch to read every page you cite. Use the first choice when you can find and read it; otherwise use the fallback.

| What | First choice | Fallback |
|---|---|---|
| Call transcript | Investing.com earnings call transcript | Motley Fool transcript; the company's prepared remarks |
| Guidance, and reported numbers only when `dh financials` doesn't have the quarter yet | The company's press release (investor-relations site, Business Wire, GlobeNewswire) | The transcript |
| Analyst reactions and price targets | CNBC's "what analysts are saying" roundup | Investing.com, MarketWatch, Yahoo Finance or Reuters coverage of rating and target changes |
| Options-implied move (only if `dh` had no saved snapshot) | Saxo options brief | Another write-up that states the implied move |
| Retail mood | Articles that quote Stocktwits or Reddit sentiment (don't fetch either site; both refuse automated requests) | None: write "no retail read" |
| Short reports and controversies | Whatever the coverage above mentions | — |

Useful searches: `<Company> earnings call transcript Q<n> <year>`, `<Company> analysts price targets after earnings`, `<Company> options implied move earnings`, `<TICKER> Stocktwits sentiment earnings`.

### Reading rules
- Quote numbers only from page text you read. When the fetch result says part of a long page was summarized, take numbers from the verbatim part only; the summary can be wrong.
- Never quote a number from a search-result snippet alone.
- When two sources disagree on a number, give both with their sources, or leave it out.
- Use only coverage dated on or after the report date. Drop anything about earlier quarters unless it's labeled as such.
- Attribute every characterization: "Barclays said 'this wasn't a shell game'", not "the quarter was strong."
- Price targets: firm, rating, old → new target, as reported ("Morgan Stanley cut its target to 260 from 267, Overweight (CNBC)"). Count raises and cuts only from the changes you listed.
- A page that's paywalled, blocked or won't load goes under "Couldn't read" at the end. Don't fill in its content from elsewhere.

## Output
Lead with one sentence of headline facts, without a verdict: the EPS result against consensus as `dh` printed it, the guidance change, and the stock's move. Then:

**Reported numbers**: the latest quarter and the TTM line from `dh financials`, with its citation, or the press-release figures with the note above.

**What <Company> said on the call**: bullets for new products, demand, guidance (next quarter and full year), margins, capital returns (buybacks, dividends), risks management raised (regulation, export limits, supply), leadership, and anything unusual (a delayed filing, a topic that went unaddressed). Quote or cite each figure.

**How the stock is trading**: from `dh reaction`: price and move with the time, the after-hours move, the move against the options-implied move, each session since the report beside peers and the index (with the news behind any big day), and the pre-report context (prior month, 52-week range).

**What analysts and traders are saying**: price-target changes as a list, the rating mix, the positive case and the concerns (each attributed to its source), retail mood, and short reports.

**Your position**: the stop and T1 lines `dh` printed for each listing the trader holds. Skip this section if they hold none.

*Sources:* linked list of the pages read, plus "Nasdaq via `dh` for prices" and "SEC XBRL via `dh financials`". Then "Couldn't read:" with any pages that failed. End with: *Analysis only, not financial advice.*

Times in the trader's time zone, as `dh` prints them.

## Words
Use: "reported," "said," "guided," "cut its target to," "raised its target to," "the stock is up X% at," "options had priced a move of."
Avoid: "strong quarter," "disappointing," "the market loved it," "a buy here," and any adjective about the results that isn't quoted from a source.
