---
name: paper-book
description: Run and report the virtual paper account. Use for paper trade orders and fills, the end-of-day scorecard, or questions about paper performance vs the benchmark. Triggers include "paper buy X," "how's the paper book doing," "paper scorecard," "cancel my paper order."
argument-hint: "[buy|sell|cancel|process|scorecard|ledger ...]"
---

# Paper book

- Starts at `paper_book.starting_capital`; compared to `paper_book.benchmark` as a yardstick only.
- Fills on real prices only: limits when price trades through; buy-on-close triggers and stops on the official close; targets on an intraday touch. After T1 the stop moves to breakeven automatically.
- USD converts at the official Bank of Canada rate for the fill date.
- Append-only `state/ledger.jsonl`; every list shown newest first.
- Paper and real never mix.

## Commands
- Buy (with its plan): `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh paper buy TICKER --limit X | --close-above X | --moc --stop S [--t1 T] [--out-by D] [--shares N]`. With no `--shares`, size follows the risk, position and paper-cash limits. When the paper book is already at `rules.max_open_ideas`, `dh` prints the card with BLOCK and doesn't place the paper order (adding to an existing paper idea is fine).
- Sell: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh paper sell TICKER --limit X | --moc --shares N | --all`
- Cancel: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh paper cancel ORDER_ID`
- Check fills now: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh paper process [--eod]` (`dh watch` and `dh close-check` also do this)
- Scorecard: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh paper scorecard` (equity, cash, positions, realized and unrealized P&L, vs benchmark, open orders)
- Ledger: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh paper ledger [--limit N]`

## Not built yet
- Day change, and today's fills, targets, stops and expiries on the scorecard.
- Finalizing provisional FX rates with a new entry.
