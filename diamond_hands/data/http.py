"""Shared HTTP session with retries. Failures become DataError, never guesses.

Record and replay (both inside `get()`, the only HTTP path):
  DH_RECORD=<dir>             save each response (body + status) to <dir>, keyed by URL and sorted params
  DH_REPLAY=<dir> / --replay  serve only from <dir>; a request that isn't there raises DataError, never a network call
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import requests

# Generic browser user agent; some public endpoints reject library defaults.
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
RETRY_STATUS = {429, 500, 502, 503, 504}
RETRIES = 2  # extra attempts after a retryable failure
# Session tokens that change on every run; left out of the replay key.
VOLATILE_PARAMS = {"crumb"}
GZIP_OVER = 64 * 1024  # bytes; larger recordings are saved as .json.gz
HOST_LABELS = {
    "api.nasdaq.com": "nasdaq",
    "query1.finance.yahoo.com": "yahoo",
    "query2.finance.yahoo.com": "yahoo",
    "feeds.finance.yahoo.com": "yahoo-rss",
    "www.bankofcanada.ca": "boc",
    "www.federalreserve.gov": "fed",
    "data.sec.gov": "sec",
    "www.sec.gov": "sec",
    "en.wikipedia.org": "wikipedia",
}
_SKIP_SEGMENTS = {"api", "v1", "v8", "v10", "finance", "valet", "observations", "json", "rss", "2.0", "files"}


class DataError(Exception):
    def __init__(self, source: str, detail: str):
        super().__init__(f"no data from {source}: {detail}")
        self.source = source
        self.detail = detail


_session: requests.Session | None = None
_replay_dir: Path | None = None
_record_dir: Path | None = None


def configure(replay: str | Path | None = None, record: str | Path | None = None) -> None:
    """Set (or clear) the replay and record folders for this run."""
    global _replay_dir, _record_dir
    _replay_dir = Path(replay) if replay else None
    _record_dir = Path(record) if record else None


def replaying() -> Path | None:
    return _replay_dir


def session() -> requests.Session:
    global _session
    if _session is None:
        _session = requests.Session()
        _session.headers["User-Agent"] = USER_AGENT
    return _session


def prime(url: str) -> None:
    """Visit a page only for its cookies (a failure is fine). Skipped when replaying."""
    if _replay_dir is not None:
        return
    try:
        session().get(url, timeout=10)
    except requests.RequestException:
        pass


def request_key(url: str, params: dict | None) -> str:
    """Stable hash of the URL plus its sorted params (session tokens left out)."""
    items = sorted((str(k), str(v)) for k, v in (params or {}).items() if k not in VOLATILE_PARAMS)
    canon = url + ("?" + urlencode(items) if items else "")
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16]


def request_label(url: str) -> str:
    """Readable file-name prefix, e.g. nasdaq-quote-NVDA-info."""
    parts = urlsplit(url)
    host = parts.hostname or "web"
    segs = [s for s in parts.path.split("/") if s and s.lower() not in _SKIP_SEGMENTS]
    label = "-".join([HOST_LABELS.get(host, host.split(".")[-2] if "." in host else host)] + segs)
    return re.sub(r"[^A-Za-z0-9.\-]+", "_", label).strip("_.-")[:90]


def _replay_file(key: str) -> Path | None:
    assert _replay_dir is not None
    for suffix in (".json", ".json.gz"):
        hits = sorted(_replay_dir.glob(f"*-{key}{suffix}"))
        if hits:
            return hits[0]
    return None


def _from_replay(url: str, source: str, params: dict | None) -> requests.Response:
    path = _replay_file(request_key(url, params))
    if path is None:
        raise DataError(source, "not in replay data")
    raw = path.read_bytes()
    rec = json.loads(gzip.decompress(raw) if path.suffix == ".gz" else raw)
    r = requests.Response()
    r.status_code = int(rec["status"])
    r._content = rec["body"].encode("utf-8")
    r.encoding = "utf-8"
    r.url = rec.get("url", url)
    if rec.get("content_type"):
        r.headers["Content-Type"] = rec["content_type"]
    return r


def _record(url: str, params: dict | None, r: requests.Response) -> None:
    assert _record_dir is not None
    _record_dir.mkdir(parents=True, exist_ok=True)
    rec = {
        "url": url,
        "params": {k: v for k, v in (params or {}).items() if k not in VOLATILE_PARAMS},
        "status": r.status_code,
        "content_type": r.headers.get("Content-Type"),
        "body": r.text,
    }
    data = json.dumps(rec, ensure_ascii=False).encode("utf-8")
    name = f"{request_label(url)}-{request_key(url, params)}.json"
    if len(data) > GZIP_OVER:
        (_record_dir / (name + ".gz")).write_bytes(gzip.compress(data, mtime=0))
    else:
        (_record_dir / name).write_bytes(data)


def get(url: str, source: str, params: dict | None = None, headers: dict | None = None, timeout: float = 15, retries: int | None = None) -> requests.Response:
    retries = RETRIES if retries is None else retries
    if _replay_dir is not None:
        r = _from_replay(url, source, params)
        if r.status_code != 200:
            raise DataError(source, f"HTTP {r.status_code}")
        return r
    last = "unknown error"
    for attempt in range(retries + 1):
        try:
            r = session().get(url, params=params, headers=headers, timeout=timeout)
        except requests.RequestException as e:
            last = type(e).__name__
        else:
            if _record_dir is not None and r.status_code not in RETRY_STATUS:
                _record(url, params, r)  # rate limits and server errors are transient; they're not saved
            if r.status_code == 200:
                return r
            last = f"HTTP {r.status_code}"
            if r.status_code not in RETRY_STATUS:
                break
        if attempt < retries:
            time.sleep(1.5 * (attempt + 1))
    raise DataError(source, last)


def configure_from_env() -> None:
    configure(os.environ.get("DH_REPLAY") or None, os.environ.get("DH_RECORD") or None)
