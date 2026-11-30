from datetime import date, datetime, timedelta

import pytest
from helpers import ET, mkbar, mkseries

from diamond_hands import cli, config
from diamond_hands.alerts import AdhocAlert, AdhocBook, check_adhoc
from diamond_hands.cli import main
from diamond_hands.config import load_config
from diamond_hands.store import Store

# ---------------------------------------------------------------- ad-hoc alerts


def alert(kind, level):
    return AdhocAlert("al-1", "XYZ", kind, level, "", "2026-11-20T15:00:00+00:00")


@pytest.mark.parametrize(
    "kind, level, final, fires, words",
    [
        ("close_below", 31.80, True, True, "Closed 31.50, below your 31.80 alert level"),
        ("close_below", 31.80, False, False, None),  # close variants wait for the official close
        ("close_above", 31.00, True, True, "Closed 31.50, above your 31.00 alert level"),
        ("below", 31.30, False, True, "Touched 31.20 (intraday), at or below your 31.30 alert level"),
        ("above", 33.40, False, True, "Touched 33.50 (intraday), at or above your 33.40 alert level"),
        ("above", 34.00, True, False, None),
        ("move", 3.0, False, True, "Trading (intraday) 31.50, -4.5% vs the prior close 33.00"),
        ("move", 5.0, True, False, None),
    ],
)
def test_check_adhoc(kind, level, final, fires, words):
    hit = check_adhoc(alert(kind, level), date(2026, 11, 23), 31.50, 31.20, 33.50, 33.00, final, "Nasdaq")
    assert (hit is not None) is fires
    if hit:
        assert words in hit.headline and hit.key == f"XYZ|adhoc:al-1|{hit.level}|2026-11-20"


def test_remove_appends_and_keeps_the_original(tmp_path):
    book = AdhocBook(Store(tmp_path / "state"))
    a = book.add("xyz", "close_below", 31.8, "under the base")
    assert [x.alert_id for x in book.active()] == [a.alert_id]
    assert book.remove(a.alert_id) and book.active() == []
    assert not book.remove(a.alert_id)
    lines = (tmp_path / "state" / "alerts.jsonl").read_text().splitlines()
    assert len(lines) == 2 and '"type": "alert"' in lines[0] and '"type": "removed"' in lines[1]


def test_watch_fires_an_adhoc_alert_once(tmp_path, monkeypatch, capsys):
    p = tmp_path / "config.yaml"
    p.write_text("timezone: America/Toronto\npaper_book: {enabled: false}\n")
    bars = [mkbar(date(2026, 11, d), 34, 35, 33, 34) for d in (16, 17, 18, 19)] + [mkbar(date(2026, 11, 20), 33, 33.5, 31.2, 31.5)]
    monkeypatch.setattr(cli.App, "daily", lambda self, s: mkseries("XYZ", bars))
    monkeypatch.setattr(cli, "now_utc", lambda: datetime(2026, 11, 20, 17, 0, tzinfo=ET))
    assert main(["--config", str(p), "alert", "add", "XYZ", "--close-below", "31.80", "--note", "base"]) == 0
    capsys.readouterr()
    assert main(["--config", str(p), "watch"]) == 0
    out = capsys.readouterr().out
    assert "[XYZ] Closed 31.50, below your 31.80 alert level (Nov 20 close)." in out
    assert main(["--config", str(p), "watch", "--quiet"]) == 0
    assert "below your 31.80 alert level" not in capsys.readouterr().out  # fired once
    assert main(["--config", str(p), "alert", "list"]) == 0
    assert "XYZ: close below 31.80 (base)" in capsys.readouterr().out

