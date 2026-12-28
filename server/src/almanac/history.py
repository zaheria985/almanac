"""Every reading's own history: the list of all of them, and one reading over a day, a week, a
month or a year (the last 24 hours, the last 7 days, ...), stepping back in time by whole calendar
days as far as the record goes.

What the station recorded, and what was fetched for the area and kept (air quality, pollen,
network lightning, the forecast lows of past nights, alerts), each marked as such: gaps stay gaps,
and the two are never mixed in one reading. For the station's readings a day
or a week is drawn from the archive, with its lowest and highest from the single readings; a month
or a year from the daily summaries.
"""

import json
import math
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.engine import Connection

from .archive import day_bounds, local_day, vector_mean_from_sums
from .config import Settings
from .db import read_conn
from .fields import EXTRA_TEMPS, FIELDS, VOLTAGES
from .models import (
    archive,
    area_strike,
    daily_summary,
    forecast_fetch,
    import_hourly,
    night_score,
    raw_reading,
    strike_hour,
)
from .pollen import KINDS as POLLENS
from .strikes import NEAR_MI

DAY = 86400
RANGES = {"24h": 1, "7d": 7, "30d": 30, "1y": 365}  # days
MIN_DAYS = 7  # a month or a year with less record than this still shows a week
JOINED = 900  # seconds: a longer gap over midnight hides the strike counter's restart

# mean: a line; peak: the highest of each step; total: bars; strikes: bars from the day counter's
# rises; closest: a dot where a strike came; direction: dots by compass point.
Kind = Literal["mean", "peak", "total", "strikes", "closest", "direction"]
BARS = ("total", "strikes")


@dataclass(frozen=True)
class Reading:
    name: str
    group: str
    label: str
    digits: int = 0
    kind: Kind = "mean"
    source: str = "station"  # or "air", "pollen", "strikes", "nights": kept for the area
    unit: str = ""  # of an area reading; the station's are in FIELDS
    gap: int = 3600  # seconds between readings before the line is broken


READINGS = (
    Reading("out_temp", "Outside", "Temperature", 1),
    Reading("feels_like", "Outside", "Feels like", 1),
    Reading("globe_temp", "Outside", "Black globe (in sun)", 1),
    Reading("wbgt", "Outside", "Heat stress (WBGT)", 1),
    Reading("out_humidity", "Outside", "Humidity"),
    Reading("dewpoint", "Outside", "Dew point", 1),
    Reading("wind_speed", "Wind", "Wind speed", 1),
    Reading("wind_gust", "Wind", "Gusts", 1, "peak"),
    Reading("wind_dir", "Wind", "Direction", 0, "direction"),
    Reading("rain", "Rain", "Rain", 2, "total"),
    Reading("rain_rate", "Rain", "How hard it rained", 2, "peak"),
    Reading("bucket_rain", "Rain", "Rain bucket", 2, "total"),
    Reading("bucket_rain_rate", "Rain", "Rain bucket, how hard", 2, "peak"),
    Reading("solar_radiation", "Sun", "Sunlight"),
    Reading("uv_index", "Sun", "UV index"),
    Reading("lightning_count", "Lightning", "Lightning strikes", 0, "strikes"),
    Reading("lightning_distance", "Lightning", "Closest strike", 1, "closest"),
    Reading("pressure_rel", "Pressure", "Pressure", 2),
    Reading("pressure_abs", "Pressure", "Pressure at the station", 2),
    Reading("in_temp", "Indoors", "Indoor temperature", 1),
    Reading("in_humidity", "Indoors", "Indoor humidity"),
    Reading("extra_temp1", "Extra sensors", "Extra sensor 1", 1),
    Reading("extra_temp2", "Extra sensors", "Extra sensor 2", 1),
    Reading("extra_temp3", "Extra sensors", "Extra sensor 3", 1),
    Reading("wind_chill", "Also worked out", "Wind chill", 1),
    Reading("heat_index", "Also worked out", "Heat index", 1),
    Reading("vpd", "Also worked out", "Dryness of the air (VPD)", 2),
    Reading("gw_feels_like", "Also worked out", "Station's own feels like", 1),
    Reading("gw_dewpoint", "Also worked out", "Station's own dew point", 1),
    Reading("wh90_voltage", "Batteries", "Outdoor array battery", 2),
    Reading("wh90_cap_voltage", "Batteries", "Outdoor array solar store", 2),
    Reading("wn38_voltage", "Batteries", "Black globe battery", 2),
    Reading("bucket_voltage", "Batteries", "Rain bucket battery", 2),
    Reading("bucket_battery", "Batteries", "Rain bucket battery level (0-5)"),
    Reading("lightning_battery", "Batteries", "Lightning battery level (0-5)"),
)
AREA = (
    Reading("strikes_near", "Lightning", "Strikes within 40 miles", 0, "strikes", "strikes"),
    Reading("strikes_closest", "Lightning", "Closest in the area", 1, "closest", "strikes", "mi"),
    Reading("aqi", "Air quality", "Air quality index", source="air", unit="index", gap=3 * 3600),
    Reading(
        "pm2_5", "Air quality", "Fine dust (PM2.5)", 1, "mean", "air", "\u00b5g/m\u00b3", 10800
    ),
    Reading(
        "pm10", "Air quality", "Coarse dust (PM10)", 1, "mean", "air", "\u00b5g/m\u00b3", 10800
    ),
    Reading("ozone", "Air quality", "Ozone", 0, "mean", "air", "\u00b5g/m\u00b3", 10800),
    *(
        Reading(
            f"pollen_{key}",
            "Pollen",
            f"{key.capitalize()} pollen",
            0,
            "mean",
            "pollen",
            "ppm",
            8 * 3600,
        )
        for key, _ in POLLENS
    ),
    Reading("night_forecast", "Night lows", "Forecast low", 0, "mean", "nights", "\u00b0F"),
    Reading("night_low", "Night lows", "Low at your station", 1, "mean", "nights", "\u00b0F"),
)
NIGHTS = {"night_forecast": "area_low", "night_low": "actual_low"}
ALL = (*READINGS, *AREA)
BY_NAME = {r.name: r for r in ALL}
# Not listed: the gateway's running rain totals (rain_day, bucket_rain_week, ...) and its day's peak
# gust, which are "rain", "bucket_rain" and "wind_gust" over other times.


def label(reading: Reading, settings: Settings) -> str:
    if reading.name in EXTRA_TEMPS:
        return str(getattr(settings, f"{reading.name}_label")) or reading.label
    return reading.label


def _about(reading: Reading, settings: Settings) -> dict[str, Any]:
    return {
        "name": reading.name,
        "label": label(reading, settings),
        "group": reading.group,
        "unit": FIELDS[reading.name][0] if reading.source == "station" else reading.unit,
        "area": reading.source != "station" and reading.name != "night_low",
        "nightly": reading.source == "nights",
        "gap": reading.gap,
        "kind": reading.kind,
        "digits": reading.digits,
    }


def _area(
    conn: Connection, reading: Reading, start: int, end: int, zone: ZoneInfo
) -> list[tuple[int, float]]:
    """(time, value) of an area reading that is fetched, oldest first. Pollen: what each fetch
    said for its own day. Nights: dated by the time the night began."""
    if reading.source == "nights":
        n = night_score.c
        v = n[NIGHTS[reading.name]]
        nights = conn.execute(
            select(n.window_start, v)
            .where(n.window_start >= start, n.window_start < end, v.is_not(None))
            .order_by(n.window_start)
        )
        return [(int(t), float(x)) for t, x in nights.all()]
    f = forecast_fetch.c
    out = []
    for t, body in conn.execute(
        select(f.ts, f.body)
        .where(f.kind == reading.source, f.status == 200, f.ts >= start, f.ts < end)
        .order_by(f.ts)
    ).all():
        got = json.loads(body)
        if reading.source == "air":
            value = got.get(reading.name)
        else:
            day = local_day(int(t), zone)
            of_day: dict[str, Any] = next((d for d in got["days"] if d["date"] == day), {})
            value = (of_day.get(reading.name.removeprefix("pollen_")) or {}).get("ppm")
        if value is not None:
            out.append((int(t), float(value)))
    return out


def _area_since(conn: Connection, zone: ZoneInfo) -> dict[str, str]:
    """The first local day of each area reading."""
    f = forecast_fetch.c
    first: dict[str, int | None] = {
        "strikes": conn.execute(select(func.min(strike_hour.c.hour_ts))).scalar(),
        "nights": conn.execute(
            select(func.min(night_score.c.window_start)).where(night_score.c.scored_ts.is_not(None))
        ).scalar(),
    }
    for kind in ("air", "pollen"):
        first[kind] = conn.execute(
            select(func.min(f.ts)).where(f.kind == kind, f.status == 200)
        ).scalar()
    return {r.name: local_day(int(t), zone) for r in AREA if (t := first[r.source]) is not None}


def _since(conn: Connection, zone: ZoneInfo) -> dict[str, str]:
    """The first local day each reading was recorded."""
    d = daily_summary.c
    first = {
        str(o): str(day)
        for o, day in conn.execute(
            select(d.obs, func.min(d.day)).where(d.count > 0).group_by(d.obs)
        )
    }
    wind = conn.execute(select(func.min(d.day)).where(d.xsum.is_not(None))).scalar()
    if wind is not None:
        first["wind_dir"] = str(wind)
    return first | _area_since(conn, zone)


def _now(
    conn: Connection, reading: Reading, today: str, now: int, zone: ZoneInfo
) -> dict[str, Any]:
    """The latest reading and its time; for rain, what fell so far today."""
    if reading.source == "strikes":
        if reading.kind == "strikes":
            found = _strikes(conn, reading, day_bounds(today, zone)[0], now + 1, zone)
            return {"now": len(found), "ts": None}
        s = area_strike.c
        last = conn.execute(
            select(s.ts, s.east, s.north).where(_NEAR).order_by(s.ts.desc()).limit(1)
        ).first()
        if last is None:
            return {"now": None, "ts": None}
        return {"now": round(math.hypot(last[1], last[2]), 1), "ts": int(last[0])}
    if reading.source != "station":
        days = 7 if reading.source == "nights" else 1
        latest = _area(conn, reading, now - days * DAY, now + 1, zone)
        return {"now": latest[-1][1], "ts": latest[-1][0]} if latest else {"now": None, "ts": None}
    if reading.kind == "total":
        total = conn.execute(
            select(daily_summary.c.sum).where(
                daily_summary.c.day == today, daily_summary.c.obs == reading.name
            )
        ).scalar()
        return {"now": total, "ts": None}
    value = func.json_extract(raw_reading.c.checked, f"$.{reading.name}")
    row = conn.execute(
        select(raw_reading.c.ts, value).order_by(raw_reading.c.ts.desc()).limit(1)
    ).first()
    if row is None:
        return {"now": None, "ts": None}
    v = None if row[1] == 0 and reading.name in VOLTAGES else row[1]
    if reading.kind == "direction":  # in calm air the vane still points somewhere
        speed = func.json_extract(raw_reading.c.checked, "$.wind_speed")
        if conn.execute(select(speed).where(raw_reading.c.ts == row[0])).scalar() == 0:
            return {"now": None, "ts": int(row[0]), "calm": True}
    return {"now": v, "ts": int(row[0])}


def readings_view(settings: Settings, now: int | None = None) -> dict[str, Any]:
    """Every reading that was ever recorded, with its latest value and first day."""
    now = int(time.time()) if now is None else now
    today = local_day(now, settings.zone)
    with read_conn() as conn:
        since = _since(conn, settings.zone)
        return {
            "now": now,
            "alerts": past_alerts(conn, now),
            "readings": [
                {
                    **_about(r, settings),
                    **_now(conn, r, today, now, settings.zone),
                    "since": since[r.name],
                }
                for r in ALL
                if r.name in since
            ],
        }


def past_alerts(conn: Connection, now: int) -> list[dict[str, Any]]:
    """The Weather Service alerts there were for home, newest first: an update of an alert is the
    same alert, and one that was gone from an answer before its end time ended then."""
    f = forecast_fetch.c
    found: dict[str, dict[str, Any]] = {}
    root: dict[str, str] = {}
    for ts, body in conn.execute(
        select(f.ts, f.body).where(f.kind == "alerts", f.status == 200).order_by(f.ts)
    ).all():
        try:
            listed = json.loads(body)
        except ValueError:  # an error text from an older release
            continue
        here = set()
        for a in listed:
            earlier = [root[i] for i in a.get("references") or [] if i in root]
            key = root.setdefault(a["id"], earlier[0] if earlier else a["id"])
            here.add(key)
            was = found.get(key)
            found[key] = {
                "event": a["event"],
                "headline": a.get("headline"),
                "start": was["start"] if was else a.get("onset") or int(ts),
                "end": a.get("ends"),
                "gone": None,
            }
        for key, a in found.items():
            if key not in here and a["gone"] is None:
                a["gone"] = int(ts)
    out = []
    for a in found.values():
        ends = [t for t in (a["end"], a.pop("gone")) if t is not None]
        a["end"] = min(ends) if ends else None
        a["on"] = a["end"] is None or a["end"] > now
        if a["on"] or a["end"] > a["start"]:  # not one called off before it began
            out.append(a)
    return sorted(out, key=lambda a: a["start"], reverse=True)


_NEAR = area_strike.c.east * area_strike.c.east + area_strike.c.north * area_strike.c.north <= (
    NEAR_MI * NEAR_MI
)


def _strikes(
    conn: Connection, reading: Reading, start: int, end: int, zone: ZoneInfo
) -> list[tuple[int, int, float | None]]:
    """(time, new strikes, distance): one per strike of the network, or one for each archive row
    in which the station's day counter rose."""
    if reading.source == "strikes":
        s = area_strike.c
        return [
            (int(t), 1, round(math.hypot(e, n), 1))
            for t, e, n in conn.execute(
                select(s.ts, s.east, s.north).where(s.ts >= start, s.ts < end, _NEAR).order_by(s.ts)
            ).all()
        ]
    a = archive.c
    rows = conn.execute(
        select(a.ts, a.lightning_count, a.lightning_distance)
        .where(a.ts >= start - DAY, a.ts < end, a.lightning_count.is_not(None))
        .order_by(a.ts)
    ).all()
    out = []
    last: tuple[int, float] | None = None
    for ts, count, distance in rows:
        # the first count ever says nothing about when; after midnight the counter starts again
        if last is None:
            rise = 0.0
        elif count < last[1] or (
            ts - last[0] > JOINED and local_day(int(ts), zone) != local_day(last[0], zone)
        ):
            rise = count
        else:
            rise = count - last[1]
        last = (int(ts), count)
        if rise > 0 and ts >= start:
            out.append((int(ts), int(rise), distance))
    return out


def _steps(
    conn: Connection, reading: Reading, start: int, end: int, size: int, zone: ZoneInfo
) -> list[dict[str, Any]]:
    """The points of a day or a week: one per ``size`` seconds that has a value."""
    if reading.kind in ("strikes", "closest"):
        found: dict[int, dict[str, Any]] = {}
        for ts, n, far in _strikes(conn, reading, start, end, zone):
            at = found.setdefault(ts - ts % size, {"n": 0, "far": None})
            at["n"] += n
            if far is not None:
                at["far"] = far if at["far"] is None else min(far, at["far"])
        if reading.kind == "closest":
            return [
                {"ts": k + size // 2, "v": p["far"]}
                for k, p in found.items()
                if p["far"] is not None
            ]
        heard = select(archive.c.ts).where(
            archive.c.ts >= start, archive.c.ts < end, archive.c.lightning_count.is_not(None)
        )
        if reading.source == "strikes":
            hour = strike_hour.c.hour_ts
            heard = select(hour).where(hour >= start, hour < end)
        counted = conn.execute(heard).scalars()
        slots = sorted({int(t) - int(t) % size for t in counted} | set(found))
        return [{"ts": k + size // 2, "v": found.get(k, {"n": 0})["n"]} for k in slots]
    if reading.source != "station":
        steps: dict[int, list[float]] = {}
        for ts, x in _area(conn, reading, start, end, zone):
            steps.setdefault(ts - ts % size, []).append(x)
        return [{"ts": k + size // 2, "v": round(sum(x) / len(x), 3)} for k, x in steps.items()]
    a = archive.c
    columns = (a.wind_x, a.wind_y) if reading.kind == "direction" else (a[reading.name], a.ts)
    buckets: dict[int, list[Any]] = {}
    for row in conn.execute(
        select(a.ts, a.interval_s, a.coverage_s, *columns)
        .where(a.ts >= start - 3600, a.ts < end, columns[0].is_not(None))
        .order_by(a.ts)
    ).all():
        mid = int(row[0]) + int(row[1]) // 2
        if mid >= start:
            buckets.setdefault(mid - mid % size, []).append(row)
    out = []
    for k in sorted(buckets):
        rows = buckets[k]
        weight = sum(r[2] for r in rows) or None
        v: float | None
        if reading.kind == "direction":
            v = vector_mean_from_sums(
                sum(r[3] * r[2] for r in rows), sum(r[4] * r[2] for r in rows)
            )
        elif reading.kind == "peak":
            v = max(r[3] for r in rows)
        elif reading.kind == "total":
            v = sum(r[3] for r in rows)
        elif weight is None:
            v = sum(r[3] for r in rows) / len(rows)
        else:
            v = sum(r[3] * r[2] for r in rows) / weight
        if v is not None:
            out.append({"ts": k + size // 2, "v": round(v, 3)})
    return out


def _extremes(conn: Connection, name: str, start: int, end: int) -> list[tuple[float, int]]:
    """Every single reading of a period, and the low and high of imported hours: (value, time)."""
    value = func.json_extract(raw_reading.c.checked, f"$.{name}")
    found = [
        (float(v), int(t))
        for t, v in conn.execute(
            select(raw_reading.c.ts, value).where(
                raw_reading.c.ts >= start, raw_reading.c.ts <= end, value.is_not(None)
            )
        ).all()
        if v != 0 or name not in VOLTAGES
    ]
    h = import_hourly.c
    for t, lo, hi in conn.execute(
        select(h.hour_ts, h.min, h.max).where(h.obs == name, h.hour_ts >= start, h.hour_ts < end)
    ).all():
        found += [(float(v), int(t)) for v in (lo, hi) if v is not None]
    return found


def _by_day(
    conn: Connection, reading: Reading, days: Sequence[str], settings: Settings
) -> list[dict[str, Any]]:
    """One point per day, with its low and high where that means something; a day without a
    reading has ``v`` None."""
    out: dict[str, dict[str, Any]] = {d: {"day": d, "v": None} for d in days}
    start = day_bounds(days[0], settings.zone)[0]
    end = day_bounds(days[-1], settings.zone)[1]
    if reading.source == "strikes":  # the days that were listened to; the strikes are added below
        h = strike_hour.c.hour_ts
        for t in conn.execute(select(h).where(h >= start, h < end)).scalars():
            if reading.kind == "strikes":
                out[local_day(int(t), settings.zone)]["v"] = 0
    elif reading.source != "station":
        per: dict[str, list[tuple[float, int]]] = {}
        for ts, x in _area(conn, reading, start, end, settings.zone):
            per.setdefault(local_day(ts, settings.zone), []).append((x, ts))
        for day, found in per.items():
            (lo, lo_ts), (hi, hi_ts) = min(found), max(found, key=lambda p: (p[0], -p[1]))
            out[day] |= {"low": lo, "low_ts": lo_ts, "high": hi, "high_ts": hi_ts}
            out[day]["v"] = round(sum(x for x, _ in found) / len(found), 3)
        return list(out.values())
    d = daily_summary.c
    obs = {"direction": "wind_speed", "closest": "lightning_count", "strikes": "lightning_count"}
    station = conn.execute(
        select(daily_summary).where(
            d.obs == obs.get(reading.kind, reading.name),
            d.day >= days[0],
            d.day <= days[-1],
            d.count > 0,
        )
    ).mappings()
    for r in station if reading.source == "station" else ():
        p = out[r["day"]]
        if reading.kind == "direction":
            if r["xsum"] is not None:
                p["v"] = vector_mean_from_sums(r["xsum"], r["ysum"])
        elif reading.kind == "strikes":
            p["v"] = 0  # a day that was listened to; its strikes are added below
        elif reading.kind == "total":
            p["v"] = round(r["sum"], 2)
        elif reading.kind == "peak":
            p |= {"v": r["max"], "high_ts": r["max_ts"]}
        elif reading.kind == "mean":
            p |= {"low": r["min"], "low_ts": r["min_ts"], "high": r["max"], "high_ts": r["max_ts"]}
            p["v"] = round(r["wsum"] / r["sumtime"], 3) if r["sumtime"] else r["max"]
    if reading.kind in ("strikes", "closest"):
        for ts, n, far in _strikes(conn, reading, start, end, settings.zone):
            p = out[local_day(ts, settings.zone)]
            if reading.kind == "strikes":
                p["v"] = (p["v"] or 0) + n
            elif far is not None:
                p["v"] = far if p["v"] is None else min(p["v"], far)
    return list(out.values())


def history_view(
    settings: Settings, name: str, rng: str, back: int = 0, now: int | None = None
) -> dict[str, Any] | None:
    """One reading over one range, ``back`` ranges ago. None for a reading that was never
    recorded or is not known."""
    now = int(time.time()) if now is None else now
    reading = BY_NAME.get(name)
    if reading is None:
        return None
    zone = settings.zone
    today = datetime.fromtimestamp(now, zone).date()
    if reading.source == "nights" and rng == "24h":  # one value a night: a week at least
        rng = "7d"
    by_day = reading.kind in BARS or reading.source == "nights"
    span = RANGES[rng]
    with read_conn() as conn:
        firsts = _since(conn, zone)
        since = firsts.get(name)
        if since is None:
            return None
        back = min(back, (today - date.fromisoformat(since)).days // span + (span > 1))
        out: dict[str, Any] = {
            **_about(reading, settings),
            **_now(conn, reading, today.isoformat(), now, zone),
            "range": rng,
            "back": back,
            "since": since,
            "group_names": [
                {"name": r.name, "label": label(r, settings)}
                for r in ALL
                if r.group == reading.group and r.name in firsts
            ],
        }
        low = high = None
        if rng == "24h" or (rng == "7d" and not by_day):
            fine = reading.kind not in BARS and reading.source in ("station", "strikes")
            size = 300 if rng == "24h" and fine else 3600
            end = now
            start = end - span * DAY
            if back:  # the time before: whole calendar days
                last = today - timedelta(days=back * span)
                start = day_bounds((last - timedelta(days=span - 1)).isoformat(), zone)[0]
                end = day_bounds(last.isoformat(), zone)[1]
            elif reading.kind in BARS:  # whole clock hours, the last one still running
                start = end - end % 3600 - 23 * 3600
            points = _steps(conn, reading, start, end, size, zone)
            out |= {"by": "time", "start": start, "end": end, "step": size}
            first_day = local_day(start, zone)
            if reading.kind in ("mean", "peak"):
                if reading.source == "station":
                    found = _extremes(conn, name, start, end - 1 if back else end)
                else:
                    found = [(x, t) for t, x in _area(conn, reading, start, end, zone)]
                if found:
                    v, t = min(found, key=lambda p: (p[0], p[1]))
                    low = {"v": v, "ts": t}
                    v, t = max(found, key=lambda p: (p[0], -p[1]))
                    high = {"v": v, "ts": t}
        else:
            last = today - timedelta(days=back * span)
            first = last - timedelta(days=span - 1)
            if rng in ("30d", "1y"):  # no empty months before the record began
                recorded = date.fromisoformat(since)
                first = max(first, min(recorded, last - timedelta(days=MIN_DAYS - 1)))
            days = [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)]
            points = _by_day(conn, reading, days, settings)
            out |= {"by": "day", "start": days[0], "end": days[-1]}
            first_day = days[0]
            lows = [(p["low"], p["low_ts"]) for p in points if p.get("low") is not None]
            highs = [(p["high"], p["high_ts"]) for p in points if p.get("high") is not None]
            if reading.kind == "peak":
                highs = [(p["v"], p["high_ts"]) for p in points if p["v"] is not None]
            if lows:
                v, t = min(lows)
                low = {"v": v, "ts": t}
            if highs:
                v, t = max(highs, key=lambda p: (p[0], -p[1]))
                high = {"v": v, "ts": t}
    seen = [p for p in points if p["v"] is not None]
    values = [p["v"] for p in seen]
    out |= {
        "points": points,
        "low": low if reading.kind == "mean" else None,
        "high": high,
        "average": round(sum(values) / len(values), 3)
        if values and reading.kind == "mean"
        else None,
        "total": round(sum(values), 2) if values and reading.kind in BARS else None,
        "most": max(seen, key=lambda p: p["v"]) if seen and reading.kind in BARS else None,
        "closest": min(seen, key=lambda p: p["v"]) if seen and reading.kind == "closest" else None,
        "older": first_day > since,
    }
    return out
