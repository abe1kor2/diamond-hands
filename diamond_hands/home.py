"""`dh migrate-home`: copy config.yaml, state/ and logs/ out of the repo folder into DH_HOME.

It copies and verifies (file count and SHA-256 of every file), then writes a MIGRATED note in the old
state/. It never deletes or edits the originals, and refuses a destination that already holds files.
"""

from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass
from pathlib import Path

from .timeutil import iso, now_utc

PARTS = ("config.yaml", "state", "logs")
NOTE = "MIGRATED"


def _files(root: Path) -> list[Path]:
    out = []
    for part in PARTS:
        p = root / part
        if p.is_file():
            out.append(p)
        elif p.is_dir():
            out += sorted(f for f in p.rglob("*") if f.is_file() and f.name != NOTE)
    return out


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class Migration:
    source: Path
    dest: Path
    files: list[Path]  # relative to source
    copied: bool
    verified: bool
    message: str


def migrate(source: Path, dest: Path, dry_run: bool = False) -> Migration:
    source, dest = source.resolve(), dest.expanduser().resolve()
    files = [f.relative_to(source) for f in _files(source)]
    if source == dest:
        return Migration(source, dest, files, False, False, f"Source and destination are the same folder ({dest}); nothing to do.")
    if not files:
        return Migration(source, dest, files, False, False, f"Nothing to migrate: no config.yaml, state/ or logs/ files in {source}.")
    if dest.exists() and any(p.is_file() for p in dest.rglob("*")):
        return Migration(source, dest, files, False, False, f"Refusing: {dest} already holds files. Move them aside or set DH_HOME to an empty folder.")
    if dry_run:
        return Migration(source, dest, files, False, False, f"Dry run: would copy {len(files)} file(s) from {source} to {dest}.")
    for rel in files:
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / rel, target)
    copied = [f for f in files if (dest / f).is_file()]
    mismatched = [f for f in files if not (dest / f).is_file() or sha256(source / f) != sha256(dest / f)]
    ok = len(copied) == len(files) and not mismatched
    if not ok:
        bad = ", ".join(str(f) for f in mismatched[:5])
        return Migration(source, dest, files, True, False, f"Copied, but verification failed for: {bad}. The originals are untouched; keep using {source}.")
    note_dir = source / "state"
    note_dir.mkdir(exist_ok=True)
    (note_dir / NOTE).write_text(
        f"Copied to {dest} on {iso(now_utc())} by `dh migrate-home` ({len(files)} files, SHA-256 verified).\n"
        "These originals were left in place. dh now reads and writes the new folder.\n",
        encoding="utf-8",
    )
    return Migration(source, dest, files, True, True, f"Copied {len(files)} file(s) to {dest}; file count and SHA-256 checksums match. Originals left in place; a MIGRATED note was added to {note_dir}.")
