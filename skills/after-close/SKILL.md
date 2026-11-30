---
name: after-close
description: End-of-day check. Use for the scheduled after-close run, "how did today close," "end of day check," "did anything hit my stop today," or "what's on for tomorrow."
---

# After close

Run `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh close-check`. It covers:
1. Official closes vs close-based stops, T1 touches and out-by dates (`level-watch`), plus the trader's own alerts (`dh alert`).
2. Candle and volume flags for every plan and watchlist name (`analytics`).
3. Trailing stop raises due (proposed; logged only when the trader confirms).
4. Close cross-check between Nasdaq and Yahoo Finance for open positions (skipped, with the reason, when the second source doesn't answer).
5. Paper book fills, the day's equity entry and the scorecard (`paper-book`).
6. Tomorrow: today's and tomorrow's events, the same as `dh calendar --days 2` (earnings, ex-dividend dates, key releases, NYSE/TSX holidays and early closes, out-by dates). It's included in the output and in `--json` as `tomorrow`.

If it says there's no official close yet (the session is still open, or the source hasn't published it), close-based checks wait; say so. Send only what changed or matched a rule.
