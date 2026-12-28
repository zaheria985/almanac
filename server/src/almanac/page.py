"""The weather page and the two small read-only JSON
endpoints that feed it: /api/v1/page (everything on the page) and /api/v1/page/chart (the
temperature and humidity chart for one range).

The page itself is plain HTML, CSS and JavaScript in almanac/static, served as-is (no build
step). It may be framed by Home Assistant (frame-ancestors).
"""

import asyncio
import hmac
import itertools
import json
import time
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, FastAPI, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select
from sqlalchemy.engine import Connection

from . import archive as archive_mod
from . import (
    area,
    collector,
    forecast,
    moon,
    notice,
    nws,
    pollen,
    predict,
    special,
    strikes,
    weather,
)
from .config import Settings
from .db import get_state, read_conn
from .models import archive, daily_summary, import_hourly, raw_reading

STATIC_DIR = Path(__file__).parent / "static"
DAY = 86400
RANGES: dict[str, tuple[int, int]] = {  # range -> (seconds shown, bucket seconds; 0 = as stored)
    "24h": (DAY, 0),
    "7d": (7 * DAY, 1800),
    "30d": (30 * DAY, 3600),
    "1y": (365 * DAY, DAY),
}
RADAR_URL = (
    "https://embed.windy.com/embed.html?type=map&metricRain=default&metricTemp=default"
    "&metricWind=default&zoom=9&product=radar&level=surface&lat={lat}&lon={lon}&overlay=radar"
)

Readings = list[tuple[int, dict[str, Any]]]


def _raw_since(conn: Connection, start: int, now: int) -> Readings:
    rows = conn.execute(
        select(raw_reading.c.ts, raw_reading.c.checked)
        .where(raw_reading.c.ts >= start, raw_reading.c.ts <= now)
        .order_by(raw_reading.c.ts)
    ).all()
    return [(int(t), json.loads(c)) for t, c in rows]


def _series(readings: Readings, name: str) -> list[tuple[int, float | None]]:
    return [(t, v.get(name)) for t, v in readings]


def _archive_points(conn: Connection, name: str, start: int, end: int) -> list[tuple[int, Any]]:
    """(interval middle, value) from the archive, for times the raw readings do not cover."""
    col = archive.c[name]
    rows = conn.execute(
        select(archive.c.ts, archive.c.interval_s, col).where(
            archive.c.ts >= start, archive.c.ts < end, col.is_not(None)
        )
    ).all()
    return [(int(t) + int(i) // 2, v) for t, i, v in rows]


def _temp_extremes(conn: Connection, start: int, end: int) -> dict[str, Any]:
    """Lowest and highest outdoor temperature in a period, from every checked reading plus
    Home Assistant's hourly low and high for imported hours (timed at the hour's start)."""
    raw = conn.execute(
        select(raw_reading.c.ts, func.json_extract(raw_reading.c.checked, "$.out_temp")).where(
            raw_reading.c.ts >= start, raw_reading.c.ts <= end
        )
    ).all()
    hourly = conn.execute(
        select(import_hourly.c.hour_ts, import_hourly.c.min, import_hourly.c.max).where(
            import_hourly.c.obs == "out_temp",
            import_hourly.c.hour_ts >= start,
            import_hourly.c.hour_ts < end,
        )
    ).all()
    points: list[tuple[int, float | None]] = [(int(t), v) for t, v in raw]
    for t, lo, hi in hourly:
        points += [(int(t), lo), (int(t), hi)]
    return weather.low_high(points)


def _spans(readings: Readings, cap: int = 150) -> list[float]:
    """Seconds each reading stands for (to the next, at most ``cap``; the last: one minute)."""
    times = [t for t, _ in readings]
    return [
        float(min((times[i + 1] - t) if i + 1 < len(times) else 60, cap))
        for i, t in enumerate(times)
    ]


def _sum(values: Sequence[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    return round(sum(present), 3) if present else None


def _daily(conn: Connection, first: date, last: date, obs: Sequence[str]) -> dict[str, Any]:
    rows = conn.execute(
        select(daily_summary).where(
            daily_summary.c.day >= first.isoformat(),
            daily_summary.c.day <= last.isoformat(),
            daily_summary.c.obs.in_(list(obs)),
        )
    ).mappings()
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        if r["count"]:
            out.setdefault(r["day"], {})[r["obs"]] = dict(r)
    return out


def _normals_for(settings: Settings, today: date) -> dict[str, Any] | None:
    """Today's and yesterday's AREA HISTORY normal high and low (almanac/area.py), for the
    past-weather card's "vs normal" line. None until the area history is loaded."""
    with read_conn() as conn:
        rows = area.days(conn, settings.area_primary)
    if not rows:
        return None
    norm = area.normals(rows)
    t = norm[area.doy_of(today.month, today.day)]
    y = today - timedelta(days=1)
    n = norm[area.doy_of(y.month, y.day)]
    return {
        "high": t["high"],
        "low": t["low"],
        "yesterday_high": n["high"],
        "yesterday_low": n["low"],
        "station": area.station_name(settings, settings.area_primary),
    }


def frost_nights(
    conn: Connection, days: dict[str, Any], today: dict[str, Any], start: int, settings: Settings
) -> int:
    """Nights (noon to noon) since ``start`` with a temperature at or below FROST_F: from the
    archive, Home Assistant's hourly lows and the days' own lows. By night, not by day: one cold
    night has a low on both sides of midnight."""
    cold = list(
        conn.execute(
            select(archive.c.ts).where(archive.c.ts >= start, archive.c.out_temp <= weather.FROST_F)
        ).scalars()
    )
    cold += conn.execute(
        select(import_hourly.c.hour_ts).where(
            import_hourly.c.obs == "out_temp",
            import_hourly.c.hour_ts >= start,
            import_hourly.c.min <= weather.FROST_F,
        )
    ).scalars()
    lows = [
        (v["out_temp"]["min"], v["out_temp"]["min_ts"]) for v in days.values() if "out_temp" in v
    ]
    lows.append((today["low"], today["low_ts"]))
    cold += [t for v, t in lows if v is not None and t is not None and v <= weather.FROST_F]
    return len(
        {(datetime.fromtimestamp(t, settings.zone) - timedelta(hours=12)).date()
         for t in cold if t >= start}
    )  # fmt: skip


def _period_rain(
    days: dict[str, Any], first: date, today: date, today_rain: float | None
) -> float | None:
    values = [
        v["rain"]["sum"]
        for k, v in days.items()
        if first.isoformat() <= k < today.isoformat() and "rain" in v
    ]
    return _sum([*values, today_rain])


def strikes_between(counts: Sequence[float | None]) -> int | None:
    """Strikes across consecutive readings of the gateway's day counter (lightning_count): the
    sum of its rises, and after a fall (the midnight reset) the new value. None with fewer than
    two readings."""
    seen = [c for c in counts if c is not None]
    if len(seen) < 2:
        return None
    return int(sum(b - a if b >= a else b for a, b in itertools.pairwise(seen)))


def lightning_part(cur: dict[str, Any], last_hour: Readings, stale: bool) -> dict[str, Any]:
    """The lightning card: strikes today, the last strike, strikes in the last hour. Not
    reporting when the station is silent or the latest reading has no lightning values."""
    if stale or cur.get("lightning_count") is None:
        return {"reporting": False}
    return {
        "reporting": True,
        "today": cur["lightning_count"],
        "distance": cur.get("lightning_distance"),
        "last_ts": cur.get("lightning_last_ts"),
        "last_hour": strikes_between([v.get("lightning_count") for _, v in last_hour]),
    }


PART_DAY_GAP = 3600  # a day with a gap this long (seconds) is called a part day


def part_day(
    spans: Sequence[tuple[int, int]], start: int, end: int, settings: Settings
) -> str | None:
    """Which part of a day its figures come from, in a few words, or None for a whole day (and
    for one with no readings at all). ``spans``: the (start, end) times with a temperature."""
    if not spans:
        return None
    gaps, at = [], start
    for a, b in [*sorted(spans), (end, end)]:
        if a - at >= PART_DAY_GAP:
            gaps.append((at, a))
        at = max(at, b)
    if not gaps:
        return None
    late, early = gaps[0][0] == start, gaps[-1][1] == end
    first = predict._clock(gaps[0][1], settings)
    last = predict._clock(gaps[-1][0], settings)
    if len(gaps) == 1 and late:
        return f"from {first} only"
    if len(gaps) == 1 and early:
        return f"until {last} only"
    if len(gaps) == 1:
        return f"no readings {last} to {first}"
    if len(gaps) == 2 and late and early:
        return f"{first} to {last} only"
    return f"no readings for {round(sum(b - a for a, b in gaps) / 3600)} h of it"


OUTDOOR = ("out_temp", "out_humidity", "wind_speed", "wind_gust")
SILENT_WORDS = {  # stale.why -> the station warning's words
    "outdoor": "Outdoor sensors not heard",
    "temperature": "No outdoor temperature",
    "saving": "Almanac cannot save readings",
}


def _last_outdoor(conn: Connection, readings: Readings, now: int) -> int | None:
    """When the outdoor temperature was last read: from the readings at hand, else the archive
    (to its 5 minutes)."""
    for t, v in reversed(readings):
        if v.get("out_temp") is not None:
            return t
    end = conn.execute(
        select(func.max(archive.c.ts + archive.c.interval_s)).where(
            archive.c.out_temp.is_not(None), archive.c.ts < now
        )
    ).scalar()
    return None if end is None else min(int(end), now)


def silence(
    gateway_ok: int | None, outdoor: int | None, cur: dict[str, Any], now: int, settings: Settings
) -> dict[str, Any]:
    """The page's ``stale``: how old the outdoor temperature is, and when it is too old, ``why``:
    ``station`` (the gateway does not answer), ``outdoor`` (it does, without its outdoor sensors),
    ``temperature`` (only that value is missing), or ``saving`` (readings came but could not be
    stored; set as soon as it happens). ``since`` is the time to show with it."""
    if gateway_ok is None:
        outdoor = None
    elif outdoor is not None:
        outdoor = min(outdoor, int(gateway_ok))
    stale = weather.stale_state(outdoor, now, settings.stale_after)
    since, why = outdoor, None
    failing = getattr(getattr(collector, "saving", None), "failing_since", None)
    if failing is not None:
        since, why = int(failing), "saving"
    elif weather.stale_state(gateway_ok, now, settings.stale_after)["stale"]:
        why = "station"
    elif stale["stale"]:
        why = "outdoor" if all(cur.get(k) is None for k in OUTDOOR) else "temperature"
    return {**stale, "why": why, "since": since if why else None, "gateway_ok_ts": gateway_ok}


def _name_silence(outlook: dict[str, Any], why: str | None) -> None:
    """The station warning in the page's own box and in the ticker says what is silent."""
    words = SILENT_WORDS.get(why or "")
    if words is None:
        return
    old = "Station not heard"
    for w in outlook["yard_warnings"]:
        if w["key"] == "station":
            w["text"] = w["text"].replace(old, words)
    lines = outlook["ticker"]["lines"]
    lines[:] = [
        s.replace(f"YOUR YARD: {old.upper()}", f"YOUR YARD: {words.upper()}") for s in lines
    ]


def page_data(settings: Settings, now: int | None = None, test: bool = False) -> dict[str, Any]:
    now = int(time.time()) if now is None else now
    with read_conn() as conn:  # station days start with the first outdoor readings
        settings = archive_mod.with_station_start(conn, settings)
    zone = settings.zone
    today = datetime.fromtimestamp(now, zone).date()
    midnight = weather.local_midnight(now, zone)
    lat, lon = settings.latitude, settings.longitude
    with read_conn() as conn:
        last_poll = get_state(conn, "last_poll") or {}
        readings = _raw_since(conn, min(midnight, now - DAY), now)
        latest_row = conn.execute(
            select(raw_reading.c.ts, raw_reading.c.checked).order_by(raw_reading.c.ts.desc())
        ).first()
        arch24 = conn.execute(
            select(archive.c.wind_x, archive.c.wind_y, archive.c.coverage_s).where(
                archive.c.ts >= now - DAY
            )
        ).all()
        year_start = date(today.year, 1, 1)
        days = _daily(
            conn,
            min(year_start, today - timedelta(days=31)),
            today,
            ["rain", "rain_catchup", "out_temp", "wind_gust"],
        )
        lohi = _temp_extremes(conn, midnight, now)
        day_before = weather.local_midnight(midnight - 1, zone)
        spans = conn.execute(
            select(archive.c.ts, archive.c.ts + archive.c.interval_s).where(
                archive.c.ts >= day_before,
                archive.c.ts < midnight,
                archive.c.out_temp.is_not(None),
            )
        ).all()
        outdoor_ts = _last_outdoor(conn, readings, now)
        first_raw = readings[0][0] if readings else now + 1
        earlier = {  # archive records before the first raw reading (imported hours, gaps)
            name: [p for p in _archive_points(conn, name, now - 4 * 3600, now) if p[0] < first_raw]
            for name in ("out_temp", "pressure_rel")
        }

    latest_ts = None if latest_row is None else int(latest_row[0])
    cur: dict[str, Any] = {} if latest_row is None else json.loads(latest_row[1])
    today_r = [(t, v) for t, v in readings if t >= midnight]
    last_24 = [(t, v) for t, v in readings if t >= now - DAY]
    last_hour = [(t, v) for t, v in readings if t > now - 3600]

    # current conditions
    temps = earlier["out_temp"] + _series(readings, "out_temp")
    pressure = weather.pressure_trend(
        earlier["pressure_rel"] + _series(readings, "pressure_rel"), now
    )

    # sun
    sunrise = sunset = None
    sunshine = None
    if lat is not None and lon is not None:
        sunrise, sunset = weather.sun_times(today, lat, lon)
        p_abs = cur.get("pressure_abs")
        ratio = (p_abs / 29.921) if p_abs else 1.0
        sunshine = weather.sunshine_hours(_series(today_r, "solar_radiation"), lat, lon, ratio)

    # wind
    rose = weather.wind_rose([(v.get("wind_speed"), v.get("wind_dir")) for _, v in last_24])
    gusts_hour: list[float] = [
        v["wind_gust"] for _, v in last_hour if v.get("wind_gust") is not None
    ]
    gusts_today: list[float] = [
        v["wind_gust"] for _, v in today_r if v.get("wind_gust") is not None
    ]
    avg_dir = weather.vector_direction([(x, y, float(c)) for x, y, c in arch24])
    run = [
        (v.get("wind_speed") or 0.0) * s
        for (_, v), s in zip(today_r, _spans(today_r), strict=True)
        if v.get("wind_speed") is not None
    ]
    covered_24 = sum(_spans(last_24)) if last_24 else 0.0

    # rain
    rain_today = _sum([v.get("rain") for _, v in today_r])
    week_start = today - timedelta(days=(today.weekday() + 1) % 7)  # weeks start on Sunday
    month_start = today.replace(day=1)
    sums = {k: v["rain"]["sum"] for k, v in days.items() if "rain" in v}
    sums[today.isoformat()] = rain_today
    bars = weather.daily_rain_bars(today, 14, sums, settings.start_day)

    # past weather
    yesterday = (today - timedelta(days=1)).isoformat()
    yd = days.get(yesterday, {})
    gust = yd.get("wind_gust", {})
    month_ts = int(datetime(today.year, today.month, 1, tzinfo=zone).timestamp())
    with read_conn() as conn:
        frost = frost_nights(conn, days, lohi, month_ts, settings)
    month_has_temps = (
        any("out_temp" in v for k, v in days.items() if k >= month_start.isoformat())
        or lohi["low"] is not None
    )

    gateway_ts = last_poll.get("ok_ts", latest_ts)
    stale = silence(gateway_ts, outdoor_ts, cur, now, settings)
    silent = bool(stale["stale"]) and stale["why"] != "temperature"
    station_now = {
        "temp": cur.get("out_temp"),
        "dewpoint": cur.get("dewpoint"),
        "wind_speed": cur.get("wind_speed"),
        "wind_gust": cur.get("wind_gust"),
        "rain_rate": cur.get("rain_rate"),
        "wbgt": cur.get("wbgt"),
        "humidity": cur.get("out_humidity"),
    }
    if silent:  # a silent station raises only the station warning
        station_now = {}
    sums_all = {k: v["rain"]["sum"] for k, v in days.items() if "rain" in v}
    outlook = forecast_part(
        settings, now, station_now, max(gusts_hour) if gusts_hour else None,
        dry_days(today, sums_all, rain_today), stale["last_ok_ts"], test,
    )  # fmt: skip
    _name_silence(outlook, stale["why"])
    return {
        **outlook,
        "now": now,
        "tz": settings.tz,
        "place": settings.place_name or None,
        "station_start": settings.start_day.isoformat(),
        "radar_url": None
        if lat is None or lon is None
        else RADAR_URL.format(lat=f"{lat:.2f}", lon=f"{lon:.2f}"),
        # Windy draws its marker at detailLat/detailLon; without them it fails ("Invalid LatLng")
        "radar_marker_url": None
        if lat is None or lon is None
        else RADAR_URL.format(lat=f"{lat:.2f}", lon=f"{lon:.2f}")
        + f"&marker=true&detailLat={lat:.2f}&detailLon={lon:.2f}",
        "streams": settings.streams,  # ALMANAC_STREAMS; empty: the links box is hidden
        "stale": stale,
        "reading_ts": latest_ts,
        "current": {
            "temp": cur.get("out_temp"),
            "feels_like": cur.get("feels_like"),
            "dewpoint": cur.get("dewpoint"),
            "globe_temp": cur.get("globe_temp"),
            "per_hour": weather.per_hour_change(temps, now),
            **{f"today_{k}": v for k, v in lohi.items()},
            "wind_speed": cur.get("wind_speed"),
            "wind_gust": cur.get("wind_gust"),
            "wind_dir": cur.get("wind_dir"),
            "wind_dir_name": weather.compass_name(cur.get("wind_dir"))
            if (cur.get("wind_speed") or 0) > 0
            else None,
            "humidity": cur.get("out_humidity"),
            "pressure": cur.get("pressure_rel"),
            "pressure_trend": pressure,
            "uv": cur.get("uv_index"),
            "uv_word": weather.uv_word(cur.get("uv_index")),
            "solar_radiation": cur.get("solar_radiation"),
            "sunrise_ts": sunrise,
            "sunset_ts": sunset,
            "sunshine_h": sunshine,
            "rain_rate": cur.get("rain_rate"),
            # not known without a rain reading from now (the old one says nothing about now)
            "raining": None if silent or cur.get("rain_rate") is None else cur["rain_rate"] > 0,
        },
        "last_hour": special.last_hour(last_hour, now),
        "wind": {
            "now": cur.get("wind_speed"),
            "gust_now": cur.get("wind_gust"),
            "max_1h": max(gusts_hour) if gusts_hour else None,
            "max_today": max(gusts_today) if gusts_today else None,
            "avg_dir_24h": avg_dir,
            "avg_dir_24h_name": weather.compass_name(avg_dir),
            "run_today_mi": round(sum(run) / 3600.0, 1) if run else None,
            "rose": rose,
            "covered_h": round(covered_24 / 3600.0, 1),
        },
        "rain": {
            "hour": _sum([v.get("rain") for _, v in last_hour]),
            "hour_catchup": _sum([v.get("rain_catchup") for _, v in last_hour]),
            "today": rain_today,
            "event": cur.get("rain_event"),
            "week": _period_rain(days, week_start, today, rain_today),
            "month": _period_rain(days, month_start, today, rain_today),
            "year": _period_rain(days, year_start, today, rain_today),
            "bars": bars,
        },
        "lightning": lightning_part(cur, last_hour, silent and stale["why"] != "outdoor"),
        "past": {
            "yesterday": {
                "high": yd.get("out_temp", {}).get("max"),
                "low": yd.get("out_temp", {}).get("min"),
                "rain": yd.get("rain", {}).get("sum"),
                "rain_catchup": yd.get("rain_catchup", {}).get("sum"),
                "gust": gust.get("max"),
                "gust_dir_name": weather.compass_name(gust.get("max_dir")),
                "part": part_day(
                    [(int(a), int(b)) for a, b in spans], day_before, midnight, settings
                ),
            },
            "month": {
                "rain": _period_rain(days, month_start, today, rain_today),
                "frost_nights": frost if month_has_temps else None,
                "frost_f": weather.FROST_F,  # a frost night: this or below
            },
            "normal": _normals_for(settings, today),
        },
    }


def dry_days(today: date, sums: dict[str, float | None], today_rain: float | None) -> int | None:
    """Whole days in a row before today with no measurable rain (under 0.01 in), counting only
    days the station recorded; None when today already had rain or there is no record."""
    if today_rain is not None and today_rain >= 0.01:
        return None
    n = 0
    d = today - timedelta(days=1)
    while d.isoformat() in sums and sums[d.isoformat()] is not None:
        if (sums[d.isoformat()] or 0) >= 0.01:
            break
        n += 1
        d -= timedelta(days=1)
    return n if n else None


def _hour_label(ts: int, zone: Any) -> str:
    return datetime.fromtimestamp(ts, zone).strftime("%I %p").lstrip("0")


def forecast_part(
    settings: Settings,
    now: int,
    station_now: dict[str, Any],
    gust_1h: float | None,
    dry: int | None,
    station_ok_ts: int | None,
    test: bool = False,
) -> dict[str, Any]:
    """Everything from the Weather Service, the yard predictions, yard warnings, air quality,
    moon and ticker. Old forecasts are shown with their age; past the unavailable limit no
    forecast numbers are sent at all."""
    zone = settings.zone
    predict.keep_yard_wind(now, settings)
    with read_conn() as conn:
        status: dict[str, Any] = get_state(conn, "fetch_status") or {}
        hourly = forecast.latest(conn, "hourly")
        daily = forecast.latest(conn, "daily")
        grid = forecast.latest(conn, "grid")
        alerts_row = forecast.latest(conn, "alerts")
        air = forecast.latest(conn, "air")
        pollen_rows = forecast.recent(conn, "pollen")
        pts = get_state(conn, "nws_points") or {}
        evening = predict.current_night(now, settings)
        window = predict.night_window(evening, settings)
        measured = forecast.measured_in(conn, window[0], min(window[1], now + 1))
        hist = predict.history(conn, evening)
        scores = predict.scorecard(conn)
        yard_wind = forecast.yard_wind_for(conn, evening, now, settings)

    def fresh(kind: str, old: int, gone: int, row: Any) -> dict[str, Any]:
        st = status.get(kind, {})
        ok = st.get("ok_ts") if row is not None else None
        return forecast.freshness(ok, st.get("error_ts"), now, old, gone)

    old, gone = settings.forecast_old_after, settings.forecast_unavailable_after
    f_state = fresh("hourly", old, gone, hourly)
    if hourly is not None:  # the forecast's own age counts from when it was fetched
        f_state = forecast.freshness(
            hourly[0], status.get("hourly", {}).get("error_ts"), now, old, gone
        )
    usable = f_state["state"] != "unavailable" and hourly is not None
    periods = [h for h in hourly[1]["periods"] if h["end"] > now] if usable and hourly else []
    if grid is not None and now - grid[0] > gone:
        grid = None  # gusts and sky cover have their own fetch, which can fail alone
    sky: dict[str, float] = grid[1]["sky"] if usable and grid else {}
    gusts: dict[str, float] = grid[1]["gust"] if usable and grid else {}
    next12 = periods[:12]

    with read_conn() as conn:
        hours = predict.night_hours(conn, periods, measured, window, now, settings)
    tonight = predict.predict_night(evening, hours, sky, hist, settings, now, measured, yard_wind)
    tonight["yard_wind"]["measured_span"] = yard_wind.get("measured_span")

    hourly_rows = []
    for i, h in enumerate(next12):
        g = gusts.get(str(h["start"]))
        hourly_rows.append(
            {
                "ts": h["start"],
                "label": "Now" if i == 0 and h["start"] <= now else _hour_label(h["start"], zone),
                "icon": nws.icon(h["short"], h["day"]),
                "short": h["short"],
                "temp": h["temp"],
                "pop": h["pop"],
                "wind": h["wind"],
                "wind_dir": h["wind_dir"],
                "gust": g,
            }
        )
    current_area = None
    if periods and periods[0]["start"] <= now:
        current_area = {
            "short": periods[0]["short"],
            "icon": nws.icon(periods[0]["short"], periods[0]["day"]),
        }

    d_state = (
        forecast.freshness(daily[0], status.get("daily", {}).get("error_ts"), now, old, gone)
        if daily
        else fresh("daily", old, gone, None)
    )
    daily_rows: list[dict[str, Any]] = []
    if daily is not None and d_state["state"] != "unavailable":
        lows = predict.yard_lows_ahead(evening, periods, sky, hist, settings, now)
        dps = [p for p in daily[1]["periods"] if p["end"] > now]
        today = datetime.fromtimestamp(now, zone).date()
        for i, p in enumerate(dps):
            d = datetime.fromtimestamp(p["start"], zone).date()
            if p["day"]:
                night = dps[i + 1] if i + 1 < len(dps) and not dps[i + 1]["day"] else None
                label = "Today" if d == today else d.strftime("%a")
                high, low = p["temp"], None if night is None else night["temp"]
                pop = max(p["pop"] or 0, 0 if night is None else (night["pop"] or 0))
                ic, short = nws.icon(p["short"], True), p["short"]
            elif i == 0 and datetime.fromtimestamp(p["start"], zone).hour >= 12:
                label, high, low, pop = "Tonight", None, p["temp"], p["pop"] or 0
                ic, short = nws.icon(p["short"], False), p["short"]
            else:
                continue  # an overnight period: it belongs to the night already under way
            yl = lows.get(d.isoformat()) or {}
            daily_rows.append(
                {
                    "date": d.isoformat(), "label": label, "icon": ic, "short": short,
                    "high": high, "low": low, "pop": pop, "yard_low": yl.get("low"),
                    # the yard low carries a learned correction (otherwise it is only the
                    # hourly forecast's own low, not a yard figure, and is not shown)
                    "yard_adjusted": bool(yl.get("adjusted")),
                }
            )  # fmt: skip
    forecast_gust = None
    for h in next12:
        g = gusts.get(str(h["start"]))
        if g is not None and (forecast_gust is None or g > forecast_gust[0]):
            forecast_gust = (g, h["start"])

    a_state = fresh("alerts", settings.alert_stale_after, settings.alert_stale_after, alerts_row)
    if alerts_row is not None and a_state["state"] == "unavailable":
        a_state["state"] = "unavailable"
    active = nws.active_alerts(alerts_row[1], now) if alerts_row is not None else []
    if a_state["state"] != "ok":
        active_shown: list[dict[str, Any]] = active  # still shown (an alert is never hidden)
    else:
        active_shown = active

    air_state = fresh("air", 3 * 3600, 12 * 3600, air)
    air_part = None
    if air is not None and air_state["state"] != "unavailable":
        air_part = {**air[1], "fetched_ts": air[0]}

    pollen_part = pollen.page_part(pollen_rows, status, now, settings)

    warnings = predict.yard_warnings(
        tonight, station_now, gust_1h, forecast_gust, dry,
        {"last_ok_ts": station_ok_ts}, now, settings,
    )  # fmt: skip
    ticker = predict.ticker_lines(
        active_shown, warnings, next12 if usable else None, f_state, settings, now
    )
    pollen_line = pollen.ticker_line(pollen_part)
    if pollen_line:  # after the rain outlook or the alerts, before the yard warnings
        ticker["lines"].insert(len(ticker["lines"]) - len(warnings), pollen_line)
    return {
        "forecast": {
            "state": f_state,
            "near": pts.get("near"),
            "office": pts.get("office"),
            "made_ts": hourly[1].get("updated") if usable and hourly else None,
            "current_area": current_area if f_state["state"] == "ok" else None,
            "hourly": hourly_rows,
            "daily": daily_rows,
            "daily_state": d_state,
        },
        "tonight": tonight,
        "night_window": {
            "start_hour": settings.night_start_hour,
            "end_hour": settings.night_end_hour,
            # the blanket thresholds; how a figure is shown near one: predict.shown
            "limits": sorted({float(p[0]) for g in settings.blankets for p in g["below"]}),
        },
        "alerts": {"state": a_state, "active": active_shown},
        "special": special.special_part(active_shown, now, settings.place_name or None, test),
        "yard_warnings": warnings,
        "ticker": ticker,
        "air": {"state": air_state, "now": air_part},
        "pollen": pollen_part,
        "moon": moon.phase(now),
        "scorecard": scores,
    }


def _bucket(points: list[tuple[int, Any, Any, int]], size: int) -> list[Any]:
    """Average (time, temperature, humidity, seconds) points into buckets of ``size`` seconds.
    Each point keeps the seconds it stands for, so the page breaks the line at real gaps."""
    acc: dict[int, list[list[float]]] = {}
    span: dict[int, int] = {}
    for t, temp, hum, secs in points:
        key = t - t % size
        b = acc.setdefault(key, [[], []])
        span[key] = max(span.get(key, size), secs)
        if temp is not None:
            b[0].append(temp)
        if hum is not None:
            b[1].append(hum)
    out = []
    for k in sorted(acc):
        ts_, hs = acc[k]
        out.append(
            [
                k + size // 2,
                round(sum(ts_) / len(ts_), 2) if ts_ else None,
                round(sum(hs) / len(hs), 1) if hs else None,
                span[k],
            ]
        )
    return out


MAX_INTERVAL = 3600  # the longest archive interval (an imported Home Assistant hour)


def line_extremes(points: list[Any], start: int, end: int) -> tuple[dict[str, Any], dict[str, Any]]:
    """The lowest and highest plotted temperature inside the window, with the plotted point's
    time, so the chart's low and high markers sit on the line itself. (The single readings and
    Home Assistant's hourly low/high, timed at the hour's start, lie off the averaged line.)"""
    inside = [p for p in points if p[1] is not None and start <= p[0] <= end]
    if not inside:
        return {"value": None, "ts": None}, {"value": None, "ts": None}
    lo = min(inside, key=lambda p: p[1])
    hi = max(inside, key=lambda p: p[1])
    return {"value": lo[1], "ts": lo[0]}, {"value": hi[1], "ts": hi[0]}


def chart_data(settings: Settings, rng: str, now: int | None = None) -> dict[str, Any]:
    now = int(time.time()) if now is None else now
    span, size = RANGES[rng]
    start = now - span
    zone = settings.zone
    high: dict[str, Any] = {"value": None, "ts": None}
    low: dict[str, Any] = {"value": None, "ts": None}
    with read_conn() as conn:
        if rng == "1y":
            first = datetime.fromtimestamp(start, zone).date()
            last = datetime.fromtimestamp(now, zone).date()
            days = _daily(conn, first, last, ["out_temp", "out_humidity"])
            points: list[Any] = []
            for day in sorted(days):
                v = days[day]
                d = date.fromisoformat(day)
                noon = int(datetime(d.year, d.month, d.day, 12, tzinfo=zone).timestamp())
                t = v.get("out_temp", {})
                h = v.get("out_humidity", {})
                avg_t = t["wsum"] / t["sumtime"] if t.get("sumtime") else None
                avg_h = h["wsum"] / h["sumtime"] if h.get("sumtime") else None
                points.append([noon, None if avg_t is None else round(avg_t, 2),
                               None if avg_h is None else round(avg_h, 1), DAY])  # fmt: skip
                if t.get("max") is not None and (high["value"] is None or t["max"] > high["value"]):
                    high = {"value": t["max"], "ts": t["max_ts"]}
                if t.get("min") is not None and (low["value"] is None or t["min"] < low["value"]):
                    low = {"value": t["min"], "ts": t["min_ts"]}
            step = DAY
        else:
            # every interval that overlaps the window plus the hour before it, so the line
            # enters at the left edge where the data starts (a point is drawn at its interval's
            # middle; the page clips what lies left of the window)
            lead = start - MAX_INTERVAL
            rows = conn.execute(
                select(
                    archive.c.ts, archive.c.interval_s, archive.c.out_temp, archive.c.out_humidity
                )
                .where(archive.c.ts > lead - MAX_INTERVAL, archive.c.ts < now)
                .order_by(archive.c.ts)
            ).all()
            mids = [
                (int(t) + int(i) // 2, temp, hum, int(i))
                for t, i, temp, hum in rows
                if int(t) + int(i) > lead
            ]
            points = [list(p) for p in mids] if size == 0 else _bucket(mids, size)
            step = 300 if size == 0 else size
            low, high = line_extremes(points, start, now)
    points = [p for p in points if p[1] is not None or p[2] is not None]
    with_temp = [p for p in points if p[1] is not None]
    return {
        "range": rng,
        "start": start,
        "end": now,
        "step_s": step,
        "points": points,
        "high": high,
        "low": low,
        "data_from": with_temp[0][0] if with_temp else None,
        "data_points": len(with_temp),
    }


class _PageFiles(StaticFiles):
    """Static files with no-cache, so a new release is picked up on the next refresh."""

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


def _token_ok(request: Request, settings: Settings) -> bool:
    """True when no ingest token is set, or the request carries the right one."""
    want = settings.ingest_token.get_secret_value()
    if not want:
        return True
    given = request.headers.get("x-almanac-token", "")
    auth = request.headers.get("authorization", "")
    if not given and auth.lower().startswith("bearer "):
        given = auth[7:].strip()
    return hmac.compare_digest(given.encode(), want.encode())


def register(app: FastAPI, api: APIRouter, settings: Settings) -> None:
    """Add the page routes, the page endpoints and the framing header."""
    ancestors = " ".join(["'self'", *settings.frame_ancestors])

    @api.get("/page", tags=["page"])
    def page(storm: str | None = Query(None)) -> dict[str, Any]:
        """Everything the weather page shows, in one answer (refreshed about once a minute).
        ``storm=test`` adds the labelled sample alert to the special display only."""
        return page_data(settings, test=storm == "test")

    @api.get("/strikes", tags=["page"])
    def strike_map(test: str | None = Query(None)) -> dict[str, Any]:
        """Network lightning strikes (Blitzortung, through Home Assistant) of the last hour as
        offsets from home in miles, with the town labels; ``show_map`` when one is within
        ``near_mi``. ``test=1`` answers with invented strikes (the page's ?strikes=test)."""
        return strikes.strikes_data(settings, test=test in ("1", "test"))

    @api.post("/strikes/ingest", tags=["page"])
    async def strike_ingest(request: Request) -> JSONResponse:
        """Push mode only (ALMANAC_STRIKES=push; otherwise 404): Home Assistant sends the strikes
        it holds, ``{"strikes": [{"lat", "lon", "t"}]}`` with ``t`` ISO-8601 with an offset or
        epoch seconds. Answers ``{"accepted": n}``; a malformed body is 400 and is not logged.
        With ALMANAC_INGEST_TOKEN set the request must carry it (X-Almanac-Token, or
        Authorization: Bearer); otherwise 401. Unset: no check (keep the app on a trusted
        network)."""
        if not strikes.push_enabled(settings):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        if not _token_ok(request, settings):
            return JSONResponse({"detail": "missing or wrong token"}, status_code=401)
        try:
            body = await request.json()
        except ValueError:
            body = None
        accepted = await asyncio.to_thread(strikes.ingest, settings, body)
        if accepted is None:
            return JSONResponse({"detail": "bad strikes body"}, status_code=400)
        return JSONResponse({"accepted": accepted})

    @api.get("/notice", tags=["page"])
    def dashboard_notice() -> dict[str, Any]:
        """The dashboard notice for Home Assistant: state none / yard / area, a few words for
        each warning, its level and until-time."""
        now = int(time.time())
        return notice.notice_state(page_data(settings, now), now, settings)

    @api.get("/page/chart", tags=["page"])
    def chart(range: Literal["24h", "7d", "30d", "1y"] = Query("24h")) -> dict[str, Any]:
        """The temperature + humidity chart for one range: 5-minute records for 24 h,
        half-hour averages for 7 days, hourly for 30 days, daily averages for a year."""
        return chart_data(settings, range)

    def index() -> FileResponse:
        return FileResponse(
            STATIC_DIR / "index.html",
            headers={
                "Cache-Control": "no-cache",
                "Content-Security-Policy": f"frame-ancestors {ancestors}",
            },
        )

    app.add_api_route("/", index, methods=["GET"], include_in_schema=False)
    app.add_api_route("/weather", index, methods=["GET"], include_in_schema=False)
    app.mount("/static", _PageFiles(directory=STATIC_DIR), name="static")
