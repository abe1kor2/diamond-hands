---
name: level-watch
description: Check where each holding and pending order sits against its stop, targets, buy zone, and trailing stop, and set the trader's own price alerts. Use for "where are my stops," "anything near a target," "alert me if X closes below Y," "tell me if X moves 5%," or the scheduled hourly price watch.
---

# Level watch

Run `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh watch` (scheduled runs: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh watch --quiet`, which prints only new alerts, data gaps and paper fills). It covers every active real-account plan in `state/plans.jsonl`:
- Current price, day high/low, change vs prior close (source + time).
- Distance to stop, T1, and buy trigger in % and price.

## Flags (each fires once per key: ticker + rule + level + date)
- T1 touched intraday.
- Entered buy zone / limit traded through / close above trigger.
- Within `alerts.near_stop_band_pct` of the stop.
- **After the close only:** closed below the stop (close-based; intraday breaks are reported, not triggered).
- Trailing lock-in: once up ≥ `rules.trailing_lock_in_after_gain_pct` (or after T1), `dh` proposes a higher stop: breakeven or the latest higher swing low. Stops never move down. The raise is logged only when the trader confirms: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh plan update TICKER --stop X --reason "..."`.
- Out-by date reached.

## The trader's own alerts
- Add: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh alert add TICKER --close-below X | --close-above X | --below X | --above X | --move PCT [--note "..."]`
- List: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh alert list` · Remove: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh alert remove ID` (appends a "removed" entry to `state/alerts.jsonl`; the original stays).
- `dh watch` and `dh close-check` check them, and each fires once. Close variants (`--close-below`, `--close-above`) fire only on an official close; touch variants (`--below`, `--above`) say "touched (intraday)"; `--move` compares with the prior close.
- No time-of-day or opening-bell alerts.

Relay the new alerts as printed. If nothing new matched on a scheduled run, send nothing.
