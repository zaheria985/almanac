"""Layer 2 (5-minute archive records) and layer 3 (daily summaries), built from the raw layer.

Time weighting: each reading stands for the time from itself to the next
reading, capped at ``max_span`` seconds, and belongs wholly to the 5-minute interval it falls
in. The last reading before a gap stands for one normal poll interval. So a gap stays a gap:
nothing is carried across it or filled in, and an interval with no readings has no row.

Wind direction is the vector mean weighted by speed (and time); calm gives no direction.
Daily low and high (with their times) come from the individual checked readings, not from the
5-minute averages, so a short peak is not smoothed away; imported hours contribute Home
Assistant's hourly low and high, timed at the start of their hour.
"""

import json
import math
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import Connection

from .config import Settings
from .db import get_state, set_state
from .fields import (
    ADDED_LATER,
    AVERAGED,
    CATCHUP,
    DAILY_OBS,
    EXTRA_TEMPS,
    MAXIMUM,
    MINIMUM,
    SUMMED,
    VOLTAGES,
)
from .gateway import parse_livedata
from .models import archive, daily_summary, import_hourly, raw_reading
from .qc import merged_limits

INTERVAL = 300  # seconds; one archive record per 5 minutes


def time_weights(times: Sequence[int], next_ts: int | None, nominal: int, cap: int) -> list[float]:
    """Seconds each reading stands for: up to the next reading, at most ``cap``; the last one
    (with no next reading known) stands for ``nominal``."""
    weights = []
    for i, t in enumerate(times):
        nxt = times[i + 1] if i + 1 < len(times) else next_ts
        span = nominal if nxt is None else nxt - t
        weights.append(float(max(0, min(span, cap))))
    return weights


def weighted_mean(values: Sequence[float | None], weights: Sequence[float]) -> float | None:
    total = sum(w for v, w in zip(values, weights, strict=True) if v is not None)
    if total <= 0:
        return None
    return sum(v * w for v, w in zip(values, weights, strict=True) if v is not None) / total


def vector_mean(
    speeds: Sequence[float | None], dirs: Sequence[float | None], weights: Sequence[float]
) -> tuple[float | None, float | None, float | None]:
    """(direction in degrees from north, mean east component, mean north component), weighted
    by speed and time. Direction is None when calm (the components cancel or are zero)."""
    x = y = total = 0.0
    for s, d, w in zip(speeds, dirs, weights, strict=True):
        if s is None or d is None or w <= 0:
            continue
        x += w * s * math.sin(math.radians(d))
        y += w * s * math.cos(math.radians(d))
        total += w
    if total <= 0:
        return None, None, None
    x, y = x / total, y / total
    if math.hypot(x, y) < 1e-6:
        return None, x, y
    return math.degrees(math.atan2(x, y)) % 360.0, x, y


def vector_mean_from_sums(xsum: float, ysum: float) -> float | None:
    """Direction (degrees from north) of summed east/north components; None when calm."""
    if math.hypot(xsum, ysum) < 1e-6:
        return None
    return round(math.degrees(math.atan2(xsum, ysum)) % 360.0, 1)


def _value(values: dict[str, Any], name: str) -> Any:
    v = values.get(name)
    return None if v == 0 and name in VOLTAGES else v


def aggregate(
    readings: Sequence[tuple[int, dict[str, Any]]], next_ts: int | None, nominal: int, cap: int
) -> dict[str, Any]:
    """One archive row's values from the checked readings of its interval."""
    times = [t for t, _ in readings]
    weights = time_weights(times, next_ts, nominal, cap)
    row: dict[str, Any] = {"readings": len(readings), "coverage_s": sum(weights)}
    for name in AVERAGED:
        mean = weighted_mean([_value(v, name) for _, v in readings], weights)
        row[name] = None if mean is None else round(mean, 3)
    for name in MAXIMUM:
        present = [v[name] for _, v in readings if v.get(name) is not None]
        row[name] = max(present) if present else None
    for name in MINIMUM:
        present = [v[name] for _, v in readings if v.get(name) is not None]
        row[name] = min(present) if present else None
    for name in SUMMED:
        present = [v[name] for _, v in readings if v.get(name) is not None]
        row[name] = round(sum(present), 4) if present else None
    direction, x, y = vector_mean(
        [v.get("wind_speed") for _, v in readings],
        [v.get("wind_dir") for _, v in readings],
        weights,
    )
    row["wind_dir"] = None if direction is None else round(direction, 1)
    row["wind_x"] = None if x is None else round(x, 4)
    row["wind_y"] = None if y is None else round(y, 4)
    return row


def local_day(ts: int, zone: ZoneInfo) -> str:
    return datetime.fromtimestamp(ts, zone).date().isoformat()


def day_bounds(day: str, zone: ZoneInfo) -> tuple[int, int]:
    """Epoch seconds of local midnight starting ``day`` and the next local midnight (a DST day
    is 23 or 25 hours long)."""
    d = date.fromisoformat(day)
    start = datetime(d.year, d.month, d.day, tzinfo=zone)
    nd = d + timedelta(days=1)
    end = datetime(nd.year, nd.month, nd.day, tzinfo=zone)
    return int(start.timestamp()), int(end.timestamp())


def upsert_archive(conn: Connection, row: dict[str, Any]) -> None:
    stmt = sqlite_insert(archive).values(**row)
    update = {k: stmt.excluded[k] for k in row if k != "ts"}
    conn.execute(stmt.on_conflict_do_update(index_elements=["ts"], set_=update))


def _first_ts_from(conn: Connection, start: int) -> int | None:
    value = conn.execute(select(func.min(raw_reading.c.ts)).where(raw_reading.c.ts >= start))
    result = value.scalar()
    return None if result is None else int(result)


def build_archive(conn: Connection, settings: Settings, now: int) -> list[int]:
    """Write archive rows for every finished interval not yet written; rebuild the days they
    touch. Returns the interval starts written."""
    cursor: int | None = get_state(conn, "archive_cursor")
    if cursor is None:
        first = _first_ts_from(conn, 0)
        if first is None:
            return []
        cursor = first - first % INTERVAL
    grace = settings.poll_interval + 30  # wait for the reading after the interval's end
    cap = int(settings.poll_interval * 2.5)
    built: list[int] = []
    while cursor + INTERVAL + grace <= now:
        end = cursor + INTERVAL
        rows = conn.execute(
            select(raw_reading.c.ts, raw_reading.c.checked)
            .where(raw_reading.c.ts >= cursor, raw_reading.c.ts < end)
            .order_by(raw_reading.c.ts)
        ).all()
        next_ts = _first_ts_from(conn, end)
        if not rows:
            if next_ts is None:
                break
            cursor = next_ts - next_ts % INTERVAL  # jump the gap; it stays a gap
            continue
        readings = [(int(t), json.loads(c)) for t, c in rows]
        values = aggregate(readings, next_ts, settings.poll_interval, cap)
        # Station data wins: an imported hour that this interval falls in is dropped, so the
        # hour is never counted twice (an import run before collection began).
        hour = cursor - cursor % 3600
        conn.execute(delete(archive).where(archive.c.ts == hour, archive.c.source == "ha_hourly"))
        conn.execute(delete(import_hourly).where(import_hourly.c.hour_ts == hour))
        upsert_archive(conn, {"ts": cursor, "interval_s": INTERVAL, "source": "station", **values})
        built.append(cursor)
        cursor = end
    set_state(conn, "archive_cursor", cursor)
    for day in sorted({local_day(t, settings.zone) for t in built}):
        rebuild_daily(conn, day, settings.zone)
    return built


def rebuild_daily(
    conn: Connection, day: str, zone: ZoneInfo, only: Sequence[str] | None = None
) -> None:
    """Replace the daily summary rows of one local day from layers 1 and 2 (``only``: just the
    rows of these values, the others are not touched)."""
    start, end = day_bounds(day, zone)
    arch = (
        conn.execute(select(archive).where(archive.c.ts >= start, archive.c.ts < end))
        .mappings()
        .all()
    )
    raws = [
        (int(t), json.loads(c))
        for t, c in conn.execute(
            select(raw_reading.c.ts, raw_reading.c.checked)
            .where(raw_reading.c.ts >= start, raw_reading.c.ts < end)
            .order_by(raw_reading.c.ts)
        ).all()
    ]
    imported = (
        conn.execute(
            select(import_hourly).where(
                import_hourly.c.hour_ts >= start, import_hourly.c.hour_ts < end
            )
        )
        .mappings()
        .all()
    )
    old = delete(daily_summary).where(daily_summary.c.day == day)
    conn.execute(old if only is None else old.where(daily_summary.c.obs.in_(only)))
    if not arch:
        return
    sources = {r["source"] for r in arch}
    source = sources.pop() if len(sources) == 1 else "mixed"

    out = []
    for obs in DAILY_OBS if only is None else only:
        lows: list[tuple[float, int]] = []
        highs: list[tuple[float, int]] = []
        if obs not in SUMMED:
            for t, v in raws:
                if _value(v, obs) is not None:
                    lows.append((v[obs], t))
                    highs.append((v[obs], t))
            for r in imported:
                if r["obs"] == obs:
                    if r["min"] is not None:
                        lows.append((r["min"], r["hour_ts"]))
                    if r["max"] is not None:
                        highs.append((r["max"], r["hour_ts"]))
        low = min(lows, key=lambda p: (p[0], p[1])) if lows else None
        high = max(highs, key=lambda p: (p[0], -p[1])) if highs else None
        present = [r for r in arch if r[obs] is not None]
        if not present and low is None:
            continue
        row: dict[str, Any] = {
            "day": day,
            "obs": obs,
            "source": source,
            "min": None if low is None else low[0],
            "min_ts": None if low is None else low[1],
            "max": None if high is None else high[0],
            "max_ts": None if high is None else high[1],
            "sum": round(sum(r[obs] for r in present), 4) if present else None,
            "count": len(present),
            "wsum": sum(r[obs] * r["coverage_s"] for r in present) if present else None,
            "sumtime": sum(r["coverage_s"] for r in present) if present else None,
            "xsum": None,
            "ysum": None,
            "max_dir": None,
        }
        if obs == "wind_speed":
            vec = [r for r in arch if r["wind_x"] is not None and r["wind_y"] is not None]
            if vec:
                row["xsum"] = sum(r["wind_x"] * r["coverage_s"] for r in vec)
                row["ysum"] = sum(r["wind_y"] * r["coverage_s"] for r in vec)
        if obs == "wind_gust" and high is not None:
            at_peak = next((v for t, v in raws if t == high[1]), None)
            row["max_dir"] = None if at_peak is None else at_peak.get("wind_dir")
        out.append(row)
    for obs in CATCHUP if only is None else ():
        found = [(v[obs], t) for t, v in raws if v.get(obs)]
        if found:
            most, when = max(found)
            blank = dict.fromkeys(c.name for c in daily_summary.columns)
            total = round(sum(v for v, _ in found), 4)
            out.append(
                {**blank, "day": day, "obs": obs, "source": source, "count": len(found)}
                | {"max": most, "max_ts": when, "sum": total}
            )
    if out:
        conn.execute(daily_summary.insert(), out)


def backfill(conn: Connection, settings: Settings) -> str | None:
    """Fill the values in ADDED_LATER into one day of the archive written before it had them, and
    into that day's summaries; channels 2 and 3 are first read out of the gateway's stored answers.
    Returns the day done, or None when nothing is left. One day a call, so that a restart carries
    on where it stopped. No other value is touched."""
    at: int | None = get_state(conn, "added_later_filled_to")
    if at == -1:
        return None
    row = conn.execute(
        select(func.min(archive.c.ts), func.max(archive.c.ts)).where(
            archive.c.source == "station", archive.c.ts >= (at or 0)
        )
    ).one()
    if row[0] is None:
        set_state(conn, "added_later_filled_to", -1)
        return None
    day = local_day(int(row[0]), settings.zone)
    start, end = day_bounds(day, settings.zone)
    limits = merged_limits(settings.qc_limits)
    readings: dict[int, list[tuple[int, dict[str, Any]]]] = {}
    for r in conn.execute(
        select(raw_reading)
        .where(raw_reading.c.ts >= start, raw_reading.c.ts < end)
        .order_by(raw_reading.c.ts)
    ).all():
        values = json.loads(r.checked)
        found = {
            n: v
            for n, v in parse_livedata(json.loads(r.payload)).values.items()
            if n in EXTRA_TEMPS and n not in values
        }
        if found:
            for n, v in found.items():
                if v is not None and not limits[n]["min"] <= v <= limits[n]["max"]:
                    found[n] = None
            values |= found
            conn.execute(
                raw_reading.update()
                .where(raw_reading.c.id == r.id)
                .values(checked=json.dumps(values, separators=(",", ":")))
            )
        readings.setdefault(int(r.ts) - int(r.ts) % INTERVAL, []).append((int(r.ts), values))
    cap = int(settings.poll_interval * 2.5)  # as in build_archive
    for ts in (
        conn.execute(
            select(archive.c.ts).where(
                archive.c.ts >= start, archive.c.ts < end, archive.c.source == "station"
            )
        )
        .scalars()
        .all()
    ):
        if ts in readings:
            made = aggregate(
                readings[ts], _first_ts_from(conn, ts + INTERVAL), settings.poll_interval, cap
            )
            conn.execute(
                archive.update().where(archive.c.ts == ts).values({n: made[n] for n in ADDED_LATER})
            )
    rebuild_daily(conn, day, settings.zone, only=ADDED_LATER)
    set_state(conn, "added_later_filled_to", -1 if int(row[1]) < end else end)
    return day


def station_start_day(conn: Connection, settings: Settings) -> date | None:
    """The first local day that has outdoor readings (not before ALMANAC_STATION_START), or
    None while there are none. The gateway reported indoor values for days before its outdoor
    array was up; those days are not station days."""
    first = conn.execute(
        select(func.min(daily_summary.c.day)).where(
            daily_summary.c.obs == "out_temp", daily_summary.c.count > 0
        )
    ).scalar()
    if first is None:
        return None
    if settings.station_start is None:
        return date.fromisoformat(first)
    return max(date.fromisoformat(first), settings.station_start)


def with_station_start(conn: Connection, settings: Settings) -> Settings:
    """``settings`` with station_start moved to the first day of outdoor readings, so the days
    before it come from area history instead of showing as empty station days. Unset and with
    no outdoor readings yet, today is the start."""
    start = station_start_day(conn, settings)
    if start is None:
        start = settings.start_day
    if start == settings.station_start:
        return settings
    return settings.model_copy(update={"station_start": start})
