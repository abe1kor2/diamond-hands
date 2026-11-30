---
name: scanner
description: List which names matched a daily setup today, as facts. Use for "what's breaking out," "scan for setups," "any bull flags," "what's oversold," "what matched my rules today," or the evening scan.
argument-hint: "[--universe sp500,tsx60,watchlist] [--setup NAME]"
---

# Scanner

Run:
```
uv run --project "${CLAUDE_PLUGIN_ROOT}" dh scan [--universe sp500,tsx60,watchlist] [--setup breakout20|reclaim20|bull-flag|oversold-bounce] [--json]
```
- Universe (default all three): S&P 500 and S&P/TSX 60 members from Wikipedia, saved in `state/universe/` and reused for 7 days (if a refresh fails, `dh` uses the saved list and says how old it is), plus the watchlist.
- Daily bars only, from official closes. They're cached in `state/bars/`, so later runs fetch only the new sessions. The first full run takes a few minutes; `dh` paces its requests.

Setups (thresholds in config.yaml `scan:` and `alerts:`):
- **breakout20**: a close above the prior 20-day closing high on at least `alerts.relative_volume_flag`× 20-day volume.
- **reclaim20**: a close back above a rising 20-day MA.
- **bull-flag**: a rise of at least `scan.flag_pole_pct` within `scan.flag_pole_max_sessions` sessions, then a `flag_min_sessions`–`flag_max_sessions`-session range no wider than `flag_range_atr` × ATR(14).
- **oversold-bounce**: RSI(14) under 30 within the last 5 sessions, then a close above the prior day's high.

Each match is one fact line, plus price vs the 50- and 200-day MAs, the weekly close vs the 10-week MA, and the next earnings date. Matches are grouped by setup and listed **alphabetically**: no ranking, score or "best". Relay them that way and say how many names were skipped and why. A match is a rule match, not a trade idea; never suggest buying one. To test a setup on one name's history, use `setup-odds`.
