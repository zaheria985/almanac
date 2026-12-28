"""Parsing the National Weather Service public API (api.weather.gov) into the small shapes the
app keeps and shows. Pure functions; fetching lives in almanac/forecast.py.

Only what the page and the yard predictions use is kept: per hour the temperature, rain chance,
wind, humidity, dew point and condition words; per day/night period the same; from the raw grid
the sky cover and wind gust per hour; and the active alerts with their official wording.
"""

import re
from datetime import datetime, timedelta
from typing import Any

from .formulas import c_to_f

KMH_TO_MPH = 0.621371
_DURATION = re.compile(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?$")


def _ts(iso: str) -> int:
    return int(datetime.fromisoformat(iso).timestamp())


def _val(obj: Any) -> Any:
    return obj.get("value") if isinstance(obj, dict) else obj


def wind_mph(text: str | None) -> float | None:
    """'10 mph' -> 10, '5 to 10 mph' -> 7.5 (the middle of the range)."""
    if not text:
        return None
    nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", text)]
    if not nums:
        return None
    return sum(nums[:2]) / len(nums[:2])


def parse_points(body: dict[str, Any]) -> dict[str, Any]:
    p = body["properties"]
    rel = (p.get("relativeLocation") or {}).get("properties") or {}
    return {
        "forecast": p["forecast"],
        "hourly": p["forecastHourly"],
        "grid": p["forecastGridData"],
        "office": p.get("gridId"),
        "near": ", ".join(x for x in (rel.get("city"), rel.get("state")) if x) or None,
    }


def _period(p: dict[str, Any]) -> dict[str, Any]:
    dew = _val(p.get("dewpoint"))
    return {
        "start": _ts(p["startTime"]),
        "end": _ts(p["endTime"]),
        "name": p.get("name") or "",
        "day": bool(p.get("isDaytime")),
        "temp": p.get("temperature"),
        "pop": _val(p.get("probabilityOfPrecipitation")) or 0,
        "wind": wind_mph(p.get("windSpeed")),
        "wind_dir": p.get("windDirection") or None,
        "rh": _val(p.get("relativeHumidity")),
        "dewpoint": None if dew is None else round(c_to_f(float(dew)), 1),
        "short": p.get("shortForecast") or "",
    }


def parse_forecast(body: dict[str, Any]) -> dict[str, Any]:
    """Hourly or day/night forecast: when the Weather Service made it, and its periods."""
    p = body["properties"]
    periods = [_period(x) for x in p.get("periods") or []]
    if not periods:  # an answer with no forecast in it is a failed fetch, not a good one
        raise ValueError("no forecast periods in the answer")
    return {
        "updated": _ts(p["updateTime"]) if p.get("updateTime") else None,
        "periods": periods,
    }


def _duration_s(text: str) -> int:
    m = _DURATION.match(text)
    if not m:
        return 3600
    d, h, mi = (int(x) if x else 0 for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60


def _hourly_values(layer: dict[str, Any], convert: Any) -> dict[str, float]:
    """A grid layer ('2025-01-15T01:00:00+00:00/PT2H' -> value) spread into one value per hour,
    keyed by the hour's epoch (as a string, so it survives JSON)."""
    out: dict[str, float] = {}
    for item in layer.get("values", []):
        if item.get("value") is None:
            continue
        start_s, _, dur = item["validTime"].partition("/")
        start = datetime.fromisoformat(start_s)
        for k in range(max(1, _duration_s(dur) // 3600)):
            out[str(int((start + timedelta(hours=k)).timestamp()))] = round(
                convert(float(item["value"])), 1
            )
    return out


def parse_grid(body: dict[str, Any]) -> dict[str, Any]:
    """From the raw forecast grid only what the hourly forecast lacks: sky cover (%) and wind
    gust (mph), per hour."""
    p = body["properties"]
    return {
        "updated": _ts(p["updateTime"]) if p.get("updateTime") else None,
        "sky": _hourly_values(p.get("skyCover", {}), lambda v: v),
        "gust": _hourly_values(p.get("windGust", {}), lambda v: v * KMH_TO_MPH),
    }


def parse_alerts(body: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for f in body.get("features", []):
        p = f.get("properties", {})
        ends = p.get("ends") or p.get("expires")
        out.append(
            {
                "id": p.get("id") or f.get("id"),
                "event": p.get("event") or "Alert",
                "severity": p.get("severity"),
                "status": p.get("status"),
                # earlier versions of the same alert (an update gets a new id)
                "references": [
                    r["identifier"] for r in p.get("references") or [] if r.get("identifier")
                ],
                "headline": p.get("headline"),
                "description": p.get("description"),
                "instruction": p.get("instruction"),
                "area": p.get("areaDesc"),
                "onset": _ts(p["onset"]) if p.get("onset") else None,
                "ends": _ts(ends) if ends else None,
            }
        )
    return out


def active_alerts(alerts: list[dict[str, Any]], now: int) -> list[dict[str, Any]]:
    """Alerts still in force: an alert whose end time has passed is dropped even if the last
    answer still listed it."""
    return [a for a in alerts if a.get("ends") is None or a["ends"] > now]


def icon(short: str, day: bool) -> str:
    """A Material Design weather icon for the Weather Service's condition words."""
    s = short.lower()
    if "thunder" in s:
        return "weather-lightning-rainy"
    if "snow" in s and ("rain" in s or "sleet" in s or "freezing" in s):
        return "weather-snowy-rainy"
    if "snow" in s or "flurr" in s:
        return "weather-snowy"
    if any(w in s for w in ("rain", "shower", "drizzle", "sleet")):
        return "weather-rainy" if "slight" not in s else "weather-partly-rainy"
    if "fog" in s or "haze" in s or "smoke" in s:
        return "weather-fog"
    if "partly" in s or "mostly sunny" in s or "mostly clear" in s:
        return "weather-partly-cloudy" if day else "weather-night-partly-cloudy"
    if "cloudy" in s or "overcast" in s:
        return "weather-cloudy"
    if "sunny" in s or "clear" in s or "fair" in s:
        return "weather-sunny" if day else "weather-night"
    return "weather-cloudy"
