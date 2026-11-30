"""Record the replay fixtures: run tests/replay_scenario.py's commands with DH_RECORD set and the clock pinned.

    uv run python scripts/record_replay.py [DATE ...]

Responses are saved as returned (never edited). Endpoints answer with what they hold today, so a date that's
already past gets today's quote snapshots, while daily bars and calendars are requested for the pinned dates.
"""

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))

import replay_scenario as rs  # noqa: E402

from diamond_hands.cli import main  # noqa: E402
from diamond_hands.data import http  # noqa: E402


def record(day: str) -> None:
    out = rs.FIXTURES / day
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        os.environ.pop("DH_RECORD", None)
        cfg = rs.make_home(Path(tmp))
        os.environ["DH_RECORD"] = str(out)
        http.RETRIES = 0  # don't wait out rate limits while recording; transient failures aren't saved anyway
        for argv in rs.COMMANDS[day]:
            print(f"== {day}: dh {' '.join(argv)}", file=sys.stderr)
            main(["--config", str(cfg), "--now", rs.DATES[day]] + argv)
        os.environ.pop("DH_RECORD", None)


if __name__ == "__main__":
    for d in sys.argv[1:] or list(rs.DATES):
        record(d)
