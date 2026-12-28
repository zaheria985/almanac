"""History import: Home Assistant's hourly long-term statistics for the station, from an export
FILE, into the archive and daily layers (the design notes, Data, "History import").

File format "almanac-ha-statistics/1" (JSON, described in docs/operations.md):

    {"format": "almanac-ha-statistics/1",
     "exported_at": "2025-01-15T12:00:00+00:00",
     "series": [{"statistic_id": "sensor.<id>", "unit": "°F",
                 "rows": [{"start": <epoch ms or ISO time>, "min": .., "mean": .., "max": ..,
                           "change": ..}, ...]}, ...]}

Each hour becomes one archive row with interval_s 3600 and source "ha_hourly" (marked, so it is
never mistaken for full-detail data) holding the hourly means; Home Assistant's hourly low and
high go to import_hourly so the daily summaries keep the real extremes. Rain per hour is the
hourly "change" of the yearly piezo total (Home Assistant has already handled its resets; a
negative change counts as no rain).

Rules: only hours from the station start date, and only hours that end before the first reading
Almanac collected itself (station data always wins). Running it again with the same file gives
the same rows (rows are replaced by key, never added twice).
"""

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import Connection

from .archive import local_day, rebuild_daily, upsert_archive
from .config import Settings
from .fields import ARCHIVE_COLUMNS, FIELDS
from .models import archive, import_hourly, raw_reading

log = logging.getLogger("almanac.importer")

FORMAT = "almanac-ha-statistics/1"
HOUR = 3600

# The map from Home Assistant statistic ids to Almanac values comes from a JSON file given to
# the command (python -m almanac.cli import-ha EXPORT --map MAP), shaped
#     {"sensor.<your outdoor temperature>": ["out_temp", "°F"], ...}
# i.e. statistic id -> [Almanac value (almanac/fields.py), expected unit];
# docs/import-map.example.json is a starting point. The gateway's own dew point and feels
# like go to gw_* (Almanac's own formulas need the full-detail readings).
StatMap = dict[str, tuple[str, str]]


def load_map(path: Path) -> StatMap:
    """Read and check a statistic map file (see above)."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("the map file must hold a JSON object")
    out: StatMap = {}
    for sid, target in raw.items():
        if not (isinstance(target, list) and len(target) == 2 and target[0] in FIELDS):
            raise ValueError(f"map entry {sid!r}: needs [Almanac value, unit] with a known value")
        out[str(sid)] = (str(target[0]), str(target[1]))
    return out


# Home Assistant shows the vapour pressure deficit in inHg; Almanac keeps it in kPa.
CONVERT: dict[tuple[str, str], float] = {("vpd", "inhg"): 3.386389}


def _unit_key(unit: str | None) -> str:
    u = (unit or "").lower().replace("°", "").replace("²", "2").replace(" ", "")
    return u.replace("/hr", "/h")


@dataclass
class ImportResult:
    hours: int = 0
    skipped_hours: int = 0
    series_used: list[str] = field(default_factory=list)
    series_ignored: dict[str, str] = field(default_factory=dict)
    days: list[str] = field(default_factory=list)


def _start_ts(value: Any) -> int:
    if isinstance(value, int | float):
        return int(value / 1000) if value > 10**11 else int(value)
    return int(datetime.fromisoformat(str(value)).timestamp())


def import_statistics(
    conn: Connection, data: dict[str, Any], settings: Settings, stat_map: StatMap
) -> ImportResult:
    if data.get("format") != FORMAT:
        raise ValueError(f"not an {FORMAT} file (format={data.get('format')!r})")
    result = ImportResult()
    first_station = conn.execute(select(func.min(raw_reading.c.ts))).scalar()
    cutoff = (
        float("inf") if first_station is None else int(first_station) - int(first_station) % HOUR
    )
    zone = settings.zone
    first_day = settings.station_start  # unset: no lower bound (the import fills the start)
    start = (
        float("-inf")
        if first_day is None
        else int(datetime(first_day.year, first_day.month, first_day.day, tzinfo=zone).timestamp())
    )

    hours: dict[int, dict[str, dict[str, Any]]] = {}
    for series in data.get("series") or []:
        sid = str(series.get("statistic_id"))
        if sid not in stat_map:
            result.series_ignored[sid] = "not in the map file"
            continue
        obs, unit = stat_map[sid]
        factor = 1.0
        given = _unit_key(series.get("unit"))
        if unit and given != _unit_key(unit):
            if (obs, given) not in CONVERT:
                result.series_ignored[sid] = f"unit {series.get('unit')!r}, expected {unit!r}"
                continue
            factor = CONVERT[(obs, given)]
        result.series_used.append(sid)
        for stat_row in series.get("rows") or []:
            scaled = {
                k: (v * factor if k in ("min", "mean", "max", "change") and v is not None else v)
                for k, v in stat_row.items()
            }
            hours.setdefault(_start_ts(stat_row["start"]), {})[obs] = scaled

    station_hours = {
        int(t) - int(t) % HOUR
        for (t,) in conn.execute(select(archive.c.ts).where(archive.c.source == "station"))
    }
    days: set[str] = set()
    for hour_ts in sorted(hours):
        if hour_ts < start or hour_ts + HOUR > cutoff or hour_ts in station_hours:
            result.skipped_hours += 1
            continue
        row: dict[str, Any] = dict.fromkeys(ARCHIVE_COLUMNS)
        for obs, stats in hours[hour_ts].items():
            stmt = sqlite_insert(import_hourly).values(
                hour_ts=hour_ts,
                obs=obs,
                min=stats.get("min"),
                mean=stats.get("mean"),
                max=stats.get("max"),
                change=stats.get("change"),
            )
            conn.execute(
                stmt.on_conflict_do_update(
                    index_elements=["hour_ts", "obs"],
                    set_={c: stmt.excluded[c] for c in ("min", "mean", "max", "change")},
                )
            )
            if obs == "rain":
                change = stats.get("change")
                row["rain"] = None if change is None else max(0.0, float(change))
            elif obs in ("wind_gust", "rain_rate"):
                row[obs] = stats.get("max")
            else:
                row[obs] = stats.get("mean")
        upsert_archive(
            conn,
            {
                "ts": hour_ts,
                "interval_s": HOUR,
                "source": "ha_hourly",
                "readings": 0,
                "coverage_s": float(HOUR),
                **row,
            },
        )
        result.hours += 1
        days.add(local_day(hour_ts, zone))
    for day in sorted(days):
        rebuild_daily(conn, day, zone)
    result.days = sorted(days)
    log.info("imported %s hours over %s days", result.hours, len(days))
    return result


def load_file(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("the export file must hold a JSON object")
    return data
