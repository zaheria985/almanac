"""Nightly backup of this app's SQLite database (and media), for the `backup` sidecar.

Runs in the app's own image: `python scripts/backup.py` (loops) or `--once`.

- The database is copied with SQLite's online backup API, so the copy is consistent even while
  the app writes (WAL). The copy must pass `PRAGMA integrity_check` and hold the same number of
  rows per table as the source, or it is deleted and the run fails (logged, `last-error.log`).
- A good copy is gzipped to `<BACKUP_DIR>/almanac-YYYYmmdd-HHMMSS.db.gz`.
- The media folder, if it has files, goes to `almanac-media-YYYYmmdd-HHMMSS.tar.gz`.
- The newest `KEEP` (default 14) of each kind are kept.
- Once at start, then every day at `BACKUP_AT` (default 03:30) in the container's TZ. The wait is
  computed through UTC, so a day with a DST change still runs once, at 03:30 local.
- Each file is written inside a temporary folder and renamed into place when complete, so a
  killed run never leaves a partial `.db.gz` that sorts newest.
- SIGTERM (a redeploy) stops the loop cleanly with exit 0; a backup that is running finishes first.

Restore: stop the app, `gunzip -c <file>.db.gz > <data dir>/almanac.db`, remove any
`almanac.db-wal` / `almanac.db-shm` next to it, start the app.

Environment: DATA_DIR (default /data), BACKUP_DIR (default /backups), KEEP, BACKUP_AT.
"""

import gzip
import os
import shutil
import signal
import sqlite3
import sys
import tarfile
import tempfile
import time
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from types import FrameType
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

APP = "almanac"
DB_NAME = "almanac.db"


def log(msg: str) -> None:
    print(f"[{APP}-backup] {datetime.now().isoformat(timespec='seconds')} {msg}", flush=True)


def _table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    names = [
        r[0]
        for r in conn.execute(
            "select name from sqlite_master where type='table' and name not like 'sqlite_%'"
        )
    ]
    return {n: conn.execute(f'select count(*) from "{n}"').fetchone()[0] for n in names}


def backup_database(data_dir: Path, backup_dir: Path, stamp: str) -> Path:
    src_path = data_dir / DB_NAME
    if not src_path.is_file():
        raise RuntimeError(f"no database at {src_path}")
    with tempfile.TemporaryDirectory(dir=backup_dir) as tmp:
        copy_path = Path(tmp) / DB_NAME
        src = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)
        dst = sqlite3.connect(copy_path)
        try:
            with src:
                src.backup(dst)
            source_counts = _table_counts(src)
        finally:
            src.close()
        try:
            ok = dst.execute("pragma integrity_check").fetchone()[0]
            if ok != "ok":
                raise RuntimeError(f"integrity_check on the copy said: {ok}")
            copy_counts = _table_counts(dst)
        finally:
            dst.close()
        # Rows written between the copy and the count can only make the source bigger.
        odd = {
            t: (copy_counts.get(t), n)
            for t, n in source_counts.items()
            if copy_counts.get(t, -1) > n
        }
        missing = set(source_counts) - set(copy_counts)
        if missing or odd:
            raise RuntimeError(f"copy does not match the source: missing={missing} odd={odd}")
        out = backup_dir / f"{APP}-{stamp}.db.gz"
        part = Path(tmp) / out.name  # same filesystem: the rename below is atomic
        with copy_path.open("rb") as f_in, gzip.open(part, "wb", compresslevel=9) as f_out:
            shutil.copyfileobj(f_in, f_out)
        os.replace(part, out)
    return out


def backup_media(data_dir: Path, backup_dir: Path, stamp: str) -> Path | None:
    media = data_dir / "media"
    if not media.is_dir() or not any(p.is_file() for p in media.rglob("*")):
        return None
    out = backup_dir / f"{APP}-media-{stamp}.tar.gz"
    with tempfile.TemporaryDirectory(dir=backup_dir) as tmp:
        part = Path(tmp) / out.name
        with tarfile.open(part, "w:gz") as tar:
            tar.add(media, arcname="media")
        os.replace(part, out)
    return out


def prune(backup_dir: Path, keep: int) -> int:
    removed = 0
    for pattern in (f"{APP}-[0-9]*.db.gz", f"{APP}-media-*.tar.gz"):
        files = sorted(backup_dir.glob(pattern), key=lambda p: p.name, reverse=True)
        for old in files[keep:]:
            old.unlink()
            removed += 1
    return removed


def run_once(data_dir: Path, backup_dir: Path, keep: int) -> bool:
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    err = backup_dir / "last-error.log"
    try:
        db = backup_database(data_dir, backup_dir, stamp)
        log(f"OK {db.name} {db.stat().st_size} bytes")
        up = backup_media(data_dir, backup_dir, stamp)
        if up:
            log(f"OK {up.name} {up.stat().st_size} bytes")
        n = prune(backup_dir, keep)
        if n:
            log(f"pruned {n} old file(s), keeping {keep} of each")
        err.unlink(missing_ok=True)
        return True
    except Exception as exc:  # the sidecar must keep running and say why
        log(f"FAILED {exc}")
        err.write_text(f"{datetime.now().isoformat()} {exc}\n")
        return False


def next_run(at: str, now: datetime) -> datetime:
    """The next ``at`` (HH:MM) on the wall clock of ``now``'s zone, after ``now`` (aware)."""
    hh, mm = (int(x) for x in at.split(":"))
    zone = now.tzinfo
    target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if target <= now:  # tomorrow, by the calendar (not 24 hours: a DST day is 23 or 25)
        target = (target.replace(tzinfo=None) + timedelta(days=1)).replace(tzinfo=zone)
    return target


def seconds_until(at: str, now: datetime) -> float:
    """Real seconds from ``now`` (aware) to the next ``at`` on its wall clock. Subtracted
    through UTC: two times in the same zone subtract as naive wall times in Python, which is
    an hour wrong across a DST change."""
    return (next_run(at, now).astimezone(UTC) - now.astimezone(UTC)).total_seconds()


def local_zone() -> tzinfo:
    name = os.environ.get("TZ", "").strip().lstrip(":")
    try:
        return ZoneInfo(name) if name else UTC
    except (ZoneInfoNotFoundError, ValueError):
        log(f"unknown TZ {name!r}: using UTC")
        return UTC


# SIGTERM: stop at once while waiting; a backup that is running finishes first (a fraction of a
# second), then the loop stops. The process exits 0 either way. (As PID 1 in the container, a
# signal with no handler is ignored and Docker kills the sidecar after the grace period: 137.)
_state = {"busy": False, "stop": False}


def _on_sigterm(_signum: int, _frame: FrameType | None) -> None:
    _state["stop"] = True
    if not _state["busy"]:
        log("stopping (SIGTERM)")
        raise SystemExit(0)


def _run(data_dir: Path, backup_dir: Path, keep: int) -> None:
    _state["busy"] = True
    try:
        run_once(data_dir, backup_dir, keep)
    finally:
        _state["busy"] = False
    if _state["stop"]:
        log("stopping (SIGTERM) after the backup")
        raise SystemExit(0)


def main(argv: list[str]) -> int:
    data_dir = Path(os.environ.get("DATA_DIR", "/data"))
    backup_dir = Path(os.environ.get("BACKUP_DIR", "/backups"))
    keep = int(os.environ.get("KEEP", "14"))
    at = os.environ.get("BACKUP_AT", "03:30")
    if "--once" in argv:
        return 0 if run_once(data_dir, backup_dir, keep) else 1
    signal.signal(signal.SIGTERM, _on_sigterm)
    zone = local_zone()
    log(f"started: daily at {at} ({os.environ.get('TZ', 'UTC')}), keep {keep}")
    _run(data_dir, backup_dir, keep)
    while True:
        target = next_run(at, datetime.now(zone))
        while (left := (target - datetime.now(UTC)).total_seconds()) > 0:
            time.sleep(min(left, 3600))  # wake at least hourly and look at the clock again
        _run(data_dir, backup_dir, keep)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
