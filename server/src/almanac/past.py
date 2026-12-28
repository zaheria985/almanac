"""The past-weather page (eight tabs) and its read-only
JSON endpoints, /api/v1/past/<tab>.

Every figure carries its source: "station" (YOUR STATION, from the station start date,
the app's own tables) or "area" (AREA HISTORY, NOAA daily summaries, almanac/area.py). Nothing
is blended: a day before the station started comes only from area history and says so; a station
day with no readings is a gap, never filled from the area.
"""

import json
import statistics
import time
from datetime import date, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy import func, select, text
from sqlalchemy.engine import Connection

from . import area, forecast, history, predict, weather
from .archive import day_bounds, local_day, with_station_start
from .config import Settings
from .db import get_state, read_conn
from .fields import EXTRA_TEMPS
from .models import archive, daily_summary, import_hourly, raw_reading
from .page import STATIC_DIR

DAY = 86400
GDD_BASE = 50.0
CHILL = (32.0, 45.0)
PART_DAY = 0.9  # a finished day whose outdoor readings cover less of it than this is a part day
TRENDS = ("24h", "7d", "30d", "ytd", "5y")


def _r(v: float | None, n: int = 1) -> float | None:
    return None if v is None else round(float(v), n)


def _today(settings: Settings, now: int) -> date:
    return datetime.fromtimestamp(now, settings.zone).date()


def _years_back(day: date, years: int) -> date:
    """The same date some years earlier; 29 Feb falls back to 28 Feb."""
    try:
        return day.replace(year=day.year - years)
    except ValueError:
        return day.replace(year=day.year - years, day=28)


# ---------------------------------------------------------------- station helpers


def _started(settings: Settings) -> Settings:
    """Settings whose station_start is the first day with outdoor readings."""
    with read_conn() as conn:
        return with_station_start(conn, settings)


def station_days(conn: Connection, first: date, last: date) -> dict[str, dict[str, Any]]:
    """Per local day: high, low (+ times), rain, peak gust (+ direction), average humidity,
    average wind, coldest feels-like, from the daily summaries. Only days that have readings.
    ``covered_s``: the seconds its outdoor readings stand for. ``rain_catchup``: the part of its
    rain that was counted after a gap and may have fallen the day before."""
    rows = conn.execute(
        select(daily_summary).where(
            daily_summary.c.day >= first.isoformat(),
            daily_summary.c.day <= last.isoformat(),
            daily_summary.c.obs.in_(
                [
                    "out_temp",
                    "rain",
                    "rain_catchup",
                    "wind_gust",
                    "out_humidity",
                    "wind_speed",
                    "feels_like",
                ]
            ),
        )
    ).mappings()
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        if not r["count"]:
            continue
        d = out.setdefault(r["day"], {"day": r["day"], "source": r["source"]})
        avg = r["wsum"] / r["sumtime"] if r["sumtime"] else None
        o = r["obs"]
        if o == "out_temp":
            d.update(
                high=r["max"], high_ts=r["max_ts"], low=r["min"], low_ts=r["min_ts"], avg=_r(avg)
            )
            d["covered_s"] = round(r["sumtime"] or 0)
        elif o == "rain":
            d["rain"] = _r(r["sum"], 2)
        elif o == "rain_catchup":
            d["rain_catchup"] = _r(r["sum"], 2)
        elif o == "wind_gust":
            d.update(
                gust=r["max"],
                gust_ts=r["max_ts"],
                gust_dir=r["max_dir"],
                gust_dir_name=weather.compass_name(r["max_dir"]),
            )
        elif o == "out_humidity":
            d["humidity"] = _r(avg, 0)
        elif o == "wind_speed":
            d["wind"] = _r(avg)
        elif o == "feels_like":
            d.update(feels_min=r["min"], feels_min_ts=r["min_ts"])
    return out


def part_days(days: dict[str, dict[str, Any]], today: date, zone: ZoneInfo) -> list[dict[str, Any]]:
    """The finished days with readings for under PART_DAY of the day, newest first: their high,
    low and gust are only those of the hours that were read."""
    out = []
    for day in sorted(days, reverse=True):
        if day >= today.isoformat() or "covered_s" not in days[day]:
            continue
        a, b = day_bounds(day, zone)
        share = days[day]["covered_s"] / (b - a)
        if share < PART_DAY:
            out.append({"day": day, "coverage": round(share, 3)})
    return out


def header(conn: Connection, settings: Settings, now: int) -> dict[str, Any]:
    settings = with_station_start(conn, settings)
    today = _today(settings, now)
    sdays = station_days(conn, settings.start_day, today)
    prim = area.coverage(area.days(conn, settings.area_primary))
    cross = area.coverage(area.days(conn, settings.area_crosscheck))
    years = None
    if prim.get("rows"):
        years = int(prim["last"][:4]) - int(prim["first"][:4]) + 1
    return {
        "today": today.isoformat(),
        "station": {
            "since": settings.start_day.isoformat(),
            "days": len(sdays),
            "first_day": min(sdays) if sdays else None,
        },
        "area": {
            "primary": {
                "id": settings.area_primary,
                "name": area.station_name(settings, settings.area_primary),
                **prim,
            },
            "crosscheck": {
                "id": settings.area_crosscheck,
                "name": area.station_name(settings, settings.area_crosscheck),
                **cross,
            },
            "years": years,
            "normals": list(area.NORMALS),
        },
        "place": settings.place_name,
        "tz": settings.tz,
        "frost": area.FROST,
    }


# ---------------------------------------------------------------- Today in context


def diurnal(hour: float) -> float:
    """Share of the way from the day's low to its high at a local hour: 0 at 7 am, 1 at 3 pm,
    easing back overnight (the shape used to spread a daily high and low over the
    day). Only for drawing the history band and the normal line."""
    import math

    if 7 <= hour <= 15:
        return 0.5 - 0.5 * math.cos(math.pi * (hour - 7) / 8)
    t = ((hour - 15) % 24) / 16
    return 0.5 + 0.5 * math.cos(math.pi * t)


def context(settings: Settings, now: int | None = None) -> dict[str, Any]:
    now = int(time.time()) if now is None else now
    zone = settings.zone
    with read_conn() as conn:
        rows = area.days(conn, settings.area_primary)
        status: dict[str, Any] = get_state(conn, "fetch_status") or {}
        hourly = forecast.latest(conn, "hourly")
        grid = forecast.latest(conn, "grid")
        evening = predict.current_night(now, settings)
        hist = predict.history(conn, evening)
    norm = area.normals(rows) if rows else []
    state = forecast.freshness(
        hourly[0] if hourly else None,
        status.get("hourly", {}).get("error_ts"),
        now,
        settings.forecast_old_after,
        settings.forecast_unavailable_after,
    )
    usable = hourly is not None and state["state"] != "unavailable"
    periods = [h for h in hourly[1]["periods"] if h["end"] > now] if usable and hourly else []
    # the sky cover has its own fetch, which can fail alone: too old for the page is not used
    fresh = grid is not None and now - grid[0] <= settings.forecast_unavailable_after
    sky: dict[str, float] = grid[1]["sky"] if usable and grid and fresh else {}
    offsets: dict[int, float] = {}
    for k in range(3):
        ev = evening + timedelta(days=k)
        p = predict.predict_night(ev, periods, sky, hist, settings, now)
        if p is not None and p["offset_basis"] != predict.UNADJUSTED:  # no yard line until learned
            offsets[k] = p["offset"]
    windows = {k: predict.night_window(evening + timedelta(days=k), settings) for k in offsets}
    start_hour = now - now % 3600
    hours = []
    for i in range(37):
        ts = start_hour + i * 3600
        local = datetime.fromtimestamp(ts, zone)
        f = diurnal(local.hour + local.minute / 60)
        n = norm[area._doy(local.date().isoformat())] if norm else None
        period = next((h for h in periods if h["start"] <= ts < h["end"]), None)
        temp = period["temp"] if period else None
        yard = None
        for k, (a, b) in windows.items():
            if temp is not None and a <= ts < b:
                yard = round(temp - offsets[k], 1)

        def mix(lo: Any, hi: Any, f: float = f) -> float | None:
            return None if lo is None or hi is None else round(lo + (hi - lo) * f, 1)

        hours.append(
            {
                "ts": ts,
                "temp": temp,
                "yard": yard,
                "normal": mix(n["low"], n["high"]) if n else None,
                "p10": mix(n["low_p10"], n["high_p10"]) if n else None,
                "p90": mix(n["low_p90"], n["high_p90"]) if n else None,
            }
        )
    return {
        "now": now,
        "forecast": state,
        "hours": hours,
        "area_years": list(area.NORMALS) if norm else None,
        "station": area.station_name(settings, settings.area_primary),
    }


# ---------------------------------------------------------------- Any day


def _notes(r: dict[str, Any], rec: dict[str, Any]) -> str:
    words = []
    hi, lo = rec.get("high"), rec.get("low")
    if hi and r["tmax"] is not None and r["tmax"] >= hi["value"]:
        words.append("record warm")
    if lo and r["tmin"] is not None and r["tmin"] <= lo["value"]:
        words.append("record cold")
    if r["snow"]:
        words.append("snow")
    if r["prcp"] is not None and r["prcp"] >= 1.0:
        words.append("heavy rain")
    elif r["prcp"] is not None and r["prcp"] >= area.WET:
        words.append("rain")
    if r["tmin"] is not None and r["tmin"] <= area.FROST and "record cold" not in words:
        words.append("frost")
    return ", ".join(words)


def day_view(settings: Settings, day: date, now: int | None = None) -> dict[str, Any]:
    now = int(time.time()) if now is None else now
    settings = _started(settings)
    zone = settings.zone
    with read_conn() as conn:
        prim = area.days(conn, settings.area_primary)
        cross = area.days(conn, settings.area_crosscheck)
        st = station_days(conn, day, day).get(day.isoformat())
        curve: list[list[Any]] = []
        sunshine = None
        coverage = None
        if st is not None:
            a, b = day_bounds(day.isoformat(), zone)
            rows = conn.execute(
                select(
                    archive.c.ts,
                    archive.c.interval_s,
                    archive.c.out_temp,
                    archive.c.solar_radiation,
                    archive.c.coverage_s,
                )
                .where(archive.c.ts >= a, archive.c.ts < b)
                .order_by(archive.c.ts)
            ).all()
            curve = [[int(t) + int(i) // 2, _r(v)] for t, i, v, _s, _c in rows if v is not None]
            # outdoor readings only: the gateway also reports indoor values on its own
            cov = sum(float(c) for _t, _i, v, _s, c in rows if v is not None)
            coverage = round(min(1.0, cov / max(1, min(b, now) - a)), 3)
            if settings.latitude is not None and settings.longitude is not None:
                sunshine = weather.sunshine_hours(
                    [(int(t), s) for t, _i, _v, s, _c in rows],
                    settings.latitude,
                    settings.longitude,
                    cap=3600,
                )
    key = day.isoformat()
    a_row = next((r for r in prim if r["day"] == key), None)
    c_row = next((r for r in cross if r["day"] == key), None)
    norm = area.normals(prim)[area._doy(key)] if prim else None
    rec = area.date_records(prim, day.month, day.day) if prim else {"high": None, "low": None}
    years = []
    if prim:
        by_day = {r["day"]: r for r in prim}
        for y in range(day.year - 1, day.year - 6, -1):
            try:
                k = date(y, day.month, day.day).isoformat()
            except ValueError:
                continue
            r = by_day.get(k)
            years.append(
                {
                    "year": y,
                    "high": r["tmax"],
                    "low": r["tmin"],
                    "rain": r["prcp"],
                    "snow": r["snow"],
                    "note": _notes(r, rec),
                }
                if r
                else {
                    "year": y,
                    "high": None,
                    "low": None,
                    "rain": None,
                    "snow": None,
                    "note": "no record",
                }
            )
    if st is not None:
        st = {
            **st,
            "sunshine": _r(sunshine),
            "coverage": coverage,
            "curve": curve,
            "frost": st.get("low") is not None and st["low"] <= area.FROST,
        }
    return {
        "date": key,
        "before_station": day < settings.start_day,
        "station_since": settings.start_day.isoformat(),
        "station": st,
        "area_day": None
        if a_row is None
        else {
            **a_row,
            "source": "area",
            "station": area.station_name(settings, settings.area_primary),
        },
        "crosscheck_day": None
        if c_row is None
        else {**c_row, "station": area.station_name(settings, settings.area_crosscheck)},
        "history": {
            "normal_high": norm["high"] if norm else None,
            "normal_low": norm["low"] if norm else None,
            "rain": norm["rain"] if norm else None,
            "rain_share": norm["rain_share"] if norm else None,
            "record_high": rec["high"],
            "record_low": rec["low"],
            "years": years,
            "station": area.station_name(settings, settings.area_primary),
        },
    }


# ---------------------------------------------------------------- Records


def _station_dry_spell(days: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    rows = [{"day": d, "prcp": v.get("rain")} for d, v in sorted(days.items())]
    return area.dry_spell(rows)


def records(settings: Settings, now: int | None = None) -> dict[str, Any]:
    now = int(time.time()) if now is None else now
    settings = _started(settings)
    today = _today(settings, now)
    with read_conn() as conn:
        sd = station_days(conn, settings.start_day, today)
        prim = area.days(conn, settings.area_primary)
        cross = {r["day"]: r for r in area.days(conn, settings.area_crosscheck)}
    st: dict[str, Any] = {"days": len(sd)}
    if sd:
        hi = max(
            (d for d in sd.values() if d.get("high") is not None),
            key=lambda d: d["high"],
            default=None,
        )
        lo = min(
            (d for d in sd.values() if d.get("low") is not None),
            key=lambda d: d["low"],
            default=None,
        )
        gust = max(
            (d for d in sd.values() if d.get("gust") is not None),
            key=lambda d: d["gust"],
            default=None,
        )
        # rain counted after a gap may have fallen the day before: it does not make a record
        wet = max(
            (d for d in sd.values() if (d.get("rain") or 0.0) > d.get("rain_catchup", 0.0)),
            key=lambda d: d["rain"] - d.get("rain_catchup", 0.0),
            default=None,
        )
        feels = min(
            (d for d in sd.values() if d.get("feels_min") is not None),
            key=lambda d: d["feels_min"],
            default=None,
        )
        st["high"] = hi and {"value": hi["high"], "ts": hi["high_ts"], "day": hi["day"]}
        st["low"] = lo and {"value": lo["low"], "ts": lo["low_ts"], "day": lo["day"]}
        st["gust"] = gust and {
            "value": gust["gust"],
            "ts": gust["gust_ts"],
            "day": gust["day"],
            "dir_name": gust["gust_dir_name"],
        }
        st["wettest"] = wet and {
            "value": _r(wet["rain"] - wet.get("rain_catchup", 0.0), 2),
            "day": wet["day"],
        }
        st["feels"] = feels and {
            "value": feels["feels_min"],
            "ts": feels["feels_min_ts"],
            "day": feels["day"],
        }
        part = {p["day"] for p in part_days(sd, today, settings.zone)}
        for key in ("high", "low", "gust", "wettest", "feels"):
            if st[key]:
                st[key]["part_day"] = st[key]["day"] in part
        spell = _station_dry_spell(sd)
        if spell:
            spell["going"] = spell["end"] == max(d for d, v in sd.items() if "rain" in v)
        st["dry_spell"] = spell
        season = date(today.year if today.month >= 7 else today.year - 1, 7, 1)
        frosts = sorted(
            d
            for d, v in sd.items()
            if d >= season.isoformat() and v.get("low") is not None and v["low"] <= area.FROST
        )
        st["first_fall_frost"] = frosts[0] if frosts else None
        # did the area have its first fall frost before the station started?
        area_first = next(
            (
                r["day"]
                for r in prim
                if season.isoformat() <= r["day"] < settings.start_day.isoformat()
                and r["tmin"] is not None
                and r["tmin"] <= area.FROST
            ),
            None,
        )
        st["started_after_area_frost"] = area_first
        spring = sorted(
            d
            for d, v in sd.items()
            if d >= f"{today.year}-01-01"
            and d < f"{today.year}-07-01"
            and v.get("low") is not None
            and v["low"] <= area.FROST
        )
        st["last_spring_frost"] = spring[-1] if spring and today.month >= 7 else None
    ar: dict[str, Any] = {"rows": len(prim)}
    if prim:
        ar.update(area.extremes(prim))
        ar.update(area.frost_dates(prim))
        # the cross-check station on the same day, so an odd-looking extreme can be judged
        for key, name in (("high", "tmax"), ("low", "tmin"), ("wettest", "prcp")):
            if ar.get(key):
                c = cross.get(ar[key]["day"])
                ar[key]["cross"] = None if c is None else c[name]
        ar["cross_station"] = area.station_name(settings, settings.area_crosscheck)
        ar["first"], ar["last"] = prim[0]["day"], prim[-1]["day"]
        ar["station"] = area.station_name(settings, settings.area_primary)
    return {
        "station": st,
        "area": ar,
        "since": settings.start_day.isoformat(),
        "frost": area.FROST,
    }


# ---------------------------------------------------------------- Trends


def hourly_table(conn: Connection, settings: Settings, day: date) -> list[dict[str, Any]]:
    """One row per local hour: readings, average, high, low, rain, average wind, peak gust and
    its direction. From the minute readings where there are some; for hours imported from Home
    Assistant, from its hourly low/average/high, marked as such. An hour with neither
    is a gap (no row)."""
    zone = settings.zone
    a, b = day_bounds(day.isoformat(), zone)
    raw = conn.execute(
        select(raw_reading.c.ts, raw_reading.c.checked)
        .where(raw_reading.c.ts >= a, raw_reading.c.ts < b)
        .order_by(raw_reading.c.ts)
    ).all()
    by_hour: dict[int, list[dict[str, Any]]] = {}
    for ts, checked in raw:
        h = int(ts) - (int(ts) - a) % 3600
        by_hour.setdefault(h, []).append(json.loads(checked))
    imp = conn.execute(
        select(import_hourly).where(import_hourly.c.hour_ts >= a, import_hourly.c.hour_ts < b)
    ).mappings()
    hours_imp: dict[int, dict[str, Any]] = {}
    for r in imp:
        hours_imp.setdefault(int(r["hour_ts"]), {})[r["obs"]] = dict(r)
    rain_rows = conn.execute(
        select(archive.c.ts, archive.c.rain).where(archive.c.ts >= a, archive.c.ts < b)
    ).all()
    rain_by_hour: dict[int, float] = {}
    for ts, rain in rain_rows:
        if rain is not None:
            h = int(ts) - (int(ts) - a) % 3600
            rain_by_hour[h] = rain_by_hour.get(h, 0.0) + float(rain)
    out = []
    for h in sorted(set(by_hour) | set(hours_imp)):
        if h in by_hour:
            vals = by_hour[h]
            temps = [v["out_temp"] for v in vals if v.get("out_temp") is not None]
            winds = [v["wind_speed"] for v in vals if v.get("wind_speed") is not None]
            gusts = [
                (v["wind_gust"], v.get("wind_dir")) for v in vals if v.get("wind_gust") is not None
            ]
            g = max(gusts, key=lambda x: x[0]) if gusts else None
            out.append(
                {
                    "ts": h,
                    "kind": "station",
                    "obs": len(vals),
                    "avg": _r(statistics.fmean(temps)) if temps else None,
                    "high": max(temps) if temps else None,
                    "low": min(temps) if temps else None,
                    "rain": _r(rain_by_hour.get(h), 2),
                    "wind": _r(statistics.fmean(winds)) if winds else None,
                    "gust": None if g is None else g[0],
                    "gust_dir_name": None if g is None else weather.compass_name(g[1]),
                }
            )
        else:
            o = hours_imp[h]
            t, w, gu = o.get("out_temp", {}), o.get("wind_speed", {}), o.get("wind_gust", {})
            out.append(
                {
                    "ts": h,
                    "kind": "ha_hourly",
                    "obs": None,
                    "avg": _r(t.get("mean")),
                    "high": t.get("max"),
                    "low": t.get("min"),
                    "rain": _r(rain_by_hour.get(h), 2),
                    "wind": _r(w.get("mean")),
                    "gust": gu.get("max"),
                    "gust_dir_name": None,
                }
            )
    return out


def trends(
    settings: Settings, rng: str, day: date | None = None, now: int | None = None
) -> dict[str, Any]:
    now = int(time.time()) if now is None else now
    settings = _started(settings)
    zone = settings.zone
    today = _today(settings, now)
    out: dict[str, Any] = {"range": rng, "now": now, "since": settings.start_day.isoformat()}
    with read_conn() as conn:
        if rng in ("24h", "7d"):
            span = DAY if rng == "24h" else 7 * DAY
            start = now - span
            rows = conn.execute(
                select(
                    archive.c.ts,
                    archive.c.interval_s,
                    archive.c.out_temp,
                    archive.c.wind_speed,
                    archive.c.wind_gust,
                    archive.c.wind_dir,
                )
                .where(archive.c.ts >= start - 3600, archive.c.ts < now)
                .order_by(archive.c.ts)
            ).all()
            buckets: dict[int, list[Any]] = {}
            size = 300 if rng == "24h" else 3600
            for t, i, temp, wind, gust, wdir in rows:
                mid = int(t) + int(i) // 2
                if mid < start:
                    continue
                k = mid - mid % size
                buckets.setdefault(k, []).append((temp, wind, gust, wdir))
            pts = []
            for k in sorted(buckets):
                b = buckets[k]
                temps = [x[0] for x in b if x[0] is not None]
                winds = [x[1] for x in b if x[1] is not None]
                gusts = [(x[2], x[3]) for x in b if x[2] is not None]
                if not temps and not winds and not gusts:
                    continue
                g = max(gusts, key=lambda x: x[0]) if gusts else None
                pts.append(
                    {
                        "ts": k + size // 2,
                        "temp": _r(statistics.fmean(temps)) if temps else None,
                        "wind": _r(statistics.fmean(winds)) if winds else None,
                        "gust": None if g is None else g[0],
                        "gust_dir_name": None if g is None else weather.compass_name(g[1]),
                    }
                )
            out.update(kind="hours", start=start, end=now, step=size, points=pts)
            first = datetime.fromtimestamp(start, zone).date()
            sd = station_days(conn, first, today)
            out["days"] = [
                {"day": k, "rain": sd.get(k, {}).get("rain"), "source": "station"}
                for k in (
                    (first + timedelta(days=i)).isoformat() for i in range((today - first).days + 1)
                )
            ]
        else:
            if rng == "30d":
                first = today - timedelta(days=29)
            elif rng == "ytd":
                first = date(today.year, 1, 1)
            else:
                first = _years_back(today, 5)
            sd = station_days(conn, max(first, settings.start_day), today)
            prim = area.days(conn, settings.area_primary)
            days_out = []
            d = first
            by_day = {r["day"]: r for r in prim}
            while d <= today:
                key = d.isoformat()
                if d < settings.start_day:
                    r = by_day.get(key)
                    days_out.append(
                        {
                            "day": key,
                            "source": "area",
                            "high": r["tmax"] if r else None,
                            "low": r["tmin"] if r else None,
                            "rain": r["prcp"] if r else None,
                        }
                    )
                else:
                    v = sd.get(key, {})
                    days_out.append(
                        {
                            "day": key,
                            "source": "station",
                            "high": v.get("high"),
                            "low": v.get("low"),
                            "rain": v.get("rain"),
                            "wind": v.get("wind"),
                            "gust": v.get("gust"),
                            "gust_dir_name": v.get("gust_dir_name"),
                        }
                    )
                d += timedelta(days=1)
            out.update(
                kind="days",
                start=first.isoformat(),
                end=today.isoformat(),
                # the day to mark as the station's first; None when it is outside the range
                station_starts=settings.start_day.isoformat()
                if first <= settings.start_day <= today
                else None,
                part_days=part_days(sd, today, zone),
                days=days_out,
                area_station=area.station_name(settings, settings.area_primary),
            )
        sdays = station_days(conn, settings.start_day, today)
        table_day = day
        if table_day is None:
            done = sorted(k for k in sdays if k < today.isoformat())
            table_day = date.fromisoformat(done[-1]) if done else today
        out["table_day"] = table_day.isoformat()
        out["table"] = hourly_table(conn, settings, table_day)
        out["station_days"] = len(sdays)
    return out


# ---------------------------------------------------------------- Calendar and rain by year


def _year_arrays(rows: list[dict[str, Any]], name: str) -> dict[int, list[Any]]:
    out: dict[int, list[Any]] = {}
    for r in rows:
        d = date.fromisoformat(r["day"])
        arr = out.setdefault(d.year, [None] * 366)
        arr[d.timetuple().tm_yday - 1] = r[name]
    return out


def calendar(settings: Settings, now: int | None = None) -> dict[str, Any]:
    now = int(time.time()) if now is None else now
    settings = _started(settings)
    today = _today(settings, now)
    with read_conn() as conn:
        prim = area.days(conn, settings.area_primary)
        sd = station_days(conn, settings.start_day, today)
    highs, rains = _year_arrays(prim, "tmax"), _year_arrays(prim, "prcp")
    st_rows = [{"day": k, "high": v.get("high"), "rain": v.get("rain")} for k, v in sd.items()]
    st_highs, st_rains = _year_arrays(st_rows, "high"), _year_arrays(st_rows, "rain")
    empty: list[Any] = [None] * 366
    st_years = [
        {"year": y, "high": st_highs.get(y, empty), "rain": st_rains.get(y, empty)}
        for y in sorted({*st_highs, today.year})
    ]
    years = sorted(highs)
    return {
        "years": [{"year": y, "high": highs[y], "rain": rains.get(y)} for y in years],
        "station": {
            **st_years[-1],  # this year; "years" has every year the station has days in
            "years": st_years,
            "since": settings.start_day.isoformat(),
            "days": len(sd),
            "part_days": part_days(sd, today, settings.zone),
        },
        "area_station": area.station_name(settings, settings.area_primary),
        "last_area_day": prim[-1]["day"] if prim else None,
    }


def rain_years(settings: Settings, now: int | None = None) -> dict[str, Any]:
    """Running rain total per calendar year (area gauge). Missing days add nothing and are
    counted; a year with more than 5% of its days missing is drawn but not ranked."""
    now = int(time.time()) if now is None else now
    settings = _started(settings)
    today = _today(settings, now)
    with read_conn() as conn:
        prim = area.days(conn, settings.area_primary)
        sd = station_days(conn, settings.start_day, today)
    per: dict[int, list[Any]] = {}
    present: dict[int, int] = {}
    for r in prim:
        d = date.fromisoformat(r["day"])
        arr = per.setdefault(d.year, [None] * 366)
        if r["prcp"] is not None:
            arr[d.timetuple().tm_yday - 1] = r["prcp"]
            present[d.year] = present.get(d.year, 0) + 1
    years: list[dict[str, Any]] = []
    for y in sorted(per):
        acc, cum = 0.0, []
        last = max((i for i, v in enumerate(per[y]) if v is not None), default=-1)
        for i in range(last + 1):
            acc += per[y][i] or 0.0
            cum.append(round(acc, 2))
        length = 366 if y % 4 == 0 and (y % 100 != 0 or y % 400 == 0) else 365
        complete = y < today.year and present.get(y, 0) >= 0.95 * length
        years.append(
            {
                "year": y,
                "cum": cum,
                "total": round(acc, 2),
                "complete": complete,
                "missing": (length if y < today.year else last + 1) - present.get(y, 0),
            }
        )
    ranked = [y for y in years if y["complete"]]
    wettest = max(ranked, key=lambda y: y["total"], default=None)
    driest = min(ranked, key=lambda y: y["total"], default=None)
    norm = area.normals(prim) if prim else []
    ncum, acc = [], 0.0
    for n in norm:
        acc += n["rain"] or 0.0
        ncum.append(round(acc, 2))
    st_total = sum(v.get("rain") or 0.0 for v in sd.values())
    return {
        "years": years,
        "wettest": wettest and wettest["year"],
        "driest": driest and driest["year"],
        "normal": ncum,
        "normals": list(area.NORMALS),
        "this_year": today.year,
        "last_area_day": prim[-1]["day"] if prim else None,
        "station": {
            "since": settings.start_day.isoformat(),
            "days": len(sd),
            "rain": round(st_total, 2) if sd else None,
        },
        "area_station": area.station_name(settings, settings.area_primary),
    }


# ---------------------------------------------------------------- Normals and seasons


def _gdd(hi: float | None, lo: float | None) -> float | None:
    if hi is None or lo is None:
        return None
    return max(0.0, (hi + lo) / 2 - GDD_BASE)


def frost_nights(conn: Connection, first: date, zone: ZoneInfo) -> int:
    """Station nights (noon to noon, dated by their morning) from ``first`` with a temperature at
    or below area.FROST: from the archive, Home Assistant's hourly lows and the days' own lows.
    By night, not by day: one cold night has a low on both sides of midnight."""
    start = day_bounds(first.isoformat(), zone)[0]
    cold = [
        *conn.execute(
            select(archive.c.ts).where(archive.c.ts >= start, archive.c.out_temp <= area.FROST)
        ).scalars(),
        *conn.execute(
            select(import_hourly.c.hour_ts).where(
                import_hourly.c.hour_ts >= start,
                import_hourly.c.obs == "out_temp",
                import_hourly.c.min <= area.FROST,
            )
        ).scalars(),
        *conn.execute(
            select(daily_summary.c.min_ts).where(
                daily_summary.c.day >= first.isoformat(),
                daily_summary.c.obs == "out_temp",
                daily_summary.c.min <= area.FROST,
            )
        ).scalars(),
    ]
    return len({local_day(int(t) + DAY // 2, zone) for t in cold})


def seasons(
    conn: Connection, settings: Settings, prim: list[dict[str, Any]], today: date
) -> dict[str, Any]:
    start = settings.start_day
    season = date(today.year if today.month >= 10 else today.year - 1, 10, 1)
    sd = station_days(conn, min(season, date(today.year, 1, 1)), today)
    by_day = {r["day"]: r for r in prim}

    def area_count(a: date, b: date, test: Any) -> tuple[int, int]:
        n = seen = 0
        d = a
        while d <= b:
            r = by_day.get(d.isoformat())
            if r is not None:
                v = test(r)
                if v is not None:
                    seen += 1
                    n += v
            d += timedelta(days=1)
        return n, seen

    def frost(r: dict[str, Any]) -> int | None:
        return None if r["tmin"] is None else int(r["tmin"] <= area.FROST)

    # frost nights since 1 Oct: area until the day before the station, station from its start
    area_end = min(today, start - timedelta(days=1))
    fa, fa_seen = area_count(season, area_end, frost) if area_end >= season else (0, 0)
    fs = frost_nights(conn, max(season, start), settings.zone)
    # normal by now: mean over the normals years, 1 Oct to today's date
    lo_y, hi_y = area.NORMALS
    counts = []
    gdd_norm = []
    for y in range(lo_y, hi_y + 1):
        s0 = date(y, 10, 1) if season.year == today.year else date(y - 1, 10, 1)
        try:
            e0 = date(y, today.month, today.day)
        except ValueError:
            e0 = date(y, today.month, 28)
        n, seen = area_count(s0, e0, frost)
        length = (e0 - s0).days + 1
        if length > 0 and seen >= 0.9 * length:
            counts.append(n)
        g, gseen = area_count(date(y, 1, 1), e0, lambda r: _gdd(r["tmax"], r["tmin"]))
        if gseen >= 0.9 * ((e0 - date(y, 1, 1)).days + 1):
            gdd_norm.append(g)
    # chill hours 32-45 °F: only the station has hourly temperatures
    a0 = day_bounds(max(season, start).isoformat(), settings.zone)[0]
    chill_s = conn.execute(
        select(func.sum(archive.c.coverage_s)).where(
            archive.c.ts >= a0, archive.c.out_temp >= CHILL[0], archive.c.out_temp <= CHILL[1]
        )
    ).scalar()
    # growing degree days since 1 Jan: area until the station started, then the station
    jan1 = date(today.year, 1, 1)
    ga, _ = area_count(jan1, area_end, lambda r: _gdd(r["tmax"], r["tmin"]))
    gs = sum(
        _gdd(v.get("high"), v.get("low")) or 0.0
        for k, v in sd.items()
        if k >= max(start, jan1).isoformat()
    )
    return {
        "season_start": season.isoformat(),
        "station_start": start.isoformat(),
        "area_until": area_end.isoformat() if area_end >= season else None,
        "frost": {
            "area": fa,
            "area_days": fa_seen,
            "station": fs,
            "total": fa + fs,
            "normal": _r(statistics.fmean(counts), 0) if counts else None,
            "normal_years": len(counts),
        },
        "chill": {"station": _r((chill_s or 0) / 3600, 0), "area": None, "normal": None},
        "gdd": {
            "area": round(ga),
            "area_until": area_end.isoformat() if area_end >= jan1 else None,
            "station": round(gs),
            "total": round(ga + gs),
            "normal": _r(statistics.fmean(gdd_norm), 0) if gdd_norm else None,
            "normal_years": len(gdd_norm),
            "year": today.year,
        },
        "frost_f": area.FROST,
    }


def normals_view(
    settings: Settings, month: int | None = None, day: int | None = None, now: int | None = None
) -> dict[str, Any]:
    now = int(time.time()) if now is None else now
    settings = _started(settings)
    today = _today(settings, now)
    month, day = month or today.month, day or today.day
    with read_conn() as conn:
        prim = area.days(conn, settings.area_primary)
        sea = seasons(conn, settings, prim, today)
        sdays = len(station_days(conn, settings.start_day, today))
    norm = area.normals(prim) if prim else []
    n = norm[area.doy_of(month, day)] if norm else None
    rec = area.date_records(prim, month, day) if prim else {"high": None, "low": None}
    return {
        "months": area.monthly_normals(norm) if norm else [],
        "month": month,
        "day": day,
        "today_doy": today.timetuple().tm_yday,
        "detail": {
            "normal_high": n and n["high"],
            "normal_low": n and n["low"],
            "rain": n and n["rain"],
            "rain_share": n and n["rain_share"],
            "record_high": rec["high"],
            "record_low": rec["low"],
        },
        "seasons": sea,
        "normals": list(area.NORMALS),
        "station_days": sdays,
        "area_station": area.station_name(settings, settings.area_primary),
    }


def today_normal(settings: Settings, day: date) -> dict[str, Any] | None:
    """Normal high and low for one date (the weather page's "vs normal" line)."""
    with read_conn() as conn:
        prim = area.days(conn, settings.area_primary)
    if not prim:
        return None
    n = area.normals(prim)[area._doy(day.isoformat())]
    return {"high": n["high"], "low": n["low"]}


# ---------------------------------------------------------------- Station


SENSORS = (  # name, value that shows it reports, battery fields, battery level (0-5) field
    ("Outdoor array (WS90)", "out_temp", ("wh90_voltage", "wh90_cap_voltage"), None),
    ("Black globe (WN38)", "globe_temp", ("wn38_voltage",), None),
    ("Rain bucket (WH40)", "bucket_rain_total", ("bucket_voltage",), "bucket_battery"),
    ("Lightning (WH57)", "lightning_battery", (), "lightning_battery"),
    *(("", name, (), None) for name in EXTRA_TEMPS),  # shown only with a label as its name
    ("Gateway (pressure, indoor)", "pressure_rel", (), None),
)


def _battery_codes(payload: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for item in payload.get("piezoRain") or []:
        if "battery" in item:
            out["out_temp"] = item["battery"]
    for item in payload.get("common_list") or []:
        if str(item.get("id", "")).lower() == "0xa1" and "battery" in item:
            out["globe_temp"] = item["battery"]
    for item in payload.get("ch_aisle") or []:
        if "battery" in item:
            out[f"extra_temp{item.get('channel')}"] = item["battery"]
    return out


def _level(conn: Connection, name: str) -> Any:
    """The latest battery level (0-5) a sensor sent, as the gateway's code text."""
    val = func.json_extract(raw_reading.c.checked, f"$.{name}")
    v = conn.execute(
        select(val).where(val.is_not(None)).order_by(raw_reading.c.ts.desc()).limit(1)
    ).scalar()
    return None if v is None else str(int(v))


# ---------------------------------------------------------------- Rain check (piezo vs bucket)

RAIN_CHECK_MIN = 0.10  # inches; days with less on both gauges are left out
RAIN_CHECK_DAYS = 30
RAIN_CHECK_TRUST = 5  # rainy days before the summary gives a percentage
RAIN_CHECK_SILENT = 600  # seconds one gauge may be silent before its day is left out


def rain_check_rows(days: dict[str, tuple[float, float]]) -> list[dict[str, Any]]:
    """Per local day (piezo, bucket) -> the rainy days (either gauge at least 0.10 in), newest
    first, at most 30. Difference is piezo minus bucket; its percentage is of the bucket."""
    out = []
    for day in sorted(days, reverse=True):
        p, b = days[day]
        if max(p, b) < RAIN_CHECK_MIN - 1e-9:
            continue
        out.append(
            {
                "day": day,
                "piezo": round(p, 2),
                "bucket": round(b, 2),
                "diff": round(p - b, 2),
                "pct": round((p - b) / b * 100) if b > 0 else None,
                "raw": (p, b),
            }
        )
        if len(out) == RAIN_CHECK_DAYS:
            break
    return out


def rain_check_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """How far the piezo reads from the bucket over the shown days: the percentage of the summed
    bucket, rounded; None with fewer than RAIN_CHECK_TRUST days."""
    n = len(rows)
    sp = sum(r["raw"][0] for r in rows)
    sb = sum(r["raw"][1] for r in rows)
    if n < RAIN_CHECK_TRUST or sb <= 0:
        return {"days": n, "pct": None, "matches": False}
    x = (sp - sb) / sb * 100
    return {"days": n, "pct": round(x), "matches": abs(x) < 2}


def rain_check(conn: Connection, zone: ZoneInfo, now: int) -> dict[str, Any]:
    """Piezo against the WH40 bucket per local day, from the bucket's first reading. A day is left
    out (``left_out``) when one gauge was silent while the other had rain, and so is the day the
    silent one came back: its counter then gives that rain all at once."""
    first = conn.execute(
        select(func.min(archive.c.ts)).where(archive.c.bucket_rain.is_not(None))
    ).scalar()
    if first is None:
        return {"since": None, "rows": [], "left_out": [], "summary": rain_check_summary([])}
    rows = conn.execute(
        select(archive.c.ts, archive.c.rain, archive.c.bucket_rain)
        .where(archive.c.ts >= max(int(first), now - 400 * DAY))
        .order_by(archive.c.ts)
    ).all()
    days: dict[str, tuple[float, float]] = {}
    out: set[str] = set()
    since: int | None = None  # one gauge silent since, the days and the rain meanwhile
    quiet: set[str] = set()
    fell = 0.0
    for ts, p, b in rows:
        k = local_day(int(ts), zone)
        dp, db = days.get(k, (0.0, 0.0))
        days[k] = (dp + float(p or 0.0), db + float(b or 0.0))
        if (p is None) != (b is None):
            since = int(ts) if since is None else since
            quiet.add(k)
            fell += float(p or 0.0) + float(b or 0.0)
        elif since is not None and p is not None:
            if fell > 0 and int(ts) - since > RAIN_CHECK_SILENT:
                out |= quiet | {k}
            since, quiet, fell = None, set(), 0.0
    if fell > 0:  # still silent
        out |= quiet
    shown = rain_check_rows({k: v for k, v in days.items() if k not in out})
    left_out = rain_check_rows({k: v for k, v in days.items() if k in out})
    summary = rain_check_summary(shown)
    for r in shown:
        del r["raw"]
    return {
        "since": local_day(int(first), zone),
        "rows": shown,
        "left_out": [r["day"] for r in left_out],
        "summary": summary,
    }


def station_view(settings: Settings, now: int | None = None) -> dict[str, Any]:
    now = int(time.time()) if now is None else now
    settings = _started(settings)
    zone = settings.zone
    today = _today(settings, now)
    week = now - 7 * DAY
    with read_conn() as conn:
        last_poll = get_state(conn, "last_poll") or {}
        latest = conn.execute(
            select(raw_reading.c.ts, raw_reading.c.payload)
            .order_by(raw_reading.c.ts.desc())
            .limit(1)
        ).first()
        sensors = []
        codes = _battery_codes(json.loads(latest[1])) if latest else {}
        for name, key, volts, level in SENSORS:
            if key in EXTRA_TEMPS:
                name = str(getattr(settings, f"{key}_label"))
                if not name:
                    continue
            heard = conn.execute(
                select(func.max(raw_reading.c.ts)).where(
                    func.json_extract(raw_reading.c.checked, f"$.{key}").is_not(None)
                )
            ).scalar()
            readings = []
            for v in volts:
                val = func.json_extract(raw_reading.c.checked, f"$.{v}")
                lo, hi, last = conn.execute(
                    # exactly 0 V is a gateway glitch, not a battery reading: left out of the
                    # shown range (the stored rows are kept as they are)
                    select(func.min(val), func.max(val), func.count(val)).where(
                        raw_reading.c.ts >= week, val != 0
                    )
                ).one()
                cur = None
                if latest:
                    cur = conn.execute(
                        select(val)
                        .where(val.is_not(None), val != 0)
                        .order_by(raw_reading.c.ts.desc())
                        .limit(1)
                    ).scalar()
                readings.append({"name": v, "now": cur, "min": lo, "max": hi, "count": last})
            sensors.append(
                {
                    "name": name,
                    "heard": heard,
                    "volts": readings,
                    "code": codes.get(key) if level is None else _level(conn, level),
                    "mains": key == "pressure_rel",
                    "flag": key in EXTRA_TEMPS,  # its code is 0 good, 1 low
                }
            )
        flags = conn.execute(
            text(
                "SELECT j.key, j.value, count(*) FROM raw_reading, json_each(raw_reading.flags) j "
                "WHERE raw_reading.ts >= :t GROUP BY j.key, j.value"
            ),
            {"t": week},
        ).all()
        total = conn.execute(
            select(func.count()).select_from(raw_reading).where(raw_reading.c.ts >= week)
        ).scalar_one()
        rows = conn.execute(
            select(archive.c.ts, archive.c.interval_s, archive.c.coverage_s, archive.c.source)
            .where(
                archive.c.ts >= day_bounds(settings.start_day.isoformat(), zone)[0],
                archive.c.out_temp.is_not(None),  # outdoor readings: what the record is for
            )
            .order_by(archive.c.ts)
        ).all()
        scores = predict.scorecard(conn, 7)
        hist = predict.history(conn, predict.current_night(now, settings))
        prim = area.days(conn, settings.area_primary)
        cross = area.days(conn, settings.area_crosscheck)
        rain_chk = rain_check(conn, zone, now)
    # rejected readings by value and kind of check
    rejected: dict[tuple[str, str], int] = {}
    for key, reason, n in flags:
        kind = str(reason).split(":")[0].split(" ")[0] if reason else "other"
        if str(reason).startswith("counter reset"):
            kind = "counter reset"
        rejected[(key, kind)] = rejected.get((key, kind), 0) + int(n)
    # completeness per day, last 7 days, and the gaps
    per_day: dict[str, float] = {}
    kinds: dict[str, set[str]] = {}
    gaps: list[dict[str, Any]] = []
    prev_end: int | None = None
    for ts, iv, cov, src in rows:
        dk = local_day(int(ts), zone)
        per_day[dk] = per_day.get(dk, 0.0) + float(cov)
        kinds.setdefault(dk, set()).add(src)
        if prev_end is not None and int(ts) - prev_end >= 600:
            gaps.append({"start": prev_end, "end": int(ts), "minutes": (int(ts) - prev_end) // 60})
        prev_end = int(ts) + int(iv)
    if prev_end is not None and now - prev_end >= 900:
        gaps.append({"start": prev_end, "end": None, "minutes": (now - prev_end) // 60})
    days = []
    for k in range(6, -1, -1):
        d = today - timedelta(days=k)
        if d < settings.start_day:
            continue
        a, b = day_bounds(d.isoformat(), zone)
        span = max(1, min(b, now) - a)
        days.append(
            {
                "day": d.isoformat(),
                "complete": round(min(1.0, per_day.get(d.isoformat(), 0.0) / span), 4),
                "partial_day": b > now,
                "kinds": sorted(kinds.get(d.isoformat(), set())),
            }
        )
    # cross-check: the two area stations on the days both have
    pairs_hi, pairs_lo = [], []
    cmap = {r["day"]: r for r in cross}
    for r in prim:
        c = cmap.get(r["day"])
        if c is None:
            continue
        if r["tmax"] is not None and c["tmax"] is not None:
            pairs_hi.append(r["tmax"] - c["tmax"])
        if r["tmin"] is not None and c["tmin"] is not None:
            pairs_lo.append(r["tmin"] - c["tmin"])
    score_rows = []
    for s in reversed(scores):
        morning = (date.fromisoformat(s["evening"]) + timedelta(days=1)).isoformat()
        score_rows.append(
            {
                "morning": morning,
                "actual": s["actual_low"],
                "yard": s["yard_low"],
                "area": s["area_low"],
            }
        )
    scored = [s for s in score_rows if s["actual"] is not None]
    yard_miss = [abs(s["yard"] - s["actual"]) for s in scored if s["yard"] is not None]
    area_miss = [abs(s["area"] - s["actual"]) for s in scored if s["area"] is not None]
    return {
        "now": now,
        "last_poll": last_poll,
        "sensors": sensors,
        "readings_week": total,
        "rejected": [
            {"value": k, "kind": kind, "count": n}
            for (k, kind), n in sorted(rejected.items(), key=lambda x: -x[1])
        ],
        "days": days,
        "gaps": gaps[-8:],
        "gap_count": len(gaps),
        "scores": score_rows,
        "yard_miss": _r(statistics.fmean(yard_miss)) if yard_miss else None,
        "area_miss": _r(statistics.fmean(area_miss)) if area_miss else None,
        "scored": len(scored),
        # a yard correction of the night low is learned (for either kind of night)
        "yard_learned": any(
            predict.yard_offset(cc, hist, settings)[1] != predict.UNADJUSTED for cc in (True, False)
        ),
        "since": settings.start_day.isoformat(),
        "rain_check": rain_chk,
        "area": {
            "primary": {
                "id": settings.area_primary,
                "name": area.station_name(settings, settings.area_primary),
                **area.coverage(prim),
            },
            "crosscheck": {
                "id": settings.area_crosscheck,
                "name": area.station_name(settings, settings.area_crosscheck),
                **area.coverage(cross),
            },
            "pair_days": len(pairs_hi),
            "high_diff": _r(statistics.fmean(pairs_hi)) if pairs_hi else None,
            "low_diff": _r(statistics.fmean(pairs_lo)) if pairs_lo else None,
        },
    }


# ---------------------------------------------------------------- routes


def register(app: FastAPI, api: APIRouter, settings: Settings) -> None:
    ancestors = " ".join(["'self'", *settings.frame_ancestors])

    def page() -> FileResponse:
        return FileResponse(
            STATIC_DIR / "past.html",
            headers={
                "Cache-Control": "no-cache",
                "Content-Security-Policy": f"frame-ancestors {ancestors}",
            },
        )

    app.add_api_route("/past", page, methods=["GET"], include_in_schema=False)

    @api.get("/past/header")
    def past_header() -> dict[str, Any]:
        """What the page's header says: days of station record, years of area history."""
        with read_conn() as conn:
            return header(conn, settings, int(time.time()))

    @api.get("/past/context")
    def past_context() -> dict[str, Any]:
        """Next 36 hours of area forecast and yard line over the area-history band."""
        return context(settings)

    @api.get("/past/day")
    def past_day(day: str | None = Query(None, alias="date")) -> dict[str, Any]:
        """One date: the station's day and that date in the area history."""
        try:
            d = date.fromisoformat(day) if day else _today(settings, int(time.time()))
        except ValueError as exc:
            raise HTTPException(422, "date must be YYYY-MM-DD") from exc
        return day_view(settings, d)

    @api.get("/past/records")
    def past_records() -> dict[str, Any]:
        """Station and area records side by side."""
        return records(settings)

    @api.get("/past/trends")
    def past_trends(
        rng: Literal["24h", "7d", "30d", "ytd", "5y"] = Query("7d", alias="range"),
        day: str | None = None,
    ) -> dict[str, Any]:
        """Charts for one range and the hourly table for one day."""
        try:
            d = date.fromisoformat(day) if day else None
        except ValueError as exc:
            raise HTTPException(422, "day must be YYYY-MM-DD") from exc
        return trends(settings, rng, d)

    @api.get("/past/readings")
    def past_readings() -> dict[str, Any]:
        """Every reading that is recorded: its latest value and since when."""
        return history.readings_view(settings)

    @api.get("/past/history")
    def past_history(
        reading: str,
        rng: Literal["24h", "7d", "30d", "1y"] = Query("24h", alias="range"),
        back: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        """One reading over a day, week, month or year; ``back`` steps that many ranges back."""
        found = history.history_view(settings, reading, rng, back)
        if found is None:
            raise HTTPException(404, "no such reading is recorded")
        return found

    @api.get("/past/calendar")
    def past_calendar() -> dict[str, Any]:
        """Daily high and rain for every loaded year (area) plus the station's own row."""
        return calendar(settings)

    @api.get("/past/rain-years")
    def past_rain_years() -> dict[str, Any]:
        """Running rain total for each year of area history."""
        return rain_years(settings)

    @api.get("/past/normals")
    def past_normals(
        month: int | None = Query(None, ge=1, le=12), day: int | None = Query(None, ge=1, le=31)
    ) -> dict[str, Any]:
        """Normals through the year, one date's normals and records, and seasons so far."""
        return normals_view(settings, month, day)

    @api.get("/past/station")
    def past_station() -> dict[str, Any]:
        """Sensor health, data completeness, gaps, rejected readings and the scorecard."""
        return station_view(settings)
