"""Loads config.yaml (optional personal settings) into typed objects.

With no config.yaml, every setting falls back to a built-in default: the trading rules
below, US markets, USD, SPY as the benchmark, and the computer's own time zone.

Where the data lives (config.yaml, state/, logs/), first match wins:
  1. --config PATH (its folder) or the DH_HOME environment variable
  2. ~/.diamond-hands, when it exists
  3. the repo folder, when it already holds data (legacy; `dh migrate-home` copies it out)
  4. ~/.diamond-hands (created on first use)
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, fields
from datetime import date
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

from .timeutil import parse_date

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_HOME = Path("~/.diamond-hands")
CA_SUFFIXES = (".TO", ".V", ".NE", ".CN")


class ConfigError(Exception):
    pass


def is_canadian(ticker: str) -> bool:
    return ticker.upper().endswith(CA_SUFFIXES)


def infer_currency(ticker: str) -> str:
    return "CAD" if is_canadian(ticker) else "USD"


@dataclass
class SwingHolding:
    ticker: str
    shares: float
    avg_cost: float
    stop_close_below: float
    target_1: float | None = None
    out_by: date | None = None
    entry_date: date | None = None
    account: str = "real"


@dataclass
class Rules:
    hold_weeks: tuple[float, float] = (4, 8)
    target_1_pct: tuple[float, float] = (10, 12)
    t1_sell_fraction: float = 0.5
    after_target_1: str = "breakeven_then_trail_higher_swing_lows"
    stop_type: str = "close_based"
    stop_distance_pct: tuple[float, float] = (7, 10)
    trailing_lock_in_after_gain_pct: float = 10
    swing_lookback: int = 2
    risk_per_trade_pct: float = 1
    max_position_pct: float = 10
    max_open_ideas: int = 8
    min_reward_risk: float = 1.0  # reward:risk to T1
    max_total_open_risk_pct: float = 6  # risk-to-stop across open real positions, % of equity
    min_order: float = 0  # smallest position worth sizing, in base currency


@dataclass
class PaperCfg:
    enabled: bool = True
    starting_capital: float = 100_000
    benchmark: str = "SPY"


@dataclass
class AlertCfg:
    near_stop_band_pct: float = 1.5
    relative_volume_flag: float = 1.5
    big_candle_body_pct: float = 3.0
    sentiment_shift_flag: float = 20
    news_move_pct: float = 3.0  # MOVING flag on news: change vs prior close


@dataclass
class AccountCfg:
    equity: float | None = None
    cash: float | None = None
    cash_buffer_pct: float = 0.0


@dataclass
class ScanCfg:
    flag_pole_pct: float = 10.0  # bull flag: rise of at least this %
    flag_pole_max_sessions: int = 15  # ...over at most this many sessions
    flag_min_sessions: int = 5  # then a range lasting this many sessions
    flag_max_sessions: int = 10
    flag_range_atr: float = 1.5  # whose high-low span is at most this many ATR(14)
    throttle_seconds: float = 0.25  # pause between price requests
    universe_max_age_days: int = 7


@dataclass
class Config:
    timezone: str
    markets: list[str]
    base_currency: str
    fx_source: str
    account_equity: float | None
    core_holdings: list[str]
    swing_holdings: list[SwingHolding]
    watchlist: list[str]
    rules: Rules
    paper_book: PaperCfg
    alerts: AlertCfg
    us_index: str = "SPY"
    ca_index: str = "XIU.TO"
    sector_index: dict[str, str] = field(default_factory=dict)
    aliases: dict[str, str] = field(default_factory=dict)  # CDR -> US underlying, e.g. NVDA.NE -> NVDA
    accounts: dict[str, AccountCfg] = field(default_factory=dict)
    sec_user_agent: str | None = None
    news_feeds: dict[str, list[str]] = field(default_factory=dict)
    scan: ScanCfg = field(default_factory=ScanCfg)
    root: Path = ROOT
    from_file: bool = False
    legacy_home: bool = False  # data still lives in the repo folder

    @property
    def state_dir(self) -> Path:
        return self.root / "state"

    @property
    def logs_dir(self) -> Path:
        return self.root / "logs"

    def index_for(self, ticker: str) -> str:
        return self.ca_index if is_canadian(ticker) else self.us_index

    def underlying(self, ticker: str) -> str:
        """The listing that reports earnings, dividends and filings (the alias target, else the ticker)."""
        t = ticker.upper()
        return self.aliases.get(t, t)

    def same_company(self, ticker: str) -> set[str]:
        """The ticker, its underlying, and every other alias of that underlying."""
        u = self.underlying(ticker)
        return {ticker.upper(), u} | {k for k, v in self.aliases.items() if v == u}

    def account(self, name: str) -> AccountCfg | None:
        for k, v in self.accounts.items():
            if k.lower() == str(name).lower():
                return v
        return None

    def total_equity(self) -> float | None:
        """Equity across real accounts: the sum of `accounts` equity when every account sets one, else account_equity."""
        eqs = [a.equity for a in self.accounts.values()]
        if eqs and all(e is not None for e in eqs):
            return float(sum(eqs))
        return self.account_equity


def _pair(value: Any, name: str) -> tuple[float, float]:
    if isinstance(value, (list, tuple)) and len(value) == 2:
        return float(value[0]), float(value[1])
    raise ConfigError(f"rules.{name} must be a two-item list like [7, 10]")


def _rules(raw: dict) -> Rules:
    r = Rules()
    for f in fields(Rules):
        if f.name not in raw:
            continue
        current = getattr(r, f.name)
        v = raw[f.name]
        if isinstance(current, tuple):
            setattr(r, f.name, _pair(v, f.name))
        elif isinstance(current, int) and not isinstance(current, bool) and f.name in ("swing_lookback", "max_open_ideas"):
            setattr(r, f.name, int(v))
        elif isinstance(current, (int, float)):
            setattr(r, f.name, float(v))
        else:
            setattr(r, f.name, str(v))
    return r


def _holding(raw: dict, i: int) -> SwingHolding:
    if not isinstance(raw, dict):
        raise ConfigError(f"swing_holdings[{i}] must be a mapping")
    missing = [k for k in ("ticker", "shares", "avg_cost", "stop_close_below") if raw.get(k) is None]
    if missing:
        raise ConfigError(f"swing_holdings[{i}] is missing: {', '.join(missing)}")
    account = str(raw.get("account") or "real")
    if account == "paper":
        raise ConfigError(f"swing_holdings[{i}]: account 'paper' is reserved for the paper book")
    return SwingHolding(
        ticker=str(raw["ticker"]).upper(),
        shares=float(raw["shares"]),
        avg_cost=float(raw["avg_cost"]),
        stop_close_below=float(raw["stop_close_below"]),
        target_1=float(raw["target_1"]) if raw.get("target_1") is not None else None,
        out_by=parse_date(raw.get("out_by")),
        entry_date=parse_date(raw.get("entry_date")),
        account=account,
    )


def _valid_tz(name: str | None) -> bool:
    if not name:
        return False
    try:
        ZoneInfo(name)
        return True
    except Exception:  # noqa: BLE001 - zoneinfo raises several types
        return False


def system_timezone() -> str:
    """The computer's IANA time zone (TZ, then /etc/localtime), else US Eastern."""
    tz = os.environ.get("TZ", "").lstrip(":")
    if _valid_tz(tz):
        return tz
    try:
        target = os.path.realpath("/etc/localtime")
    except OSError:
        target = ""
    if "zoneinfo/" in target:
        name = target.split("zoneinfo/", 1)[1]
        if _valid_tz(name):
            return name
    return "America/New_York"


def legacy_data(root: Path | None = None) -> bool:
    """True when the repo folder already holds a config.yaml or files under state/ or logs/."""
    root = root or ROOT
    if (root / "config.yaml").exists():
        return True
    return any(p.is_file() for d in ("state", "logs") if (root / d).is_dir() for p in (root / d).rglob("*"))


def data_home() -> tuple[Path, bool]:
    """(folder for config.yaml, state/ and logs/, whether it's the legacy repo folder)."""
    env = os.environ.get("DH_HOME")
    if env:
        return Path(env).expanduser(), False
    home = DEFAULT_HOME.expanduser()
    if home.exists():
        return home, False
    if legacy_data(ROOT):
        return ROOT, True
    return home, False


def _accounts(raw: Any) -> dict[str, AccountCfg]:
    if not raw:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError("accounts must be a mapping like {TFSA: {equity: 40000, cash: 5000}}")
    out = {}
    for name, v in raw.items():
        v = v or {}
        if not isinstance(v, dict):
            raise ConfigError(f"accounts.{name} must be a mapping")
        if str(name) == "paper":
            raise ConfigError("accounts: 'paper' is reserved for the paper book")
        num = lambda k: float(v[k]) if v.get(k) not in (None, "") else None  # noqa: E731
        out[str(name)] = AccountCfg(num("equity"), num("cash"), float(v.get("cash_buffer_pct") or 0))
    return out


def _scan(raw: Any) -> ScanCfg:
    sc = ScanCfg()
    for f in fields(ScanCfg):
        if raw and f.name in raw:
            setattr(sc, f.name, type(getattr(sc, f.name))(raw[f.name]))
    return sc


def load_config(path: Path | str | None = None) -> Config:
    """Load config.yaml. An explicit path must exist; the default one is optional."""
    explicit = path is not None
    legacy = False
    if explicit:
        path = Path(path)
    else:
        home, legacy = data_home()
        path = home / "config.yaml"
    if path.exists():
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            raise ConfigError(f"{path} must be a YAML mapping")
    elif explicit:
        raise ConfigError(f"{path} not found")
    else:
        raw = {}

    tz = str(raw.get("timezone") or system_timezone())
    if not _valid_tz(tz):
        raise ConfigError(f"unknown timezone {tz!r}")

    base = str(raw.get("base_currency") or "USD").upper()
    if base not in ("CAD", "USD"):
        raise ConfigError("base_currency must be CAD or USD (FX comes from the Bank of Canada USD/CAD rate)")

    bm = raw.get("benchmarks") or {}
    paper = raw.get("paper_book") or {}
    alerts = raw.get("alerts") or {}
    eq = raw.get("account_equity")
    alert_names = {f.name for f in fields(AlertCfg)}

    return Config(
        timezone=tz,
        markets=[str(m) for m in raw.get("markets") or ["NYSE", "NASDAQ"]],
        base_currency=base,
        fx_source=str(raw.get("fx_source") or "bank_of_canada"),
        account_equity=float(eq) if eq not in (None, "") else None,
        core_holdings=[str(t).upper() for t in raw.get("core_holdings") or []],
        swing_holdings=[_holding(h, i) for i, h in enumerate(raw.get("swing_holdings") or [])],
        watchlist=[str(t).upper() for t in raw.get("watchlist") or []],
        rules=_rules(raw.get("rules") or {}),
        paper_book=PaperCfg(
            enabled=bool(paper.get("enabled", True)),
            starting_capital=float(paper.get("starting_capital", 100_000)),
            benchmark=str(paper.get("benchmark") or "SPY").upper(),
        ),
        alerts=AlertCfg(**{k: float(v) for k, v in alerts.items() if k in alert_names}),
        us_index=str(bm.get("us_index") or "SPY"),
        ca_index=str(bm.get("ca_index") or "XIU.TO"),
        sector_index={str(k).upper(): str(v) for k, v in (bm.get("sector") or {}).items()},
        aliases={str(k).upper(): str(v).upper() for k, v in (raw.get("aliases") or {}).items()},
        accounts=_accounts(raw.get("accounts")),
        sec_user_agent=str(raw["sec_user_agent"]).strip() if raw.get("sec_user_agent") else None,
        news_feeds={str(k).upper(): [str(u) for u in (v if isinstance(v, list) else [v])] for k, v in (raw.get("news_feeds") or {}).items()},
        scan=_scan(raw.get("scan") or {}),
        root=path.resolve().parent,
        from_file=path.exists(),
        legacy_home=legacy,
    )
