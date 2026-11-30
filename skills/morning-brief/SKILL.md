---
name: morning-brief
description: Pre-market summary. Use for the scheduled morning run or when the trader asks "what's happening this morning," "morning brief," "anything overnight," or "what do I need to know before the open."
---

# Morning brief

Combine, short and facts-only:
1. Plan status: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh plan show`.
2. Holdings vs levels: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh watch` (`level-watch`). Pre-market prices: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh holdings`, then `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh quote TICKER` for the pre-market line on each holding.
3. Overnight material news: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh news --hours 16` (`news-watch`). Lead with filings and anything marked MOVING.
4. Sentiment snapshot for holdings and the market (`sentiment`: not built yet).
5. Today's and tomorrow's events: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh calendar --days 2`. Lead with anything inside a hold or past its out-by date. On a holiday, say which market is closed.
6. Any plan with a level, out-by date, or earnings today.
7. Earnings: for a holding or watchlist name reporting after today's close or before tomorrow's open, run `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh expected-move TICKER` so the options-implied move is saved for the recap. For one that reported since yesterday's close, run `earnings-recap`.

Skip any section that has nothing new. Mention unbuilt sections once, in one line.
