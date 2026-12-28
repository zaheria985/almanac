"""Put a backup of the database back: the file part of the restore steps in docs/operations.md.

    python scripts/restore.py /backups/almanac-YYYYmmdd-HHMMSS.db.gz

It also takes a plain copy (``almanac.db.before-upgrade-...``, made by the app before a database
change). Stop the app and the backup service first. The command changes nothing and says why when:

- something still has the database open;
- the backup cannot be unpacked, fails SQLite's integrity check or holds no readings.

Otherwise it moves the current files aside (``almanac.db.before-restore-<time>``, with its
``-wal``, ``-shm`` and ``-journal``, so nothing is lost and no leftover is applied to the restored
file) and puts the backup in their place, owned by the owner of the data folder. Needs only
Python 3 on Linux. Environment: DATA_DIR (default /data).
"""

import fcntl
import gzip
import os
import shutil
import sqlite3
import sys
import zlib
from contextlib import closing
from datetime import datetime
from pathlib import Path

DB_NAME = "almanac.db"
# SQLite's lock bytes (os_unix.c): in WAL mode every open connection holds a shared lock here.
LOCK_START, LOCK_LENGTH = 0x40000000, 512


class Refused(Exception):
    """Nothing was changed; the text says why."""


def _lock(db: Path) -> int | None:
    """Take the database's lock, or refuse. Asked of the system, not of SQLite: that also works
    on a damaged file, and SQLite would first replay the leftovers into it."""
    if not db.exists():
        return None
    fd = os.open(db, os.O_RDWR)
    try:
        fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB, LOCK_LENGTH, LOCK_START)
    except OSError as exc:
        os.close(fd)
        raise Refused(f"{db} is still open: stop the app and the backup service first") from exc
    return fd


def _check(db: Path) -> tuple[int, int]:
    """Number of readings and the time of the last one."""
    with closing(sqlite3.connect(db)) as conn:
        ok = conn.execute("pragma integrity_check").fetchone()[0]
        if ok != "ok":
            raise Refused(f"the backup is damaged: {ok}")
        count, last = conn.execute("select count(*), max(ts) from raw_reading").fetchone()
    if not count:
        raise Refused("the backup holds no readings: pick another one")
    return count, last


def restore(backup: Path, data_dir: Path) -> None:
    db = data_dir / DB_NAME
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    new = data_dir / f"{DB_NAME}.restoring"
    fd = _lock(db)
    try:
        try:
            opener = gzip.open if backup.suffix == ".gz" else open
            with opener(backup, "rb") as f_in, new.open("wb") as f_out:
                shutil.copyfileobj(f_in, f_out)
                f_out.flush()
                os.fsync(f_out.fileno())
            count, last = _check(new)
        except (OSError, EOFError, zlib.error, sqlite3.Error) as exc:
            raise Refused(f"cannot use {backup}: {exc}") from exc
        owner = data_dir.stat()  # the app writes in this folder, so it is the app's user
        if os.geteuid() == 0:
            os.chown(new, owner.st_uid, owner.st_gid)
        new.chmod(0o644)
        kept = data_dir / f"{DB_NAME}.before-restore-{stamp}"
        for end in ("-wal", "-shm", "-journal", ""):
            old = data_dir / (DB_NAME + end)
            if old.exists():
                old.rename(kept.with_name(kept.name + end))
        new.rename(db)
    finally:
        new.unlink(missing_ok=True)
        if fd is not None:
            os.close(fd)
    print(f"restored {backup.name}: {count} readings, the last at {datetime.fromtimestamp(last)}")
    if fd is not None:
        print(f"the database from before is kept as {kept}")


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: restore.py BACKUP", file=sys.stderr)
        return 2
    try:
        restore(Path(argv[0]), Path(os.environ.get("DATA_DIR", "/data")))
    except Refused as exc:
        print(f"NOT restored, nothing changed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
