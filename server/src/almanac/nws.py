"""Parsing the National Weather Service public API (api.weather.gov) into the small shapes the
app keeps and shows. Pure functions; fetching lives in almanac/forecast.py.

Only what the page and the yard predictions use is kept: per hour the temperature, rain chance,
wind, humidity, dew point and condition words; per day/night period the same; from the raw grid
the sky cover and wind gust per hour; and the active alerts with their official wording.

The Weather Service has announced that temperature and windSpeed will change from ``46`` and
``"5 to 10 mph"`` to ``{"unitCode": "wmoUnit:degF", "value": 46}``; both shapes are read, by unit.
"""

import logging
import math
import re
from datetime import datetime, timedelta
from typing import Any

from .formulas import c_to_f

log = logging.getLogger("almanac.nws")

KMH_TO_MPH = 0.621371
TO_MPH = {"km_h-1": KMH_TO_MPH, "m_s-1": 2.236936, "mi_h-1": 1.0, "mph": 1.0}
_DURATION = re.compile(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?$")


def _ts(iso: str) -> int:
    return int(datetime.fromisoformat(iso).timestamp())


def _val(obj: Any) -> Any:
    return obj.get("value") if isinstance(obj, dict) else obj


def is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _number(obj: Any) -> float | None:
    """A plain number or a {"value": number}; anything else is missing."""
    value = _val(obj)
    return value if is_number(value) else None


def _unit(obj: dict[str, Any]) -> str:
    """'wmoUnit:degF' -> 'degF'."""
    return str(obj.get("unitCode") or "").rsplit(":", 1)[-1]


def temp_f(obj: Any, unit: str | None = "F") -> float | None:
    """A temperature in °F: a number in ``unit`` (F or C), or an object with its own unitCode.
    None when there is no number; ValueError for a unit that is not known."""
    value = _number(obj)
    if value is None:
        return None
    if isinstance(obj, dict):
        unit = _unit(obj) or unit
    if unit in ("F", "degF"):
        return value
    if unit in ("C", "degC"):
        return round(c_to_f(float(value)), 1)
    raise ValueError(f"unknown temperature unit {unit!r}")


def wind_mph(wind: Any) -> float | None:
    """'10 mph' -> 10, '5 to 10 mph' -> 7.5 (the middle of the range), or an object with its own
    unitCode and a value or a minValue and maxValue. ValueError for a unit that is not known."""
    if isinstance(wind, dict):
        found = [_number(wind.get("value"))]
        if found[0] is None:
            found = [_number(wind.get("minValue")), _number(wind.get("maxValue"))]
        values = [v for v in found if v is not None]
        if not values:
            return None
        if _unit(wind) not in TO_MPH:
            raise ValueError(f"unknown wind unit {wind.get('unitCode')!r}")
        return round(sum(values) / len(values) * TO_MPH[_unit(wind)], 1)
    if wind is not None and not isinstance(wind, str):
        raise ValueError(f"wind speed without a unit: {wind!r}")
    text = wind or ""
    nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", text)]
    if not nums:
        return None
    return sum(nums[:2]) / len(nums[:2])


def parse_points(body: dict[str, Any]) -> dict[str, Any]:
    p = body["properties"]
    rel = (p.get("relativeLocation") or {}).get("properties") or {}
    for name in ("forecast", "forecastHourly", "forecastGridData"):
        if not str(p.get(name) or "").startswith("https://"):
            raise ValueError(f"no {name} address in the answer")
    return {
        "forecast": p["forecast"],
        "hourly": p["forecastHourly"],
        "grid": p["forecastGridData"],
        "office": p.get("gridId"),
        "near": ", ".join(x for x in (rel.get("city"), rel.get("state")) if x) or None,
    }


def _period(p: dict[str, Any]) -> dict[str, Any]:
    temp = temp_f(p.get("temperature"), p.get("temperatureUnit") or "F")
    if temp is None:  # a forecast without it is no use: refused, so the last good one stays
        raise ValueError(f"temperature is not a number: {p.get('temperature')!r}")
    dew = temp_f(p.get("dewpoint"), "C")
    return {
        "start": _ts(p["startTime"]),
        "end": _ts(p["endTime"]),
        "name": p.get("name") or "",
        "day": bool(p.get("isDaytime")),
        "temp": temp,
        "pop": _number(p.get("probabilityOfPrecipitation")) or 0,
        "wind": wind_mph(p.get("windSpeed")),
        "wind_dir": p.get("windDirection") or None,
        "rh": _number(p.get("relativeHumidity")),
        "dewpoint": None if dew is None else round(dew, 1),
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


def usable(kind: str, body: Any) -> bool:
    """Whether a stored answer can be shown. An older release could store a forecast
    whose temperatures were not numbers; read back, it would take the whole page down."""
    if kind not in ("hourly", "daily"):
        return True
    try:
        return all(
            is_number(p["temp"])
            and all(p.get(k) is None or is_number(p[k]) for k in ("wind", "pop", "rh", "dewpoint"))
            for p in body["periods"]
        )
    except (KeyError, TypeError, AttributeError):
        return False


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


def _alert(feature: dict[str, Any]) -> dict[str, Any]:
    p = feature["properties"]
    ends = p.get("ends") or p.get("expires")
    return {
        "id": p.get("id") or feature.get("id"),
        "event": p.get("event") or "Alert",
        "severity": p.get("severity"),
        "status": p.get("status"),
        # earlier versions of the same alert (an update gets a new id)
        "references": [r["identifier"] for r in p.get("references") or [] if r.get("identifier")],
        "headline": p.get("headline"),
        "description": p.get("description"),
        "instruction": p.get("instruction"),
        "area": p.get("areaDesc"),
        "onset": _ts(p["onset"]) if p.get("onset") else None,
        "ends": _ts(ends) if ends else None,
    }


def parse_alerts(body: dict[str, Any]) -> list[dict[str, Any]]:
    """The alerts in an answer. Only an empty list means "no alerts": an answer without a list,
    or with nothing readable in it, raises, so the alerts already known stay. One unreadable
    alert is left out and logged, and the others are kept. Tests, drills and the like (a status
    other than Actual) and Cancel messages are not warnings in force: they are left out too."""
    features = body.get("features")
    if not isinstance(features, list):
        raise ValueError("no list of alerts in the answer")
    out = []
    unreadable = 0
    for f in features:
        try:
            alert = _alert(f)
            if (alert["status"] or "Actual") != "Actual":
                log.info("alert left out, status %s: %s", alert["status"], alert["event"])
            elif f["properties"].get("messageType") == "Cancel":
                log.info("alert left out, a cancel message: %s", alert["event"])
            else:
                out.append(alert)
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            unreadable += 1
            log.warning("alert left out, not readable (%s: %s): %.300s", type(exc).__name__, exc, f)
    if unreadable and not out:
        raise ValueError(f"{unreadable} alerts in the answer could not be read, and no other")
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
