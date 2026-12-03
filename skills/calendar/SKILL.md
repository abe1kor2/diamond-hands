---
name: calendar
description: Upcoming events that touch the trader's holdings and the market, and whether the market is open. Use for earnings dates, ex-dividend dates, Fed/BoC decisions, CPI/PPI/jobs releases, NYSE and TSX holidays and early closes, and out-by dates. Triggers include "what's coming up," "any earnings this week," "when's the next Fed meeting," "is the market open," "is the TSX closed Monday."
argument-hint: "[TICKER ...] [days]"
---

# Calendar

Run:
```
uv run --project "${CLAUDE_PLUGIN_ROOT}" dh calendar [TICKER ...] [--days N] [--no-macro] [--json]
```
- With no tickers it covers every active plan (real and paper) plus the watchlist. The window starts today and runs 14 days unless `--days` says otherwise.
- `--json` is for merging into another report (`morning-brief`, `after-close`, `weekly-review`).
- "Is the market open?": `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh market-open [--market NYSE|TSX]` prints the reason (weekend, holiday, before the open, after an early close) and exits 0 when open, 1 when closed.

It prints, day by day and soonest first, with the source in brackets on every line:
- **Earnings**, with the time of day (before the open / after the close) when the source gives it. Nasdaq's dates come from Zacks and are marked "expected"; say "expected," not "confirmed."
- **Ex-dividend dates** that the company has declared, with the amount and the payment date. US listings come from Nasdaq; Canadian listings (`.TO`, `.V`, `.NE`) from the date Yahoo Finance's calendar lists, which has no amount, so none is shown. Projected dividends are never shown.
- **CDRs and other aliases** (`aliases:` in config.yaml, e.g. `NVDA.NE: NVDA`): earnings and dividends come from the underlying and are labelled "(via NVDA)". Prices stay the CDR's own.
- **Key economic releases** from Nasdaq's economic calendar: the Fed decision and press conference, FOMC minutes, CPI, PPI, PCE, the jobs report, GDP, retail sales, ISM, JOLTS and Michigan sentiment, plus the Canadian equivalents and the BoC decision when the trader's base currency is CAD or they track a Canadian listing. Times are shown in the trader's time zone. When Nasdaq's own listings for a release disagree, `dh` leaves it untimed and prints "time unclear: listed at …" with every listed time; relay both and don't pick one.
- **Fed and BoC rate decisions** also come from the official schedules (federalreserve.gov, bankofcanada.ca), so a decision still shows when Nasdaq drops that day. When both list it, the line keeps Nasdaq's time and cites both sources. Shown on its own, the official date carries no time, because neither page gives one; don't supply one. A Fed date marked "tentative" is one the Fed hasn't confirmed yet (it confirms each date at the meeting before it); say so.
- **NYSE holidays and 1:00 PM early closes**, computed from NYSE's standing rules.
- **TSX holidays**, computed from TSX's standing rules (they match TSX's published 2026 and 2027 lists), shown when the trader is Canadian-based or tracks a TSX listing. **TSX early closes** (1:00 PM, e.g. Christmas Eve) are listed only for years TSX has published; other years print "TSX early closes: not covered".
- One-off closures (a national day of mourning) aren't predictable; say so if asked.
- **Out-by dates** for active plans, and any open position already past its out-by date.
- Next to each ticker event, how it touches the trader: "inside your hold, out by Dec 18," "after your out-by date," "pending idea," "watchlist."
- After the window, "Later, inside a hold" lists further earnings or ex-dividend dates that land before a position's out-by date.

Relay the lines as printed. Lead with anything marked "inside your hold" and any position past its out-by date.

Limits to state when they matter:
- Nasdaq's economic calendar lists about three weeks ahead; `dh` prints the day where it stops.
- Nasdaq sometimes returns no listing for a day it listed earlier. When `dh` names such a day, say key releases that day may be missing; don't call the day quiet. Fed and BoC decisions are still covered by the official schedules.
- If `dh` warns that the release dates may be off by one, pass the warning on and don't rely on those days.
- Covered now: TSX holidays, Canadian ex-dividend dates through Yahoo Finance's calendar, and CDR aliases. Not covered: TSX early closes for years TSX hasn't published, and dividend amounts for Canadian listings.
