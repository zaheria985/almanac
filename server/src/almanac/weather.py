"""The numbers behind the weather page (the design notes, Displays; approved mockup v9).

Pure functions over stored readings, so each rule can be tested on its own; the page endpoint
in almanac/page.py reads the database and hands the rows in. Every value is measured by the
station or worked out from its readings; nothing here guesses sky condition, fog or forecasts.
"""

import calendar
import math
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

COMPASS = (
    "N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
    "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW",
)  # fmt: skip
SPEED_BANDS = (5.0, 10.0, 20.0)  # mph: 0-5, 5-10, 10-20, 20+ (the mockup's legend)
PRESSURE_STEADY = 0.02  # inHg in 3 h; below this the trend is "steady"
PRESSURE_FAST = 0.06  # inHg in 3 h; at or above this "rising fast" / "falling fast"
SUNSHINE_FRACTION = 0.75  # sunshine = measured radiation above this share of the clear sky
SUNSHINE_FLOOR = 20.0  # W/m²; clear-sky values below this (sun on the horizon) never count
FROST_F = 36.0  # a frost night: low at or below 36 °F (DESIGN.md, Seasons and growing)
SOLAR_CONSTANT = 1361.0  # W/m²

Point = tuple[int, float | None]


def compass_name(degrees: float | None) -> str | None:
    """The 16-point compass name for a direction in degrees from north (never bare degrees)."""
    if degrees is None:
        return None
    return COMPASS[int((degrees % 360.0) / 22.5 + 0.5) % 16]


def _present(points: Sequence[Point]) -> list[tuple[int, float]]:
    return sorted((t, v) for t, v in points if v is not None)


def change_over(
    points: Sequence[Point], now: int, span: int, window: int, fresh: int = 600
) -> tuple[float, int] | None:
    """(latest minus the reading closest to ``span`` seconds before it, actual seconds apart).
    The earlier reading must lie within ``window`` seconds of that moment; the latest must be
    at most ``fresh`` seconds old. None when either is missing (a gap stays a gap)."""
    pts = [(t, v) for t, v in _present(points) if t <= now]
    if not pts:
        return None
    t1, v1 = pts[-1]
    if now - t1 > fresh:
        return None
    target = t1 - span
    near = [(abs(t - target), t, v) for t, v in pts if abs(t - target) <= window]
    if not near:
        return None
    _, t0, v0 = min(near)
    if t1 <= t0:
        return None
    return v1 - v0, t1 - t0


def per_hour_change(points: Sequence[Point], now: int) -> float | None:
    """Temperature change over the last 60 minutes, in degrees per hour."""
    found = change_over(points, now, span=3600, window=900)
    if found is None:
        return None
    delta, seconds = found
    return round(delta * 3600 / seconds, 1)


def pressure_trend(points: Sequence[Point], now: int) -> dict[str, object] | None:
    """Change of pressure over 3 hours, as a word and an arrow (DESIGN.md, Pressure trend)."""
    found = change_over(points, now, span=3 * 3600, window=1800)
    if found is None:
        return None
    delta, seconds = found
    change = round(delta * 3 * 3600 / seconds, 3)
    if abs(change) < PRESSURE_STEADY:
        return {"change": change, "word": "steady", "arrow": "flat"}
    up = change > 0
    word = ("rising" if up else "falling") + (" fast" if abs(change) >= PRESSURE_FAST else "")
    return {"change": change, "word": word, "arrow": "up" if up else "down"}


def low_high(points: Sequence[Point]) -> dict[str, float | int | None]:
    """The lowest and highest reading with their times (the caller picks the period)."""
    pts = _present(points)
    if not pts:
        return {"low": None, "low_ts": None, "high": None, "high_ts": None}
    lo = min(pts, key=lambda p: (p[1], p[0]))
    hi = max(pts, key=lambda p: (p[1], -p[0]))
    return {"low": lo[1], "low_ts": lo[0], "high": hi[1], "high_ts": hi[0]}


def local_midnight(now: int, zone: ZoneInfo) -> int:
    """Epoch seconds of the local midnight that starts the day containing ``now``."""
    d = datetime.fromtimestamp(now, zone).date()
    return int(datetime(d.year, d.month, d.day, tzinfo=zone).timestamp())


# --- Sun -------------------------------------------------------------------------------------
# NOAA solar calculator equations (Meeus, "Astronomical Algorithms"), reimplemented.


def _sun_terms(ts: float) -> tuple[float, float]:
    """(declination in degrees, equation of time in minutes) at a moment."""
    jd = ts / 86400.0 + 2440587.5
    t = (jd - 2451545.0) / 36525.0
    l0 = (280.46646 + t * (36000.76983 + t * 0.0003032)) % 360.0
    m = 357.52911 + t * (35999.05029 - 0.0001537 * t)
    e = 0.016708634 - t * (0.000042037 + 0.0000001267 * t)
    mr = math.radians(m)
    c = (
        math.sin(mr) * (1.914602 - t * (0.004817 + 0.000014 * t))
        + math.sin(2 * mr) * (0.019993 - 0.000101 * t)
        + math.sin(3 * mr) * 0.000289
    )
    omega = math.radians(125.04 - 1934.136 * t)
    lam = math.radians(l0 + c - 0.00569 - 0.00478 * math.sin(omega))
    eps0 = 23 + (26 + (21.448 - t * (46.815 + t * (0.00059 - t * 0.001813))) / 60) / 60
    eps = math.radians(eps0 + 0.00256 * math.cos(omega))
    decl = math.degrees(math.asin(math.sin(eps) * math.sin(lam)))
    y = math.tan(eps / 2) ** 2
    l0r = math.radians(l0)
    eot = 4 * math.degrees(
        y * math.sin(2 * l0r)
        - 2 * e * math.sin(mr)
        + 4 * e * y * math.sin(mr) * math.cos(2 * l0r)
        - 0.5 * y * y * math.sin(4 * l0r)
        - 1.25 * e * e * math.sin(2 * mr)
    )
    return decl, eot


def solar_elevation(ts: float, lat: float, lon: float) -> float:
    """Sun's elevation above the horizon in degrees (no refraction)."""
    decl, eot = _sun_terms(ts)
    utc_min = (ts % 86400) / 60.0
    hour_angle = math.radians(((utc_min + eot + 4 * lon) / 4.0) - 180.0)
    la, de = math.radians(lat), math.radians(decl)
    s = math.sin(la) * math.sin(de) + math.cos(la) * math.cos(de) * math.cos(hour_angle)
    return math.degrees(math.asin(max(-1.0, min(1.0, s))))


def _event_utc_minutes(day_ts: float, lat: float, lon: float, rising: bool) -> float | None:
    decl, eot = _sun_terms(day_ts)
    la, de = math.radians(lat), math.radians(decl)
    cos_h = math.cos(math.radians(90.833)) / (math.cos(la) * math.cos(de)) - math.tan(
        la
    ) * math.tan(de)
    if not -1.0 <= cos_h <= 1.0:
        return None  # polar day or night
    h = math.degrees(math.acos(cos_h))
    return 720 - 4 * lon - eot + (-4 * h if rising else 4 * h)


def sun_times(day: date, lat: float, lon: float) -> tuple[int | None, int | None]:
    """Sunrise and sunset (epoch seconds) for a calendar day at a place; refined once at the
    moment itself, which keeps them within a minute of the NOAA calculator."""
    base = calendar.timegm((day.year, day.month, day.day, 0, 0, 0))  # that date's UTC midnight
    out: list[int | None] = []
    for rising in (True, False):
        est = _event_utc_minutes(base + 43200 - lon * 240, lat, lon, rising)
        if est is None:
            out.append(None)
            continue
        refined = _event_utc_minutes(base + est * 60, lat, lon, rising)
        out.append(None if refined is None else round(base + refined * 60))
    return out[0], out[1]


def clear_sky_radiation(ts: float, lat: float, lon: float, pressure_ratio: float = 1.0) -> float:
    """Ryan-Stolzenbach clear-sky solar radiation (W/m²) with atmospheric transmission 0.8;
    the optical air mass is scaled by station pressure over sea-level pressure."""
    el = solar_elevation(ts, lat, lon)
    if el <= 0:
        return 0.0
    sin_el = math.sin(math.radians(el))
    air_mass = 1.0 / (sin_el + 0.15 * (el + 3.885) ** -1.253)  # Kasten (1966)
    doy = datetime.fromtimestamp(ts, UTC).timetuple().tm_yday
    top = SOLAR_CONSTANT * (1 + 0.034 * math.cos(2 * math.pi * doy / 365.0)) * sin_el
    return float(top * 0.8 ** (air_mass * pressure_ratio))


def sunshine_hours(
    readings: Sequence[tuple[int, float | None]],
    lat: float,
    lon: float,
    pressure_ratio: float = 1.0,
    cap: int = 150,
) -> float | None:
    """Hours when measured radiation was above SUNSHINE_FRACTION of the clear-sky maximum
    (DESIGN.md, Sunshine hours). Each reading stands for the time to the next, at most ``cap``
    seconds. None when there are no radiation readings."""
    pts = _present(readings)
    if not pts:
        return None
    seconds = 0.0
    for i, (t, rad) in enumerate(pts):
        span = (pts[i + 1][0] - t) if i + 1 < len(pts) else 60
        clear = clear_sky_radiation(t, lat, lon, pressure_ratio)
        if clear >= SUNSHINE_FLOOR and rad >= SUNSHINE_FRACTION * clear:
            seconds += min(span, cap)
    return round(seconds / 3600.0, 1)


def uv_word(uv: float | None) -> str | None:
    if uv is None:
        return None
    u = round(uv)
    if u <= 2:
        return "low"
    if u <= 5:
        return "moderate"
    if u <= 7:
        return "high"
    if u <= 10:
        return "very high"
    return "extreme"


# --- Wind ------------------------------------------------------------------------------------


def wind_rose(samples: Sequence[tuple[float | None, float | None]]) -> dict[str, object]:
    """Share of samples (percent) per 16 directions x 4 speed bands, from (speed, direction)
    pairs. Calm samples (speed 0) count in the total but have no direction to draw."""
    counts = [[0] * (len(SPEED_BANDS) + 1) for _ in COMPASS]
    total = calm = 0
    for speed, direction in samples:
        if speed is None:
            continue
        if speed <= 0 or direction is None:
            if speed <= 0:
                total += 1
                calm += 1
            continue
        sector = int((direction % 360.0) / 22.5 + 0.5) % 16
        band = sum(1 for edge in SPEED_BANDS if speed >= edge)
        counts[sector][band] += 1
        total += 1
    if total == 0:
        return {"samples": 0, "calm_pct": None, "sectors": None}
    return {
        "samples": total,
        "calm_pct": round(100.0 * calm / total, 1),
        "sectors": [[round(100.0 * c / total, 2) for c in row] for row in counts],
    }


def vector_direction(xs: Sequence[tuple[float | None, float | None, float]]) -> float | None:
    """Direction of the time-weighted mean wind from (east, north, seconds) components."""
    x = y = 0.0
    for ex, ny, w in xs:
        if ex is None or ny is None:
            continue
        x += ex * w
        y += ny * w
    if math.hypot(x, y) < 1e-6:
        return None
    return round(math.degrees(math.atan2(x, y)) % 360.0, 1)


# --- Rain and days ---------------------------------------------------------------------------


def daily_rain_bars(
    today: date, days: int, sums: dict[str, float | None], station_start: date
) -> list[dict[str, object]]:
    """The last ``days`` local days ending today: each day's rain, or None ("no data") for days
    before the station started or days with no rain record. Never a made-up zero."""
    out: list[dict[str, object]] = []
    for i in range(days - 1, -1, -1):
        d = today - timedelta(days=i)
        key = d.isoformat()
        value = None if d < station_start else sums.get(key)
        out.append({"day": key, "rain": value})
    return out


def stale_state(last_ok_ts: int | None, now: int, stale_after: int) -> dict[str, object]:
    """Whether the page must grey out: no good poll yet, or the last one is too old."""
    if last_ok_ts is None:
        return {"stale": True, "age_s": None, "last_ok_ts": None}
    age = now - int(last_ok_ts)
    return {"stale": age > stale_after, "age_s": age, "last_ok_ts": int(last_ok_ts)}
