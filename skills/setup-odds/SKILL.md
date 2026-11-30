---
name: setup-odds
description: Replay the trader's swing rules on a ticker's own daily history to show how often a setup reached T1 before its stop. Use when asked "how often does this work," "what are the odds," "has this setup worked on X before," "backtest this," or to test a rule before trusting it.
argument-hint: "TICKER [setup or close-above level]"
---

# Setup odds

Run:
```
uv run --project "${CLAUDE_PLUGIN_ROOT}" dh odds TICKER (--close-above X | --rule breakout20 | --rule reclaim20 | --rule oversold-bounce) [--stop-pct 8 | --stop-atr 2] [--t1-pct 10] [--hold-weeks 6] [--years 3] [--json]
```
Pick the trigger from the trader's question or plan: a level ("first close above 360") or a named rule:
- `breakout20`: a close above the prior 20-day closing high on at least `alerts.relative_volume_flag`× 20-day volume.
- `reclaim20`: a close back above a rising 20-day MA.
- `oversold-bounce`: RSI(14) under 30 within the last 5 sessions, then a close above the prior day's high.

How each instance is played, on daily bars only:
- Entry on the trigger day's close. The stop exits only on a **close** below it; an intraday low under the stop doesn't count.
- When a day's high reaches T1, `rules.t1_sell_fraction` is sold at T1, the stop moves to breakeven, then trails under higher swing lows (the same rule as the live trailing proposals).
- Time out at the hold length, at that day's close. Trades never overlap; a trade still open at the end of the data isn't counted.

It reports the number of instances, % reaching T1 first, % stopped before T1, % timed out, median sessions held, average/best/worst R, the worst drawdown (lowest low vs entry), and each trade. Under 15 instances it says **small sample**.

Relay it as printed, including the sample size and the closing line: "Past results describe history; they are not a forecast." Never turn it into odds for the next trade or a recommendation.
