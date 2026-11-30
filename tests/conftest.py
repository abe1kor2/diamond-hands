import pytest
import requests

from diamond_hands import store, timeutil
from diamond_hands.config import load_config
from diamond_hands.data import http, nasdaq, yahoo

CONFIG = """
timezone: America/St_Johns
base_currency: CAD
account_equity: 37615
watchlist: []
paper_book:
  enabled: true
  starting_capital: 100000
  benchmark: VFV.TO
"""


@pytest.fixture(autouse=True)
def isolated(tmp_path_factory, monkeypatch):
    """Every test: a throwaway DH_HOME, an unpinned clock, no replay, writable state, and no network."""
    monkeypatch.setenv("DH_HOME", str(tmp_path_factory.mktemp("dh-home")))
    for var in ("DH_NOW", "DH_REPLAY", "DH_RECORD"):
        monkeypatch.delenv(var, raising=False)
    timeutil.pin_now(None)
    http.configure(None, None)
    store.set_read_only(None)
    nasdaq.reset()
    yahoo.reset()

    def no_network(self, request, *a, **k):
        raise RuntimeError(f"network call during tests: {request.method} {request.url}")

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", no_network)
    yield
    timeutil.pin_now(None)
    http.configure(None, None)
    store.set_read_only(None)


@pytest.fixture
def cfg(tmp_path):
    p = tmp_path / "config.yaml"
    p.write_text(CONFIG)
    return load_config(p)
