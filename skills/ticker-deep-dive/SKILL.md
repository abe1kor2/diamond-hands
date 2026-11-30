---
name: ticker-deep-dive
description: One full picture of a single ticker. Use for "tell me everything about X," "deep dive on X," "give me the full picture on X," or before planning a new trade.
argument-hint: "TICKER"
---

# Ticker deep dive

Run in order and merge into one report:
1. `level-watch`: if held, `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh watch` (that ticker's line).
2. `analytics`: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh analytics TICKER`.
3. The risk card if a plan exists: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh risk-card TICKER`.
4. `calendar`: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh calendar TICKER --days 30`.
5. `news-watch`: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh news TICKER --hours 168 --all` (last 7 days).
6. Reported numbers: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh financials TICKER` (US filers and 40-F filers; "not covered" otherwise).
7. `setup-odds`: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh odds TICKER --rule breakout20` (or the setup the trader names).
8. `sentiment`: not built yet.

Facts first, one line per section headline, sources at the end.
