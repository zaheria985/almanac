"""Upgrades of an existing database: a copy first, all or nothing, and safe to start again."""

import shutil
import sqlite3
from collections import namedtuple
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from sqlalchemy import event
from sqlalchemy.engine import Engine

from almanac import migrate


@pytest.fixture
def old(tmp_path: Path) -> Path:
    """A database at version 0002 with one reading."""
    db = tmp_path / "old" / "almanac.db"
    db.parent.mkdir()
    command.upgrade(migrate._alembic_config(url(db)), "0002")
    sql(db, "insert into raw_reading (ts, payload, checked, flags) values (1, '{}', '{}', '{}')")
    return db


def url(db: Path) -> str:
    return f"sqlite:///{db}"


def sql(db: Path, text: str) -> list[Any]:
    with closing(sqlite3.connect(db)) as conn, conn:
        return conn.execute(text).fetchall()


def test_an_upgrade_cut_off_half_way_starts_again(old: Path) -> None:
    def cut(_c: Any, _cur: Any, statement: str, *_: Any) -> None:
        if "ADD COLUMN lightning_distance" in statement:
            raise KeyboardInterrupt

    event.listen(Engine, "before_cursor_execute", cut)
    try:
        for _ in range(2):  # the second failed start must not replace the copy
            with pytest.raises(KeyboardInterrupt):
                migrate.upgrade_to_head(url(old))
    finally:
        event.remove(Engine, "before_cursor_execute", cut)
    assert sql(old, "select version_num from alembic_version") == [("0004",)]
    assert "lightning_count" not in {r[1] for r in sql(old, "pragma table_info(archive)")}
    # and a database that the version before this one left half changed
    sql(old, "alter table archive add column lightning_count float")
    migrate.upgrade_to_head(url(old))
    assert sql(old, "select version_num from alembic_version") == [("0007",)]
    others = [p for p in old.parent.iterdir() if p != old]
    assert len(others) == 1 and ".before-upgrade-from-0002-" in others[0].name
    assert sql(others[0], "select version_num from alembic_version") == [("0002",)]
    assert sql(others[0], "select count(*) from raw_reading") == [(1,)]


def test_only_two_copies_are_kept_and_none_without_a_change(old: Path) -> None:
    for day in (1, 2):
        shutil.copy(old, f"{old}.before-upgrade-from-0001-2026010{day}-000000")
    migrate.upgrade_to_head(url(old))
    left = sorted(p.name for p in old.parent.glob("*.before-upgrade-from-*"))
    assert len(left) == 2 and "20260102" in left[0] and "from-0002" in left[1]
    migrate.upgrade_to_head(url(old))
    assert sorted(p.name for p in old.parent.glob("*.before-upgrade-from-*")) == left


def test_no_room_for_the_copy_means_no_change(old: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: usage(10**9, 10**9 - 1000, 1000))
    with pytest.raises(RuntimeError, match="nothing changed"):
        migrate.upgrade_to_head(url(old))
    assert sql(old, "select version_num from alembic_version") == [("0002",)]
    assert [p.name for p in old.parent.iterdir()] == ["almanac.db"]
