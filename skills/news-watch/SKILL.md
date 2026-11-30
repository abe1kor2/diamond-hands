---
name: news-watch
description: Check news and regulatory filings for holdings and watchlist names, new items only. Use for "any news on X," "anything new on my stocks," "why is X moving," CEO/CFO changes, earnings releases, deals, lawsuits, analyst rating changes, insider trades, or the scheduled hourly news sweep.
argument-hint: "[TICKER ...]"
---

# News watch

Run:
```
uv run --project "${CLAUDE_PLUGIN_ROOT}" dh news [TICKER ...] [--hours 48] [--all] [--quiet] [--json] [--dry-run]
```
- No tickers: every holding, active plan, watchlist name and core holding.
- `--quiet` (scheduled runs) prints only new items, and nothing at all when there are none. `--all` also shows items already shown. `--dry-run` doesn't record what was shown.

## Sources
- **SEC EDGAR** filings (needs `sec_user_agent` in config.yaml; without it `dh` prints "SEC: not checked"): 8-Ks, with items 1.01, 1.03, 2.01, 2.02, 2.05, 2.06, 3.01, 4.01, 4.02, 5.01, 5.02 and 8.01 named; 6-K and 40-F for cross-listed Canadian issuers; Form 4 insider filings as a count with a link.
- **Yahoo Finance headlines** per ticker, and any company newsroom feed listed under `news_feeds:` in config.yaml.
- Canadian-only issuers (no SEC filings) get headlines only, with "SEDAR+ filings: not covered".
- CDRs (`aliases:`) get their underlying's filings and headlines, labelled "via NVDA". Core holdings get fund-level headlines only.

## What each item carries
- Time in the trader's zone, the headline or filing, tags, source and link.
- Tags come from fixed keyword and 8-K item rules: leadership · earnings · deal · legal · regulatory · analyst · insider · offering/buyback · other. They're labels, not a reading of the story.
- "follow-up to …" when the item shares at least half its title words with one shown in the last 7 days, or is an amended filing.
- Per ticker: the change vs the prior close, marked **MOVING** at ±`alerts.news_move_pct` (default 3%), and the active plan's stop distance, earnings inside the hold and out-by date.
- Shown items are remembered in `state/news_seen.json` (entries are only added).

## How to relay
- Headlines are leads, not facts: open the link before stating what happened, and say who reported it. A filing beats a headline.
- Never summarize a story you couldn't read; say so.
- Lead with filings and anything MOVING. Report what was published and how the price moved; never what it means for the stock.
- Scheduled runs with nothing new send nothing.
