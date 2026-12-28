"""The backup and restore scripts, on made-up databases."""

import gzip
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from scripts import backup

SCRIPTS = Path(__file__).parents[1] / "scripts"
linux_only = pytest.mark.skipif(sys.platform == "win32", reason="restore.py runs in the image")


def make_db(folder: Path, readings: int) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    db = folder / "almanac.db"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("pragma journal_mode=wal")
        conn.execute("create table if not exists raw_reading (id integer primary key, ts integer)")
        conn.executemany(
            "insert into raw_reading (ts) values (?)",
            [(1_800_000_000 + i,) for i in range(readings)],
        )
    return db


def count(db: Path) -> int:
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("pragma integrity_check").fetchone()[0] == "ok"
        return int(conn.execute("select count(*) from raw_reading").fetchone()[0])


def run_restore(saved: Path, data: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "restore.py"), str(saved)],
        env={**os.environ, "DATA_DIR": str(data)},
        capture_output=True,
        text=True,
    )


@linux_only
def test_restore_after_a_crash_keeps_the_old_files_and_ignores_the_leftovers(
    tmp_path: Path,
) -> None:
    live, data, backups = tmp_path / "live", tmp_path / "app", tmp_path / "backups"
    db = make_db(live, 3000)
    assert backup.run_once(live, backups, 14)
    saved = next(backups.glob("almanac-*.db.gz"))
    data.mkdir()
    with closing(sqlite3.connect(db)) as conn:  # killed with 500 readings still in the -wal
        conn.executemany("insert into raw_reading (ts) values (?)", [(i,) for i in range(500)])
        conn.commit()
        for end in ("", "-wal", "-shm"):
            shutil.copy(f"{db}{end}", data)
    done = run_restore(saved, data)
    assert done.returncode == 0, done.stderr
    assert count(data / "almanac.db") == 3000
    kept = next(p for p in data.glob("*.before-restore-*") if p.name[-4:] not in ("-wal", "-shm"))
    assert count(kept) == 3500  # the readings since the backup are still there


@linux_only
def test_restore_refuses_an_open_database_and_a_bad_backup(tmp_path: Path) -> None:
    data = tmp_path / "app"
    db = make_db(data, 10)
    good, cut, empty = (tmp_path / f"{n}.db.gz" for n in ("good", "cut", "empty"))
    good.write_bytes(gzip.compress(make_db(tmp_path / "a", 5).read_bytes()))
    cut.write_bytes(good.read_bytes()[:200])
    empty.write_bytes(gzip.compress(make_db(tmp_path / "b", 0).read_bytes()))
    with closing(sqlite3.connect(db)) as app:
        app.execute("select count(*) from raw_reading").fetchone()  # open and idle, as the app is
        busy = run_restore(good, data)
    assert busy.returncode == 1 and "still open" in busy.stderr
    assert run_restore(cut, data).returncode == run_restore(empty, data).returncode == 1
    assert count(db) == 10 and [p.name for p in data.iterdir()] == ["almanac.db"]


def test_an_emptied_database_is_refused_and_good_backups_stay(tmp_path: Path) -> None:
    data, backups = tmp_path / "app", tmp_path / "backups"
    db = make_db(data, 100)
    assert backup.run_once(data, backups, 14)
    good = json.loads((data / "backup-status.json").read_text())
    assert good["error"] is None and good["readings"] == 100
    assert good["size_bytes"] == (backups / good["file"]).stat().st_size
    for left in (0, 50):  # emptied, then a new record that has only just begun
        db.unlink()
        make_db(data, left)
        if left:  # also without the status file: the last backup itself is counted
            (data / "backup-status.json").unlink()
        assert not backup.run_once(data, backups, 14)
        assert "refused" in json.loads((data / "backup-status.json").read_text())["error"]
        assert [p.name for p in backups.glob("*.gz")] == [good["file"]]
    assert "refused" in (backups / "last-error.log").read_text()
    assert backup.run_once(data, backups, 14, accept_fewer=True)
    assert json.loads((data / "backup-status.json").read_text())["readings"] == 50


def test_restarts_cannot_push_out_good_nights(tmp_path: Path) -> None:
    nights = [f"almanac-202012{d:02d}-033000.db.gz" for d in range(1, 21)]
    restarts = [f"almanac-20201220-12{m:02d}00.db.gz" for m in range(14)]
    for name in nights + restarts:
        (tmp_path / name).write_bytes(b"x" * (99 if name in nights else 9))
    todays_rule = set(sorted(nights + restarts)[-14:])
    backup.prune(tmp_path, 14)
    left = {p.name for p in tmp_path.glob("*.gz")}
    assert left >= todays_rule  # never less than the rule before
    assert left == todays_rule | set(nights[-14:])


def test_leftovers_of_a_killed_run_are_removed_at_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    left, other = tmp_path / "tmpabc123", tmp_path / "tmpmine"
    for folder, name in ((left, "almanac.db"), (other, "notes.txt")):
        folder.mkdir()
        (folder / name).write_text("x")
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path))

    def stop(*_: object) -> None:
        raise SystemExit(0)

    monkeypatch.setattr(backup, "_run", stop)
    monkeypatch.setattr(backup.signal, "signal", lambda *_: None)
    with pytest.raises(SystemExit):
        backup.main([])
    assert not left.exists() and other.exists()
