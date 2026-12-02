# Diamond Hands

A facts-first swing-trading partner for Claude Code.

Diamond Hands holds every trade to a written plan. It prices what you hold, checks stops on the daily close, prints a risk card before you commit, reads new SEC filings and headlines, lays out the earnings dates and market holidays ahead, replays a setup on years of daily history, scans the market for daily setups, and keeps a paper book that fills only at real prices.

It tells you what matched your rules. You make every call. It never places orders.

## How it works
- **Facts, not opinions.** You get "closed below your 138 stop," never "you should sell."
- **Every number comes from a calculation or a source.** The `dh` CLI does the math and Claude relays it. Each figure shows its source and time. When a source fails, the report says `no data from <source>` and skips that check. It never guesses.
- **Stops trigger on the daily close.** An intraday dip below the stop doesn't count.
- **History is append-only.** Trades, plan changes and alerts are saved as new entries. Nothing is edited or backdated.
- **Paper and real never mix.** Benchmarks are only used for comparison.
- **No broker access.** It has no credentials and places no orders. You report your fills and Diamond Hands records them.

Diamond Hands is built for Canadian accounts as well as US ones: TFSA and FHSA labels, TSX listings and holidays, CAD at the Bank of Canada USD/CAD rate, and CDRs linked to their US parent company.

## Install
Requires [Claude Code](https://claude.com/claude-code) and [uv](https://docs.astral.sh/uv/). uv installs Python 3.11+ if you don't have it.

```
/plugin marketplace add abe1kor2/diamond-hands
/plugin install diamond-hands
```

You don't need API keys, accounts or a config file.

For development, from a clone:
```sh
git clone https://github.com/abe1kor2/diamond-hands.git && cd diamond-hands
uv sync
claude --plugin-dir .
```

## Quick start
Talk to it in plain language:
- "I'm holding 20 NVDA at 150 in my TFSA, stop 138, target 166, out by Dec 31"
- "What am I holding?"
- "Plan a buy of AVGO on a close above 360"
- "Anything new on my stocks?"
- "What's on the calendar this week? Is the TSX open tomorrow?"
- "How often has a 20-day breakout worked on DIS?"
- "What's breaking out today?"
- "Alert me if AMD closes below 140"

Or use the CLI directly: `uv run dh --help`.

## Slash commands
Commands are namespaced (`/diamond-hands:brief`), and the short form works when no other plugin uses the same name. `/holdings` and `/calendar` are skills that you call directly.

**Positions and plans**

| Command | What it does |
|---|---|
| `/holdings` | What you hold, priced now, with P&L and the distance to your stop and T1 |
| `/quote TICKER` | The current price of any ticker, plus your position if you hold it |
| `/log-trade bought 10 NVDA @ 160` | Records your own fill or an existing position. Sells show realized P&L |
| `/plan TICKER` | A trade plan and risk card, with candidate stops and T1s measured against your rules |
| `/levels` | Holdings against their stops, targets, buy zones and trailing stops |
| `/alert add TICKER --close-below X` | Your own price alerts: a close above or below a price, a touch, or a % move |
| `/paper` | Paper book orders, fills and the scorecard against the benchmark |

**Research**

| Command | What it does |
|---|---|
| `/news [TICKER]` | New SEC filings and headlines, tagged, with the price move and your plan |
| `/earnings TICKER` | Reported numbers from SEC filings, a recap of the call, and the market's reaction compared with peers, the index and the options-implied move, with sources |
| `/analyze TICKER` | Volume, candles, trend, moving averages, RSI, ATR, support and resistance |
| `/volume TICKER` | Relative volume against the 20- and 50-day averages |
| `/candles TICKER` | The last 5 daily candles |
| `/odds TICKER` | Your swing rules replayed on the ticker's daily history |
| `/scan` | S&P 500, TSX 60 and watchlist names that matched a daily setup today |
| `/calendar [days]` | Earnings, ex-dividend dates, key economic releases, NYSE and TSX holidays and early closes, and out-by dates |
| `/deep-dive TICKER` | All of the above for one ticker in a single report |

**Routines**

| Command | What it does |
|---|---|
| `/brief` | Pre-market: plan status, pre-market prices, overnight filings and news, and today's events |
| `/close` | After the close: close-based stops, your alerts, analytics flags, trailing-stop proposals, the paper scorecard and tomorrow's events |
| `/week` | Weekend review: every position against its plan, the week's plan changes and news, the paper book, and the next two weeks of events |

## Trading rules
Every check runs against the rules in your config. The defaults are:

| Rule | Default |
|---|---|
| Stop | 7–10% below entry, triggered by the daily close |
| First target (T1) | +10–12%. Sell half, move the stop to breakeven, then trail it under higher swing lows |
| Lock-in | Once a position is up 10%, its stop only moves up |
| Hold | 4–8 weeks, with an out-by date on every plan |
| Risk per trade | 1% of equity |
| Largest position | 10% of equity |
| Reward:risk to T1 | at least 1.0 |
| Total open risk | at most 6% of equity across open positions |
| Open ideas | 8 at most. Paper buys past this are refused |

**Risk card.** Every plan gets one. It shows the share count and which limit set it (risk %, position cap, cash available or minimum order), the risk in dollars and as a % of equity, and R:R. It then checks size, risk, idea count, stop below entry, R:R, earnings inside the hold, duplicates and total open risk, and gives one verdict: PASS or BLOCK.
- Earnings inside the hold block the plan until you accept them with `--ack-earnings`.
- A duplicate is the same company in another active plan. A CDR and its US parent count as the same company.

**Candidate levels.** `dh plan levels TICKER --entry X` lists candidate stops (an ATR multiple, the latest higher swing low, the 10-week MA, and your % rule) and candidate T1s. It measures each one against your rules and doesn't pick one.

## Your data and settings
Your data lives outside the plugin folder, in `~/.diamond-hands/` (or wherever `DH_HOME` points):
- `config.yaml`
- `state/`: append-only trade, plan and alert logs
- `logs/`

Plugin updates never touch this folder.

Everything has a default: US markets, USD, SPY as the benchmark, your computer's time zone, and the trading rules above. To change any of them, copy [`config.example.yaml`](config.example.yaml) to `~/.diamond-hands/config.yaml` and keep only the lines you want. You can set your watchlist, accounts and equity, base currency, CDR aliases, news feeds and thresholds there.

**Canadian setup.** The example file has a commented block you can turn on:
- TFSA and FHSA accounts, each with its own equity and cash for sizing
- TSX listings (`.TO`), priced through Yahoo Finance
- CAD as the base currency, converted at the Bank of Canada USD/CAD rate
- CDR aliases (for example `NVDA.NE: NVDA`). Earnings, dividends, news and filings come from the US parent company and are labelled "(via NVDA)". Prices stay the CDR's own.

**SEC filings.** SEC EDGAR asks every client to identify itself. Set `sec_user_agent: "Your Name you@example.com"` in `config.yaml` to turn on filings in `/news` and the reported numbers in `/earnings` and `/deep-dive`.

**Upgrading from an older version.** Older versions kept `state/` in the repo folder. `dh` keeps using it there and prints a one-line hint until you run `uv run dh migrate-home`. That command copies `config.yaml`, `state/` and `logs/` to `~/.diamond-hands`, checks each file's SHA-256, and leaves the originals in place.

## Data sources
All of these are public and need no key.

| Source | Used for |
|---|---|
| Nasdaq | US stocks and ETFs: live quotes, daily bars, pre-market and after-hours prices, earnings dates and EPS surprises, option chains, dividends, and the economic calendar |
| Yahoo Finance | The fallback for all of the above and the only source for TSX tickers. Also gives ex-dividend dates for Canadian listings and headline feeds for `/news` |
| SEC EDGAR | Filings for `/news` (8-K items, 6-K, 40-F, Form 4) and reported financials from XBRL company facts |
| Company newsroom RSS | Optional extra headline feeds, set under `news_feeds:` in `config.yaml` |
| Bank of Canada Valet | The official USD/CAD rate, used whenever CAD and USD are mixed |
| Federal Reserve and Bank of Canada | Official rate-decision schedules for `/calendar`, so a decision shows even when the economic calendar misses the day |
| Wikipedia | S&P 500 and S&P/TSX 60 member lists for `/scan`, saved and reused for 7 days |
| NYSE and TSX | Holidays worked out from each exchange's standing rules. TSX early closes come from TSX's published calendar (2026–2027) |

`/earnings` also reads public web pages, such as call transcripts, analyst roundups and options briefs, through Claude Code's web search and fetch tools. It links every page it used.

Both price APIs are public but unofficial, so either can change or start rate-limiting without notice. Diamond Hands tries Nasdaq first, then Yahoo. If both fail, the report says so and skips that check.

## Scheduled runs
[`scripts/crontab.example`](scripts/crontab.example) sets up a weekday schedule:

| Time (ET) | Job |
|---|---|
| 8:00 AM | Pre-market brief |
| Hourly :30, 10:30 AM–3:30 PM | Level watch |
| Hourly :45, 10:45 AM–3:45 PM | News |
| 6:00 PM | After-close check |
| Saturday 10:00 AM | Weekly review |

The market-hours jobs start with `uv run dh market-open --quiet &&`, so they skip weekends, holidays and the hours after an early close. Scheduled runs stay quiet when nothing matched, and each alert fires only once.

For scheduled runs:
- Allow `Bash(uv run --project:*)` in `.claude/settings.local.json`.
- For `/earnings`, also allow `WebSearch` and `WebFetch`.

The file also has cheaper versions of the watch and news jobs that call `dh` directly instead of starting Claude.

## Development
```sh
uv run pytest
```
The test suite makes no network calls. A guard in `tests/conftest.py` fails any real HTTP request.

**Replay.** You can rerun any command exactly as it ran on a past date, using saved responses:
```sh
uv run dh --now 2026-11-27T16:05-05:00 --replay tests/fixtures/replay/2026-11-27 close-check --dry-run
uv run dh --now 2026-11-26T12:00-03:30 --replay tests/fixtures/replay/2026-11-26 calendar --days 3
```
- `--now` (or `DH_NOW`) sets the clock to an ISO time with its UTC offset.
- `--replay DIR` (or `DH_REPLAY`) answers every request from the responses saved in `DIR`. A request that isn't saved there prints `no data from <source>: not in replay data` and never goes to the network.
- Any run with `--now` or `--replay` is read-only. It writes nothing to `state/` or `logs/`, because anything it saved would be backdated.
- `DH_RECORD=DIR` saves every response as the run goes.
- `uv run python scripts/record_replay.py` records the fixtures again for three test days:
  - 2026-11-25: a regular session
  - 2026-11-26: US Thanksgiving, NYSE closed, TSX open
  - 2026-11-27: the NYSE's 1:00 PM early close

**Layout**
```
.claude-plugin/          plugin manifest and marketplace listing
skills/diamond-hands/    main skill: shared rules, dh reference, routing
skills/<name>/           holdings, trade-log, trade-plan, level-watch, analytics, news-watch,
                         earnings-recap, calendar, setup-odds, scanner, paper-book,
                         morning-brief, after-close, weekly-review, ticker-deep-dive
commands/                slash commands
diamond_hands/           the dh CLI (Python)
tests/                   pytest suite; tests/fixtures/replay/ holds recorded responses
config.example.yaml      every setting and its default
scripts/                 crontab.example, record_replay.py
```

## License
[MIT](LICENSE)

Analysis only, not financial advice.
