---
name: trade-plan
description: Build a written plan and risk card for a trade idea or an existing position. Use when the trader asks to plan a trade, size a position, or see entry, stop, target, and out-by levels. Triggers include "plan a buy of X," "how many shares can I buy," "where could my stop go," "is this within my rules," "risk card for X."
argument-hint: "TICKER [trigger] [stop] [T1] [out-by]"
---

# Trade plan

Every trade gets these before it starts, using `config.yaml` `rules`:
- **Buy-in:** zone or trigger (limit, or "first close above X").
- **T1:** about +10–12%, sell half. Then the stop moves to breakeven and trails under higher swing lows. No fixed cap on the rest.
- **Stop:** close-based, about 7–10% under entry or under the weekly trend.
- **Out-by:** 4–8 weeks.
- **Size:** about 1% equity at risk to the stop, capped at 10% of equity, and within the cash the account has after its buffer (`accounts:` in config.yaml).
- **Catalysts inside the hold:** earnings (from `dh`). Ex-dividend dates and key releases: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh calendar TICKER --days <days until out-by>` (the economic calendar only reaches about three weeks ahead).

The trader supplies the levels. If the trigger, stop, T1 or out-by date is missing, ask for it; don't pick one.

## Commands
- New idea: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh plan new TICKER --limit X | --close-above X | --zone LOW HIGH --stop S --t1 T --out-by YYYY-MM-DD [--shares N] [--account TFSA] [--ack-earnings]`. With no `--shares`, the card shows the share count that fits the rules and which limit decided it.
- Change a plan: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh plan update TICKER [--stop S] [--t1 T] [--out-by D] [--ack-earnings] --reason "..."`.
- Existing plan's card: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh risk-card TICKER`.
- Candidate levels: `uv run --project "${CLAUDE_PLUGIN_ROOT}" dh plan levels TICKER --entry X [--atr-mult 2] [--t1-r 1.5]` lists close-based stops (N × ATR(14) under the entry, the latest higher swing low, the 10-week MA, and each end of the stop rule), each with its distance, ✓/✗ against the stop rule, and T1 at 1R/1.5R/2R with ✓/✗ against the T1 rule. It refuses a candidate (and says why) when it sits at or above the entry, less than one day's ATR below it, or outside the stop rule. Relay these as "candidates vs your rules"; never say which to use. The trader still supplies the levels.
- Paper ideas go through `paper-book`.
- `--ack-earnings` records that the trader knows earnings fall inside the hold; only then does that check pass.

## Risk card
`dh` prints it in this shape (example numbers only):
```
NVDA  |  Entry 35.29  |  Stop (close) 31.80  |  Risk/share 3.49
Shares 97  |  $ at risk 338.53 CAD (0.9% of equity)  |  size to your rules: 106 sh (limited by: position cap)
T1 39.00 (+10.5%, 1.06R) sell half  |  Out by Dec 11
Earnings inside hold: YES (Nov 17), acknowledged
Rule check: size 9.10%/10% ✓  risk 0.90%/1% ✓  idea count 7/8 ✓  stop below entry ✓  R:R 1.06/1 ✓  earnings in hold: acknowledged ✓  duplicate: none ✓  total open risk 0.90%/6% ✓  → PASS
Plan vs rules: stop 9.9% under entry (rule 7–10) ✓ · T1 +10.5% (rule 10–12) ✓ · hold 5.6 wks (rule 4–8) ✓
```
The checks, each ✓ / ✗ / ? (? = data unknown, never a BLOCK):
- **size** and **risk** against `max_position_pct` and `risk_per_trade_pct` of the account's equity; **idea count** against `max_open_ideas`.
- **stop below entry**: a stop at or above the entry is a BLOCK.
- **R:R** to T1 against `rules.min_reward_risk` (default 1.0).
- **earnings in hold**: a report between entry and out-by is a BLOCK unless the plan was saved with `--ack-earnings`.
- **duplicate**: another active plan on the same company in a real account, including a CDR and its underlying (`aliases:`). Paper is checked separately.
- **total open risk**: risk-to-stop across open real positions plus this one, converted at the Bank of Canada rate, against `rules.max_total_open_risk_pct` (default 6) of total equity.
- **size to your rules** names the limit that decided it: risk %, position cap, cash available, or min order.

PASS/BLOCK reports against the trader's own limits; it never decides and never places anything. Exits and sells are never checked or blocked. Every plan and change is appended to `state/plans.jsonl`.
