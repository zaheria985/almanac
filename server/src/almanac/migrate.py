"""Programmatic Alembic upgrade (the entrypoint and the tests).

Before a change to an existing database a checked copy of it is kept beside it
(``almanac.db.before-upgrade-from-<version>-<time>``, the last two), so that going back to the
version before is always possible; without room for it the upgrade does not start. While an
upgrade is not finished its copy is called ``almanac.db.upgrading-from-<version>``: a start after
a failed one uses that copy again and does not replace it with a copy of a half-changed file.
"""

import logging
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.engine import Connection, make_url

from .config import get_settings

log = logging.getLogger("almanac.migrate")

KEEP_COPIES = 2

_SERVER_DIR = Path(__file__).resolve().parent.parent.parent


def _alembic_config(url: str | None = None) -> Config:
    cfg = Config(str(_SERVER_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(_SERVER_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url or get_settings().sqlalchemy_url)
    return cfg


def new_columns(conn: Connection, table: str, names: tuple[str, ...]) -> list[str]:
    """The names that are not yet columns of the table (an upgrade cut off half way by a version
    without the transaction in migrations/env.py may have added some)."""
    there = {c["name"] for c in sa.inspect(conn).get_columns(table)}
    return [n for n in names if n not in there]


def _version(db: Path) -> str | None:
    """The schema version of an existing database; None when there is nothing to lose yet."""
    if not db.is_file():
        return None
    with closing(sqlite3.connect(db)) as conn:
        if not conn.execute(
            "select 1 from sqlite_master where name = 'alembic_version'"
        ).fetchone():
            return None
        row = conn.execute("select version_num from alembic_version").fetchone()
    return None if row is None else str(row[0])


def _readings(db: Path) -> tuple[int, int]:
    with closing(sqlite3.connect(db)) as conn:
        n, last = conn.execute("select count(*), coalesce(max(id), 0) from raw_reading").fetchone()
    return int(n), int(last)


def _finish(copy: Path, db: Path) -> None:
    version = copy.name.rpartition("-")[2]
    stamp = datetime.fromtimestamp(copy.stat().st_mtime).strftime("%Y%m%d-%H%M%S")
    copy.rename(db.with_name(f"{db.name}.before-upgrade-from-{version}-{stamp}"))
    kept = sorted(
        db.parent.glob(f"{db.name}.before-upgrade-from-*"), key=lambda p: p.name[-15:], reverse=True
    )
    for old in kept[KEEP_COPIES:]:
        old.unlink()


def _copy_before(db: Path, version: str) -> Path:
    for left in list(db.parent.glob(f"{db.name}.upgrading-from-*")):
        if _readings(left) == _readings(db):
            return left
        _finish(left, db)  # the version before ran on after a failed upgrade
    copy = db.with_name(f"{db.name}.upgrading-from-{version}")
    wal = db.with_name(f"{db.name}-wal")
    size = db.stat().st_size + (wal.stat().st_size if wal.exists() else 0)
    free = shutil.disk_usage(db.parent).free
    if free < 2 * size:  # the copy, and as much again for the change itself
        raise RuntimeError(
            f"upgrade not started, nothing changed: it needs {2 * size // 2**20 + 1} MB free in "
            f"{db.parent} for a copy of the database, there are {free // 2**20} MB"
        )
    part = db.with_name(f"{db.name}.copying")
    part.unlink(missing_ok=True)
    try:
        with closing(sqlite3.connect(db)) as src, closing(sqlite3.connect(part)) as dst:
            src.backup(dst)
            ok = dst.execute("pragma quick_check").fetchone()[0]
        if ok != "ok" or _readings(part) != _readings(db):
            raise RuntimeError(f"upgrade not started, nothing changed: the copy is not good ({ok})")
        part.rename(copy)
    finally:
        part.unlink(missing_ok=True)
    log.info("copied the database before the upgrade from %s", version)
    return copy


def upgrade_to_head(url: str | None = None) -> None:
    get_settings().data_dir.mkdir(parents=True, exist_ok=True)
    cfg = _alembic_config(url)
    script = ScriptDirectory.from_config(cfg)
    db = Path(make_url(url or get_settings().sqlalchemy_url).database or "")
    version = _version(db)
    known = {rev.revision for rev in script.walk_revisions()}
    copy = None
    if version is not None and version in known and version != script.get_current_head():
        copy = _copy_before(db, version)
    command.upgrade(cfg, "head")
    if copy is not None:
        _finish(copy, db)
