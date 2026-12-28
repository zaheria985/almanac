"""AREA HISTORY: daily high, low, rain and snowfall for one or two nearby climate stations
(ALMANAC_AREA_PRIMARY and the optional ALMANAC_AREA_CROSSCHECK) from NOAA's
public daily summaries (GHCN-Daily through the NCEI Access Data Service; no account, key or
token), and what is worked out from them: normals, percentile bands, records and frost dates.

This layer lives in its own table (area_daily) and is never mixed into the station record. A
day NOAA has no row for stays missing; a value NOAA flagged as failing its quality checks is
stored blank with the flag kept. Days are as NOAA dates them: the cooperative observer reads
the gauges once a day (often early morning), and the reading is filed under that day.
"""

import asyncio
import json
import logging
import statistics
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.engine import Connection

from .config import Settings
from .db import get_state, read_conn, set_state, write_conn
from .models import area_daily

log = logging.getLogger(__name__)

NOAA_URL = "https://www.ncei.noaa.gov/access/services/data/v1"
USER_AGENT = "Almanac weather station app"  # plus ALMANAC_CONTACT when set
VALUES = {"TMAX": "tmax", "TMIN": "tmin", "PRCP": "prcp", "SNOW": "snow"}
NORMALS = (1991, 2020)  # the normals period (the design notes: NOAA 1991-2020)
WINDOW = 7  # days either side pooled for a calendar day's normal and percentile band
FROST = 32.0  # a frost night for records and seasons: a low of 32 °F or below
WET = 0.01  # a rain day: at least 0.01 in


def user_agent(settings: Settings | None = None) -> str:
    """The User-Agent sent to NOAA and the Weather Service: generic, plus the contact
    chosen (ALMANAC_CONTACT), as both services ask."""
    contact = settings.contact.strip() if settings is not None else ""
    return f"{USER_AGENT} ({contact})" if contact else USER_AGENT


def stations(settings: Settings) -> list[str]:
    """The configured area stations: the primary, then the cross-check; empty ones left out."""
    return [s for s in (settings.area_primary, settings.area_crosscheck) if s]


def station_name(settings: Settings, station: str) -> str:
    """A station's display name from the settings, or its id."""
    if station and station == settings.area_primary and settings.area_primary_name:
        return settings.area_primary_name
    if station and station == settings.area_crosscheck and settings.area_crosscheck_name:
        return settings.area_crosscheck_name
    return station


# ---------------------------------------------------------------- parsing and loading


@dataclass
class AreaDay:
    station: str
    day: str
    values: dict[str, float | None]
    flags: dict[str, str] = field(default_factory=dict)


def _number(text: Any) -> float | None:
    if text is None:
        return None
    s = str(text).strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_rows(rows: Iterable[dict[str, Any]]) -> list[AreaDay]:
    """NOAA's JSON answer (one object per station and date, values as text, flags in
    <VALUE>_ATTRIBUTES as 'measurement,quality,source[,time]'). A value with a quality flag is
    left blank and the flag kept; a missing value stays blank."""
    out: list[AreaDay] = []
    for r in rows:
        station, day = r.get("STATION"), r.get("DATE")
        if not station or not day:
            continue
        values: dict[str, float | None] = {}
        flags: dict[str, str] = {}
        for code, name in VALUES.items():
            value = _number(r.get(code))
            attrs = str(r.get(f"{code}_ATTRIBUTES") or "")
            parts = attrs.split(",")
            quality = parts[1].strip() if len(parts) > 1 else ""
            if quality:
                flags[name] = f"quality flag {quality} ({attrs})"
                value = None
            elif r.get(code) not in (None, "") and value is None:
                flags[name] = f"unreadable value {r.get(code)!r}"
            values[name] = value
        out.append(AreaDay(str(station), str(day)[:10], values, flags))
    return out


def store_days(conn: Connection, days: Sequence[AreaDay], now: int) -> int:
    """Insert or update by (station, day): loading the same answer twice changes nothing, and a
    refresh fills values NOAA has added since. Returns the number of rows written."""
    for d in days:
        row = {
            "station": d.station,
            "day": d.day,
            **d.values,
            "flags": json.dumps(d.flags, sort_keys=True),
            "fetched_ts": now,
        }
        stmt = insert(area_daily).values(**row)
        conn.execute(
            stmt.on_conflict_do_update(
                index_elements=["station", "day"],
                set_={
                    k: stmt.excluded[k]
                    for k in ("tmax", "tmin", "prcp", "snow", "flags", "fetched_ts")
                },
            )
        )
    return len(days)


async def fetch(
    client: httpx.AsyncClient,
    station: str,
    start: date,
    end: date,
    tries: int = 3,
    agent: str = USER_AGENT,
) -> list[dict[str, Any]]:
    params = {
        "dataset": "daily-summaries",
        "stations": station,
        "startDate": start.isoformat(),
        "endDate": end.isoformat(),
        "dataTypes": ",".join(VALUES),
        "units": "standard",
        "format": "json",
        "includeAttributes": "true",
    }
    for attempt in range(tries):
        try:
            r = await client.get(NOAA_URL, params=params, headers={"User-Agent": agent})
            if r.status_code == 200:
                data = r.json() if r.content.strip() else []
                return list(data) if isinstance(data, list) else []
            log.warning("NOAA answered %s for %s %s..%s", r.status_code, station, start, end)
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("NOAA request failed for %s %s..%s: %s", station, start, end, exc)
        await asyncio.sleep(10 * (attempt + 1))
    raise RuntimeError(f"NOAA gave no usable answer for {station} {start}..{end}")


@dataclass
class LoadResult:
    requests: int = 0
    rows: int = 0
    per_station: dict[str, int] = field(default_factory=dict)


async def load(
    settings: Settings,
    start: date,
    end: date,
    client: httpx.AsyncClient | None = None,
    pause: float | None = None,
) -> LoadResult:
    """Fetch the area stations from start to end, one calendar year per request, politely spaced,
    and store each answer as it arrives (so a stopped load keeps what it has; run it again)."""
    pause = settings.area_request_pause if pause is None else pause
    result = LoadResult()
    own = client is None
    http = client or httpx.AsyncClient(timeout=120.0)
    try:
        for station in stations(settings):
            y = start.year
            while y <= end.year:
                a, b = max(start, date(y, 1, 1)), min(end, date(y, 12, 31))
                rows = await fetch(http, station, a, b, agent=user_agent(settings))
                days = parse_rows(rows)
                with write_conn() as conn:
                    store_days(conn, days, int(time.time()))
                result.requests += 1
                result.rows += len(days)
                result.per_station[station] = result.per_station.get(station, 0) + len(days)
                y += 1
                if pause:
                    await asyncio.sleep(pause)
        with write_conn() as conn:
            set_state(
                conn,
                "area_history",
                {
                    "loaded_ts": int(time.time()),
                    "from": start.isoformat(),
                    "to": end.isoformat(),
                    "rows": result.rows,
                },
            )
    finally:
        if own:
            await http.aclose()
    clear_caches()
    return result


def clear_caches() -> None:
    """Forget the cached rows and normals (after a load, or when the database is swapped)."""
    _cache.clear()
    _norm_cache.clear()


def has_history(conn: Connection) -> bool:
    return conn.execute(select(func.count()).select_from(area_daily)).scalar_one() > 0


async def run_forever(settings: Settings) -> None:  # pragma: no cover - the endless loop
    """Once a day at area_refresh_hour, fetch the last area_refresh_days days again (NOAA adds
    recent days with a lag of days to weeks). Does nothing until a first load exists."""
    zone = settings.zone
    while True:
        now = datetime.now(zone)
        nxt = now.replace(hour=settings.area_refresh_hour, minute=17, second=0, microsecond=0)
        if nxt <= now:
            nxt += timedelta(days=1)
        await asyncio.sleep((nxt - now).total_seconds())
        try:
            with read_conn() as conn:
                ready = has_history(conn)
            if ready:
                today = datetime.now(zone).date()
                await load(settings, today - timedelta(days=settings.area_refresh_days), today)
        except Exception:
            log.exception("area history refresh failed")


# ---------------------------------------------------------------- reading and statistics


Day = dict[str, Any]  # {"day": "YYYY-MM-DD", "tmax", "tmin", "prcp", "snow"}
_cache: dict[tuple[str, int, int], list[Day]] = {}


def days(conn: Connection, station: str) -> list[Day]:
    """Every stored day of one station, oldest first (cached until the table changes)."""
    count, stamp = conn.execute(
        select(func.count(), func.max(area_daily.c.fetched_ts)).where(
            area_daily.c.station == station
        )
    ).one()
    key = (station, int(count or 0), int(stamp or 0))
    if key not in _cache:
        rows = conn.execute(
            select(
                area_daily.c.day,
                area_daily.c.tmax,
                area_daily.c.tmin,
                area_daily.c.prcp,
                area_daily.c.snow,
            )
            .where(area_daily.c.station == station)
            .order_by(area_daily.c.day)
        ).all()
        for k in [k for k in _cache if k[0] == station]:
            del _cache[k]
        _cache[key] = [
            {"day": d, "tmax": hi, "tmin": lo, "prcp": p, "snow": s} for d, hi, lo, p, s in rows
        ]
    return _cache[key]


def _doy(day: str) -> int:
    """Day of a 365-day year (0..364); 29 Feb counts with 28 Feb."""
    d = date.fromisoformat(day)
    if d.month == 2 and d.day == 29:
        d = d - timedelta(days=1)
    return (date(2001, d.month, d.day) - date(2001, 1, 1)).days


def doy_of(month: int, day: int) -> int:
    return _doy(f"2001-{month:02d}-{min(day, 28) if month == 2 else day:02d}")


def _pct(values: Sequence[float], p: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * p
    lo = int(k)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def _r(v: float | None, n: int = 1) -> float | None:
    return None if v is None else round(v, n)


_norm_cache: dict[tuple[int, int, str, str, tuple[int, int]], list[dict[str, Any]]] = {}


def normals(rows: Sequence[Day], period: tuple[int, int] = NORMALS) -> list[dict[str, Any]]:
    """Cached _normals (the rows list is itself cached per table state)."""
    if not rows:
        return _normals(rows, period)
    key = (id(rows), len(rows), rows[0]["day"], rows[-1]["day"], period)
    if key not in _norm_cache:
        _norm_cache.clear()
        _norm_cache[key] = _normals(rows, period)
    return _norm_cache[key]


def _normals(rows: Sequence[Day], period: tuple[int, int] = NORMALS) -> list[dict[str, Any]]:
    """For each of 365 calendar days: normal high and low (mean), 10th and 90th percentile of
    highs and lows, mean rain and the share of rain days, pooling the days within WINDOW either
    side across the normals period (a smooth curve without a model). Each entry also says how
    many values it rests on."""
    pools: list[dict[str, list[float]]] = [{"tmax": [], "tmin": [], "prcp": []} for _ in range(365)]
    for r in rows:
        y = int(r["day"][:4])
        if not period[0] <= y <= period[1]:
            continue
        i = _doy(r["day"])
        for name in ("tmax", "tmin", "prcp"):
            if r[name] is not None:
                pools[i][name].append(float(r[name]))
    out = []
    for i in range(365):
        hi: list[float] = []
        lo: list[float] = []
        rain: list[float] = []
        for k in range(i - WINDOW, i + WINDOW + 1):
            p = pools[k % 365]
            hi += p["tmax"]
            lo += p["tmin"]
            rain += p["prcp"]
        out.append(
            {
                "high": _r(statistics.fmean(hi)) if hi else None,
                "low": _r(statistics.fmean(lo)) if lo else None,
                "high_p10": _r(_pct(hi, 0.1)),
                "high_p90": _r(_pct(hi, 0.9)),
                "low_p10": _r(_pct(lo, 0.1)),
                "low_p90": _r(_pct(lo, 0.9)),
                "rain": _r(statistics.fmean(rain), 3) if rain else None,
                "rain_share": _r(sum(1 for v in rain if v >= WET) / len(rain), 3) if rain else None,
                "n": len(hi),
            }
        )
    return out


MONTH_STARTS = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334, 365]


def monthly_normals(norm: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Mean of the daily normal highs and lows per month; month rain = sum of daily normals."""
    out = []
    for m in range(12):
        part = norm[MONTH_STARTS[m] : MONTH_STARTS[m + 1]]
        hi = [p["high"] for p in part if p["high"] is not None]
        lo = [p["low"] for p in part if p["low"] is not None]
        rain = [p["rain"] for p in part if p["rain"] is not None]
        out.append(
            {
                "month": m + 1,
                "high": _r(statistics.fmean(hi)) if hi else None,
                "low": _r(statistics.fmean(lo)) if lo else None,
                "rain": _r(sum(rain), 2) if len(rain) == len(part) else None,
            }
        )
    return out


def date_records(rows: Sequence[Day], month: int, day: int) -> dict[str, Any]:
    """Record high and low (with year) for one calendar date over every loaded year."""
    key = f"-{month:02d}-{day:02d}"
    hi = lo = None
    for r in rows:
        if not r["day"].endswith(key):
            continue
        if r["tmax"] is not None and (hi is None or r["tmax"] > hi["value"]):
            hi = {"value": r["tmax"], "day": r["day"]}
        if r["tmin"] is not None and (lo is None or r["tmin"] < lo["value"]):
            lo = {"value": r["tmin"], "day": r["day"]}
    return {"high": hi, "low": lo}


def dry_spell(rows: Sequence[Day], name: str = "prcp") -> dict[str, Any] | None:
    """Longest run of consecutive days with a rain value under WET. A missing day or missing
    value ends a run (a gap is not counted as dry)."""
    best: dict[str, Any] | None = None
    run_start: str | None = None
    run = 0
    prev: date | None = None
    for r in rows:
        d = date.fromisoformat(r["day"])
        v = r.get(name)
        if prev is not None and (d - prev).days != 1:
            run, run_start = 0, None
        if v is not None and v < WET:
            if run == 0:
                run_start = r["day"]
            run += 1
            if best is None or run > best["days"]:
                best = {"days": run, "start": run_start, "end": r["day"]}
        else:
            run, run_start = 0, None
        prev = d
    return best


def frost_dates(rows: Sequence[Day]) -> dict[str, Any]:
    """Per year, the last spring frost (before 1 July) and first fall frost (from 1 July), a low
    of FROST or below. Earliest fall / latest spring with year, and the average calendar day.
    Only years with lows for at least 90% of the half-year count."""
    spring: dict[int, tuple[str, int]] = {}
    fall: dict[int, tuple[str, int]] = {}
    seen: dict[tuple[int, str], int] = {}
    for r in rows:
        y, m = int(r["day"][:4]), int(r["day"][5:7])
        half = "s" if m < 7 else "f"
        if r["tmin"] is None:
            continue
        seen[(y, half)] = seen.get((y, half), 0) + 1
        if r["tmin"] <= FROST:
            if half == "s":
                spring[y] = (r["day"], _doy(r["day"]))
            elif y not in fall:
                fall[y] = (r["day"], _doy(r["day"]))
    spring = {y: v for y, v in spring.items() if seen.get((y, "s"), 0) >= 163}
    fall = {y: v for y, v in fall.items() if seen.get((y, "f"), 0) >= 166}

    def avg(vals: list[int]) -> str | None:
        if not vals:
            return None
        d = date(2001, 1, 1) + timedelta(days=round(statistics.fmean(vals)))
        return d.strftime("%m-%d")

    first = min(fall.values(), key=lambda v: v[1]) if fall else None
    last = max(spring.values(), key=lambda v: v[1]) if spring else None
    return {
        "first_fall": None
        if first is None
        else {
            "earliest": first[0],
            "average": avg([v[1] for v in fall.values()]),
            "years": len(fall),
        },
        "last_spring": None
        if last is None
        else {
            "latest": last[0],
            "average": avg([v[1] for v in spring.values()]),
            "years": len(spring),
        },
    }


def extremes(rows: Sequence[Day]) -> dict[str, Any]:
    hi = max((r for r in rows if r["tmax"] is not None), key=lambda r: r["tmax"], default=None)
    lo = min((r for r in rows if r["tmin"] is not None), key=lambda r: r["tmin"], default=None)
    wet = max((r for r in rows if r["prcp"] is not None), key=lambda r: r["prcp"], default=None)
    snow = max((r for r in rows if r["snow"]), key=lambda r: r["snow"], default=None)
    return {
        "high": None if hi is None else {"value": hi["tmax"], "day": hi["day"]},
        "low": None if lo is None else {"value": lo["tmin"], "day": lo["day"]},
        "wettest": None if wet is None else {"value": wet["prcp"], "day": wet["day"]},
        "snowiest": None if snow is None else {"value": snow["snow"], "day": snow["day"]},
        "dry_spell": dry_spell(rows),
    }


def coverage(rows: Sequence[Day]) -> dict[str, Any]:
    """What a station's loaded record holds: first and last day, rows, missing days and values."""
    if not rows:
        return {"rows": 0}
    first, last = date.fromisoformat(rows[0]["day"]), date.fromisoformat(rows[-1]["day"])
    span = (last - first).days + 1
    return {
        "rows": len(rows),
        "first": rows[0]["day"],
        "last": rows[-1]["day"],
        "missing_days": span - len(rows),
        "missing_high": sum(1 for r in rows if r["tmax"] is None),
        "missing_low": sum(1 for r in rows if r["tmin"] is None),
        "missing_rain": sum(1 for r in rows if r["prcp"] is None),
        "snow_days": sum(1 for r in rows if r["snow"] is not None),
    }


def summary(conn: Connection, settings: Settings) -> dict[str, Any]:
    out: dict[str, Any] = {"stations": []}
    for st in stations(settings):
        out["stations"].append(
            {"id": st, "name": station_name(settings, st), **coverage(days(conn, st))}
        )
    out["loaded"] = get_state(conn, "area_history")
    return out
