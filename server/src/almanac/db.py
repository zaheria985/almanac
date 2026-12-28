"""SQLAlchemy engine and connections (SQLite in WAL mode, one writer at a time).

Writers take SQLite's write lock at the start of the transaction (``BEGIN IMMEDIATE``): the
collector, the importer and the forecast archiver are the only writers. Reads (the API) use
plain deferred transactions and never take the lock.
"""

import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from threading import Lock
from typing import Any

from sqlalchemy import create_engine, event, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import Connection, Engine

from .config import get_settings
from .models import collector_state

BUSY_TIMEOUT_SECONDS = 15
WRITE_OPTION = "almanac_write"


def make_engine(url: str | None = None) -> Engine:
    engine = create_engine(
        url or get_settings().sqlalchemy_url,
        connect_args={"check_same_thread": False, "timeout": BUSY_TIMEOUT_SECONDS},
    )

    @event.listens_for(engine, "connect")
    def _pragma(dbapi_connection: Any, _record: Any) -> None:
        dbapi_connection.isolation_level = None  # pysqlite must not guess when to BEGIN
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_SECONDS * 1000}")
        cursor.close()

    @event.listens_for(engine, "begin")
    def _begin(conn: Connection) -> None:
        write = conn.get_execution_options().get(WRITE_OPTION, False)
        conn.exec_driver_sql("BEGIN IMMEDIATE" if write else "BEGIN")

    return engine


_engine: Engine | None = None
_engine_lock = Lock()


def get_engine() -> Engine:
    global _engine
    # One engine, also when the first requests come together: two would both switch a new database
    # to WAL, and SQLite does not wait for that ("database is locked" at once).
    with _engine_lock:
        if _engine is None:
            get_settings().data_dir.mkdir(parents=True, exist_ok=True)
            _engine = make_engine()
        return _engine


def set_engine(engine: Engine | None) -> None:
    """Point the app at another engine (tests); None goes back to the configured one."""
    global _engine
    _engine = engine


@contextmanager
def write_conn() -> Iterator[Connection]:
    """A write transaction: takes the lock up front, commits at the end, rolls back on error."""
    with get_engine().connect() as conn:
        conn = conn.execution_options(**{WRITE_OPTION: True})
        with conn.begin():
            yield conn


@contextmanager
def read_conn() -> Iterator[Connection]:
    with get_engine().connect() as conn, conn.begin():
        yield conn


def get_state(conn: Connection, key: str) -> Any:
    row = conn.execute(select(collector_state.c.value).where(collector_state.c.key == key)).first()
    return None if row is None else json.loads(row[0])


def set_state(conn: Connection, key: str, value: Any) -> None:
    stmt = sqlite_insert(collector_state).values(
        key=key, value=json.dumps(value), updated_ts=int(time.time())
    )
    conn.execute(
        stmt.on_conflict_do_update(
            index_elements=["key"],
            set_={"value": stmt.excluded.value, "updated_ts": stmt.excluded.updated_ts},
        )
    )
