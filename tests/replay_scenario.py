"""One trader setup shared by the replay tests and scripts/record_replay.py.

The recorded responses under tests/fixtures/replay/<date>/ were captured by running COMMANDS for each date
with the clock pinned to DATES[date]. Tests replay the same commands against the same setup.
"""

from pathlib import Path

from diamond_hands.cli import main

FIXTURES = Path(__file__).parent / "fixtures" / "replay"
DATES = {
    "2026-11-25": "2026-11-25T16:30-05:00",  # a regular session, after the close
    "2026-11-26": "2026-11-26T12:00-03:30",  # US Thanksgiving: NYSE closed, TSX open
    "2026-11-27": "2026-11-27T16:05-05:00",  # NYSE 1:00 PM early close
}
CONFIG = """\
timezone: America/St_Johns
base_currency: CAD
markets: [TSX, NYSE, NASDAQ]
account_equity: 60000
accounts:
  TFSA: {equity: 40000, cash: 8000, cash_buffer_pct: 5}
  FHSA: {equity: 20000, cash: 3000}
watchlist: [DIS, NVDA.NE]
core_holdings: [VFV.TO]
aliases: {NVDA.NE: NVDA}
sec_user_agent: "DiamondHands test-fixtures admin@example.com"
news_feeds:
  NVDA: [https://nvidianews.nvidia.com/releases.xml]
  DIS: [https://thewaltdisneycompany.com/feed/]
paper_book: {enabled: true, starting_capital: 100000, benchmark: VFV.TO}
"""
SETUP = [
    ["trade", "buy", "NVDA", "--shares", "10", "--price", "150", "--stop", "138", "--t1", "166", "--out-by", "2026-12-31",
     "--account", "TFSA", "--time", "2026-11-10", "--offline"],
    ["trade", "buy", "L.TO", "--shares", "20", "--price", "150", "--stop", "139", "--t1", "168", "--out-by", "2027-01-15",
     "--account", "FHSA", "--time", "2026-11-12", "--offline"],
    ["plan", "new", "UBER", "--close-above", "70", "--stop", "64", "--t1", "77.5", "--out-by", "2027-01-08", "--account", "TFSA", "--offline"],
]
DAILY = [
    ["quote", "NVDA", "NVDA.NE", "DIS", "UBER", "L.TO", "VFV.TO", "SPY", "XIU.TO"],
    ["analytics"],
    ["watch", "--dry-run"],
    ["close-check", "--dry-run"],
    ["calendar", "--days", "3"],
    ["holdings"],
    ["fx"],
]
EXTRA = [  # recorded for the last date only
    ["news", "--hours", "120", "--dry-run"],
    ["financials", "NVDA"],
    ["financials", "TRI"],
    ["financials", "L.TO"],
    ["odds", "NVDA", "--rule", "breakout20", "--years", "2"],
    ["plan", "levels", "NVDA", "--entry", "150"],
]
COMMANDS = {"2026-11-25": DAILY, "2026-11-26": DAILY, "2026-11-27": DAILY + EXTRA}


def make_home(folder: Path) -> Path:
    """Write the config and record the setup trades (no network: --offline)."""
    folder.mkdir(parents=True, exist_ok=True)
    cfg = folder / "config.yaml"
    cfg.write_text(CONFIG)
    for argv in SETUP:
        assert main(["--config", str(cfg)] + argv) == 0, argv
    return cfg


def replay(cfg: Path, day: str, argv: list[str]) -> int:
    return main(["--config", str(cfg), "--now", DATES[day], "--replay", str(FIXTURES / day)] + argv)
