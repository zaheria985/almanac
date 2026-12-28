"""Taking false readings out of the record by hand (``almanac.cli readings``), and back in.

Only the checked layer changes: the gateway's own answer in raw_reading.payload is never touched.
What was blanked is kept in collector_state ("blanked:<time>") with every value it had, so an
undo puts back exactly what was there. The 5-minute rows, the daily rows (and so the records,
which are worked out from them) and the night score are then made again for the time touched.
"""

import json
import time
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.engine import Connection

from . import predict
from .archive import INTERVAL, _first_ts_from, aggregate, local_day, rebuild_daily, upsert_archive
from .config import Settings
from .db import get_state, set_state
from .fields import ARCHIVE_VALUES, CATCHUP, FIELDS, SUMMED
from .models import archive, collector_state, daily_summary, night_score, raw_reading
from .store import _derived

PREFIX = "blanked:"
MAX_SPAN = 7 * 86400  # seconds in one go: the app waits for the database meanwhile
DERIVED = ("dewpoint", "wind_chill", "heat_index", "feels_like")  # worked out again, not chosen
INPUTS = ("out_temp", "out_humidity", "wind_speed")  # ... from these
# The gateway's own figures made from the same false reading go with it.
COMPANIONS = {
    "out_temp": ("gw_feels_like", "gw_dewpoint", "gw_wind_chill", "vpd", "wbgt"),
    "out_humidity": ("gw_feels_like", "gw_dewpoint", "vpd", "wbgt"),
    "wind_speed": ("gw_feels_like", "gw_wind_chill"),
    "wind_gust": ("day_max_gust",),
    "globe_temp": ("wbgt",),
    "pressure_abs": ("pressure_rel",),
    "rain": ("rain_catchup",),
    "bucket_rain": ("bucket_rain_catchup",),
}
CHOICES = tuple(n for n in FIELDS if n not in DERIVED)
# Without a choice: everything the pages draw, except rain (real rain would be lost with it).
DEFAULT = tuple(n for n in ARCHIVE_VALUES if n not in DERIVED and n not in SUMMED)


def _rows(conn: Connection, start: int, end: int) -> list[Any]:
    return list(
        conn.execute(
            select(raw_reading.c.id, raw_reading.c.ts, raw_reading.c.checked, raw_reading.c.flags)
            .where(raw_reading.c.ts >= start, raw_reading.c.ts <= end)
            .order_by(raw_reading.c.ts)
        ).all()
    )


def _write(conn: Connection, row_id: int, values: dict[str, Any], flags: dict[str, Any]) -> None:
    conn.execute(
        raw_reading.update()
        .where(raw_reading.c.id == row_id)
        .values(
            checked=json.dumps(values, separators=(",", ":")),
            flags=json.dumps(flags, separators=(",", ":")),
        )
    )


def _figures(conn: Connection, days: Sequence[str], start: int, end: int) -> dict[str, Any]:
    """The day and night figures that a change can move, for the before and after."""
    out: dict[str, Any] = {}
    for r in conn.execute(
        select(daily_summary)
        .where(daily_summary.c.day.in_(days))
        .order_by(daily_summary.c.day, daily_summary.c.obs)
    ).mappings():
        name = f"{r['day']} {r['obs']}"
        if r["obs"] in (*SUMMED, *CATCHUP):
            out[f"{name} total"] = r["sum"]
        else:
            out[f"{name} lowest"], out[f"{name} highest"] = r["min"], r["max"]
    for r in conn.execute(_nights(start, end)).mappings():
        for key, label in (("actual_low", "measured low"), ("actual_feels", "coldest feels-like")):
            out[f"night of {r['evening']} {label}"] = r[key]
    return out


def _nights(start: int, end: int) -> Any:
    return select(night_score).where(
        night_score.c.window_start <= end,
        night_score.c.window_end > start,
        night_score.c.scored_ts.is_not(None),
    )


def rebuild(conn: Connection, settings: Settings, start: int, end: int, now: int) -> list[str]:
    """Make the 5-minute rows, daily rows and night scores of a time again from the readings.
    Rows not written yet are left to the collector, imported hours are not touched."""
    cap = int(settings.poll_interval * 2.5)  # as in build_archive
    built = conn.execute(
        select(archive.c.ts)
        .where(archive.c.ts > start - INTERVAL, archive.c.ts <= end, archive.c.source == "station")
        .order_by(archive.c.ts)
    ).scalars()
    for ts in list(built):
        readings = [(int(r.ts), json.loads(r.checked)) for r in _rows(conn, ts, ts + INTERVAL - 1)]
        values = aggregate(
            readings, _first_ts_from(conn, ts + INTERVAL), settings.poll_interval, cap
        )
        upsert_archive(conn, {"ts": ts, "interval_s": INTERVAL, "source": "station", **values})
    days = sorted({local_day(r.ts, settings.zone) for r in _rows(conn, start, end)})
    for day in days:
        rebuild_daily(conn, day, settings.zone)
    evenings = [r.evening for r in conn.execute(_nights(start, end))]
    if evenings:  # an open night is what score_nights looks for
        conn.execute(
            night_score.update().where(night_score.c.evening.in_(evenings)).values(actual_low=None)
        )
        predict.score_nights(conn, now, settings.poll_interval)
    conn.execute(delete(collector_state).where(collector_state.c.key == "yard_wind"))
    return days


def _changed(
    conn: Connection, settings: Settings, start: int, end: int, before: dict[str, Any], now: int
) -> list[tuple[str, Any, Any]]:
    days = rebuild(conn, settings, start, end, now)
    after = _figures(conn, days, start, end)
    return [
        (k, before.get(k), after.get(k))
        for k in sorted({*before, *after})
        if before.get(k) != after.get(k)
    ]


def _days(conn: Connection, settings: Settings, start: int, end: int) -> list[str]:
    return sorted({local_day(r.ts, settings.zone) for r in _rows(conn, start, end)})


def blank(
    conn: Connection,
    settings: Settings,
    start: int,
    end: int,
    fields: Sequence[str] | None = None,
    now: int | None = None,
) -> dict[str, Any]:
    """Blank these values in every reading from ``start`` to ``end``, both included, and rebuild.
    Inside the caller's write transaction: roll it back for a trial run."""
    now = int(time.time()) if now is None else now
    if end < start:
        raise ValueError("the end is before the start")
    if end - start > MAX_SPAN:
        raise ValueError("at most 7 days in one go")
    chosen = tuple(fields or DEFAULT)
    unknown = sorted(set(chosen) - set(CHOICES))
    if unknown:
        raise ValueError(f"cannot blank {', '.join(unknown)}; choose from: {', '.join(CHOICES)}")
    names = {*chosen, *(c for n in chosen for c in COMPANIONS.get(n, ()))}
    before = _figures(conn, _days(conn, settings, start, end), start, end)
    reason = f"blanked: by hand on {datetime.fromtimestamp(now, settings.zone).date()}"
    kept: list[tuple[int, dict[str, Any]]] = []
    spans: dict[str, list[Any]] = {}
    for row in _rows(conn, start, end):
        old = json.loads(row.checked)
        values, flags = dict(old), json.loads(row.flags)
        for name in names:
            if values.get(name) is not None:
                spans.setdefault(name, []).append(values[name])
                values[name], flags[name] = None, reason
        if any(old.get(n) is not None and values.get(n) is None for n in INPUTS):
            _derived(values)
        taken = {n: v for n, v in old.items() if v is not None and values.get(n) != v}
        if taken:
            kept.append((row.id, taken))
            _write(conn, row.id, values, flags)
    if not kept:
        return {"id": None, "readings": 0, "values": {}, "changes": []}
    while get_state(conn, f"{PREFIX}{now}") is not None:
        now += 1
    set_state(
        conn, f"{PREFIX}{now}", {"from": start, "to": end, "values": sorted(spans), "rows": kept}
    )
    return {
        "id": str(now),
        "readings": len(kept),
        "values": {n: (len(v), min(v), max(v)) for n, v in sorted(spans.items())},
        "changes": _changed(conn, settings, start, end, before, now),
    }


def undo(
    conn: Connection, settings: Settings, blanking: str, now: int | None = None
) -> dict[str, Any]:
    """Put back what one blanking took out, and rebuild."""
    now = int(time.time()) if now is None else now
    saved = get_state(conn, f"{PREFIX}{blanking}")
    if saved is None:
        raise ValueError(f"no blanking {blanking!r} to undo (see: readings list)")
    start, end = saved["from"], saved["to"]
    before = _figures(conn, _days(conn, settings, start, end), start, end)
    taken = {int(i): values for i, values in saved["rows"]}
    for row in _rows(conn, start, end):
        if row.id not in taken:
            continue
        values = {**json.loads(row.checked), **taken[row.id]}
        flags = {n: f for n, f in json.loads(row.flags).items() if n not in taken[row.id]}
        if any(values.get(n) is None for n in INPUTS):  # another blanking still covers it
            _derived(values)
        _write(conn, row.id, values, flags)
    conn.execute(delete(collector_state).where(collector_state.c.key == f"{PREFIX}{blanking}"))
    return {
        "id": blanking,
        "readings": len(taken),
        "changes": _changed(conn, settings, start, end, before, now),
    }


def blankings(conn: Connection) -> list[dict[str, Any]]:
    """What is blanked by hand now, oldest first."""
    rows = conn.execute(
        select(collector_state.c.key, collector_state.c.value)
        .where(collector_state.c.key.startswith(PREFIX))
        .order_by(collector_state.c.key)
    ).all()
    out = []
    for key, value in rows:
        saved = json.loads(value)
        out.append({"id": key[len(PREFIX) :], "readings": len(saved.pop("rows")), **saved})
    return out
