from datetime import date, datetime, timedelta

import pytest
from helpers import ET, mkbar, mkseries

from diamond_hands import cli, config, home
from diamond_hands.alerts import AdhocAlert, AdhocBook, check_adhoc
from diamond_hands.cli import main
from diamond_hands.config import data_home, load_config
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


# ---------------------------------------------------------------- data home


def test_data_home_resolution(tmp_path, monkeypatch):
    repo, user = tmp_path / "repo", tmp_path / "user-home"
    repo.mkdir()
    monkeypatch.setattr(config, "ROOT", repo)
    monkeypatch.setattr(config, "DEFAULT_HOME", user / ".diamond-hands")
    monkeypatch.setenv("DH_HOME", str(tmp_path / "custom"))
    assert data_home() == (tmp_path / "custom", False)
    monkeypatch.delenv("DH_HOME")
    assert data_home() == (user / ".diamond-hands", False)  # fresh install
    (repo / "state").mkdir()
    (repo / "state" / "plans.jsonl").write_text("{}\n")
    assert data_home() == (repo, True)  # legacy data, not migrated yet
    (user / ".diamond-hands").mkdir(parents=True)
    assert data_home() == (user / ".diamond-hands", False)
    explicit = tmp_path / "x" / "config.yaml"
    explicit.parent.mkdir()
    explicit.write_text("timezone: America/Toronto\n")
    assert load_config(explicit).state_dir == (tmp_path / "x" / "state").resolve()


def test_legacy_hint(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "repo"
    (repo / "state").mkdir(parents=True)
    (repo / "state" / "plans.jsonl").write_text("")
    monkeypatch.setattr(config, "ROOT", repo)
    monkeypatch.setattr(config, "DEFAULT_HOME", tmp_path / "none" / ".diamond-hands")
    monkeypatch.delenv("DH_HOME")
    assert main(["plan", "show"]) == 0
    assert "Run `dh migrate-home`" in capsys.readouterr().err


def make_legacy(repo):
    (repo / "state" / "sentiment").mkdir(parents=True)
    (repo / "logs").mkdir()
    (repo / "config.yaml").write_text("timezone: America/St_Johns\n")
    (repo / "state" / "plans.jsonl").write_text('{"id": "pe-1", "type": "plan"}\n')
    (repo / "state" / "ledger.jsonl").write_text('{"id": "pl-1", "type": "start"}\n')
    (repo / "logs" / "alerts.log").write_text("--- one alert\n")


def test_migrate_copies_verifies_and_keeps_originals(tmp_path):
    repo, dest = tmp_path / "repo", tmp_path / "dh-home"
    make_legacy(repo)
    before = {p: p.read_bytes() for p in repo.rglob("*") if p.is_file()}
    m = home.migrate(repo, dest)
    assert m.copied and m.verified and len(m.files) == 4
    for p, data in before.items():
        assert p.read_bytes() == data  # originals untouched
        assert home.sha256(dest / p.relative_to(repo)) == home.sha256(p)
    assert (repo / "state" / "MIGRATED").exists() and not (dest / "state" / "MIGRATED").exists()


def test_migrate_refuses_a_non_empty_destination(tmp_path):
    repo, dest = tmp_path / "repo", tmp_path / "dh-home"
    make_legacy(repo)
    (dest / "state").mkdir(parents=True)
    (dest / "state" / "plans.jsonl").write_text("mine\n")
    m = home.migrate(repo, dest)
    assert not m.copied and m.message.startswith("Refusing")
    assert (dest / "state" / "plans.jsonl").read_text() == "mine\n"


def test_migrate_dry_run_copies_nothing(tmp_path):
    repo, dest = tmp_path / "repo", tmp_path / "dh-home"
    make_legacy(repo)
    m = home.migrate(repo, dest, dry_run=True)
    assert not m.copied and "would copy 4 file(s)" in m.message and not dest.exists()


def test_cli_migrate_home(tmp_path, monkeypatch, capsys):
    repo, dest = tmp_path / "repo", tmp_path / "dh-home"
    make_legacy(repo)
    monkeypatch.setattr(cli, "ROOT", repo)
    monkeypatch.setenv("DH_HOME", str(dest))
    assert main(["migrate-home"]) == 0
    assert "SHA-256 checksums match" in capsys.readouterr().out
    assert (dest / "state" / "plans.jsonl").read_text() == '{"id": "pe-1", "type": "plan"}\n'
