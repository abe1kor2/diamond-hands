---
name: weekly-review
description: Weekend review of every position and idea. Use for the weekly run, "give me the week," "weekly review," "how did my positions do this week," or "what's coming up next week."
---

# Weekly review

1. `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh plan show --history`: each position vs plan (stop, T1, out-by) and every plan change logged this week.
2. `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh analytics`: week change and weekly trend line, latest candles, volume trend, watchlist names near their levels.
3. `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh paper scorecard`: paper book vs benchmark.
4. The week's news: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh news --hours 168 --all` (filings and headlines per holding).
5. Next two weeks: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh calendar`, covering earnings, ex-dividend dates, key releases, holidays, and out-by dates, with what lands inside a hold.
6. Sentiment trend (`sentiment`: not built yet).
