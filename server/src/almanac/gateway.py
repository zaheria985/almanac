"""Reading the GW2000B gateway's local interface: GET <gateway>/get_livedata_info.

The answer (a made-up sample is in tests/fixtures) is JSON with
groups of items. Values are strings with the unit inside ("2.50 mph", "40%") or in a separate
"unit" key. Items are named by the gateway's hexadecimal ids. The id -> value table below was
matched against Home Assistant's Ecowitt entities.

Units are converted to Almanac's storage units (US units). A unit Almanac
does not know leaves the value blank and is reported, never guessed.
"""

import re
from dataclasses import dataclass, field
from datetime import datetime, tzinfo
from typing import Any

import httpx

from .fields import EXTRA_TEMPS

LIVEDATA_PATH = "/get_livedata_info"

# common_list ids
COMMON_IDS: dict[str, str] = {
    "0x02": "out_temp",
    "0x07": "out_humidity",
    "3": "gw_feels_like",
    "4": "gw_wind_chill",  # absent in calm air; the gateway sends it only when it applies
    "5": "vpd",
    "0x03": "gw_dewpoint",
    "0xA1": "globe_temp",
    "0xA2": "wbgt",
    "0x0B": "wind_speed",
    "0x0C": "wind_gust",
    "0x19": "day_max_gust",
    "0x15": "solar_radiation",
    "0x17": "uv_index",
    "0x0A": "wind_dir",
    "0x6D": "wind_dir_avg10",
}
# piezoRain ids
RAIN_IDS: dict[str, str] = {
    "srain_piezo": "gw_rain_flag",
    "0x0D": "rain_event",
    "0x0E": "rain_rate",
    "0x7D": "rain_hour",
    "0x7C": "rain_24h",
    "0x10": "rain_day",
    "0x11": "rain_week",
    "0x12": "rain_month",
    "0x13": "rain_year",
    "0x14": "rain_total",  # the cumulative counter rain amounts are taken from
}
# "rain" ids: the WH40 tipping bucket. Same ids as piezoRain, stored under
# bucket_ names; the piezo stays the main rain source, the bucket is a check on it.
BUCKET_IDS: dict[str, str] = {
    rid: "bucket_" + name for rid, name in RAIN_IDS.items() if name.startswith("rain_")
}
# A lightning field the WH57 has nothing for yet: "--.-", "", "--/--/---- --:--:--".
_PLACEHOLDER = re.compile(r"^[\s\-./:]*$")
_STRIKE_FORMATS = ("%m/%d/%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S")

_NUMBER = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*(.*?)\s*$")


@dataclass
class Parsed:
    values: dict[str, float | None] = field(default_factory=dict)
    problems: dict[str, str] = field(default_factory=dict)  # name -> why it is blank


def _split(raw: object, unit: object = None) -> tuple[float | None, str]:
    """'2.50 mph' -> (2.5, 'mph'); ('61.0', 'F') -> (61.0, 'F'); 'None' -> (None, '')."""
    if raw is None:
        return None, ""
    m = _NUMBER.match(str(raw))
    if not m:
        return None, ""
    number = float(m.group(1))
    text_unit = m.group(2) or (str(unit) if unit else "")
    return number, text_unit.strip()


def _convert(name: str, value: float, unit: str) -> float | None:
    """To storage units. Returns None for a unit that is not understood."""
    u = unit.lower().replace("°", "").replace(" ", "")
    name = name.removeprefix("bucket_")  # the tipping bucket's rain values convert like the piezo's
    temperature = name in {
        "out_temp",
        "gw_feels_like",
        "gw_wind_chill",
        "gw_dewpoint",
        "globe_temp",
        "wbgt",
        "in_temp",
        *EXTRA_TEMPS,
    }
    if temperature:
        return {"f": value, "c": value * 9 / 5 + 32}.get(u)
    if name in {"wind_speed", "wind_gust", "day_max_gust"}:
        factor = {"mph": 1.0, "km/h": 0.621371, "m/s": 2.236936, "knots": 1.150779}.get(u)
        return None if factor is None else value * factor
    if name == "rain_rate":
        factor = {"in/hr": 1.0, "in/h": 1.0, "mm/hr": 1 / 25.4, "mm/h": 1 / 25.4}.get(u)
        return None if factor is None else value * factor
    if name.startswith("rain_"):
        factor = {"in": 1.0, "mm": 1 / 25.4}.get(u)
        return None if factor is None else value * factor
    if name == "lightning_distance":
        factor = {"mi": 1.0, "km": 0.621371}.get(u)
        return None if factor is None else value * factor
    if name.startswith("pressure_"):
        factor = {"inhg": 1.0, "hpa": 0.0295300, "mmhg": 0.0393701}.get(u)
        return None if factor is None else value * factor
    if name == "vpd":
        factor = {"kpa": 1.0, "hpa": 0.1, "inhg": 3.386389}.get(u)
        return None if factor is None else value * factor
    if name == "solar_radiation":
        return value if u in {"w/m2", "w/m²"} else None
    if name in {"out_humidity", "in_humidity"}:
        return value if u in {"%", ""} else None
    # unitless: directions, UV index, the rain flag, voltages
    return value


def _put(parsed: Parsed, name: str, raw: object, unit: object = None) -> None:
    number, u = _split(raw, unit)
    if number is None:
        parsed.values[name] = None
        if raw is not None and str(raw) != "None":
            parsed.problems[name] = f"unreadable value {raw!r}"
        return
    converted = _convert(name, number, u)
    if converted is None:
        parsed.problems[name] = f"unknown unit {u!r}"
    parsed.values[name] = converted


def _voltage(raw: object) -> float | None:
    number, _ = _split(raw)
    return number


def _placeholder(raw: object) -> bool:
    return raw is None or bool(_PLACEHOLDER.match(str(raw)))


def _parse_strike_time(text: str) -> datetime | None:
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        pass
    for fmt in _STRIKE_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _strike_ts(item: dict[str, Any], zone: tzinfo | None) -> float | None:
    """The last strike's time as epoch seconds, from "date" (ISO) or "timestamp"
    (MM/DD/YYYY HH:MM:SS); the gateway gives local time. None when it has none yet."""
    for key in ("date", "timestamp"):
        raw = item.get(key)
        when = None if _placeholder(raw) else _parse_strike_time(str(raw).strip())
        if when is not None:
            if when.tzinfo is None and zone is not None:
                when = when.replace(tzinfo=zone)
            return float(int(when.timestamp()))
    return None


def _lightning(parsed: Parsed, item: dict[str, Any], zone: tzinfo | None) -> None:
    """The WH57. Placeholders mean "no strike yet": missing, never 0, never a problem."""
    for name, key in (("lightning_count", "count"), ("lightning_distance", "distance")):
        raw = item.get(key)
        if _placeholder(raw):
            parsed.values[name] = None
        else:
            _put(parsed, name, raw, item.get("unit"))
    parsed.values["lightning_last_ts"] = _strike_ts(item, zone)
    if "battery" in item:
        parsed.values["lightning_battery"] = _voltage(item["battery"])


def parse_livedata(payload: dict[str, Any], zone: tzinfo | None = None) -> Parsed:
    """Turn one get_livedata_info answer into named values in storage units. ``zone`` is the
    gateway's local time zone (for the lightning strike time)."""
    parsed = Parsed()
    for item in payload.get("common_list") or []:
        name = COMMON_IDS.get(str(item.get("id")))
        if name is None:
            continue
        _put(parsed, name, item.get("val"), item.get("unit"))
        if name == "globe_temp" and "voltage" in item:
            parsed.values["wn38_voltage"] = _voltage(item["voltage"])
    for item in payload.get("piezoRain") or []:
        name = RAIN_IDS.get(str(item.get("id")))
        if name is None:
            continue
        _put(parsed, name, item.get("val"), item.get("unit"))
        if "voltage" in item:
            parsed.values["wh90_voltage"] = _voltage(item["voltage"])
        if "ws90cap_volt" in item:
            parsed.values["wh90_cap_voltage"] = _voltage(item["ws90cap_volt"])
    for item in payload.get("rain") or []:
        name = BUCKET_IDS.get(str(item.get("id")))
        if name is None:
            continue
        _put(parsed, name, item.get("val"), item.get("unit"))
        if "battery" in item:
            parsed.values["bucket_battery"] = _voltage(item["battery"])
        if "voltage" in item:
            parsed.values["bucket_voltage"] = _voltage(item["voltage"])
    for item in payload.get("lightning") or []:
        if isinstance(item, dict):
            _lightning(parsed, item, zone)
            break  # one WH57
    for item in payload.get("wh25") or []:
        unit = item.get("unit")
        _put(parsed, "in_temp", item.get("intemp"), unit)
        _put(parsed, "in_humidity", item.get("inhumi"))
        _put(parsed, "pressure_abs", item.get("abs"))
        _put(parsed, "pressure_rel", item.get("rel"))
    for item in payload.get("ch_aisle") or []:
        name = f"extra_temp{item.get('channel')}"
        if name in EXTRA_TEMPS:
            _put(parsed, name, item.get("temp"), item.get("unit"))
    return parsed


async def fetch_livedata(client: httpx.AsyncClient, base_url: str) -> dict[str, Any]:
    """One read-only GET. Raises httpx errors and ValueError for a non-object answer."""
    response = await client.get(base_url.rstrip("/") + LIVEDATA_PATH)
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError("gateway answer is not a JSON object")
    return data
