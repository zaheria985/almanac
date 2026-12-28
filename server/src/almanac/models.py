"""Database tables (SQLAlchemy Core). Plain-words description: docs/data-model.md.

Times are whole seconds since 1970 UTC ("epoch"); local days are 'YYYY-MM-DD' strings in the
configured zone. Every table that grows says how long its rows are kept.
"""

from sqlalchemy import (
    Column,
    Float,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
)

from .fields import ARCHIVE_COLUMNS

metadata = MetaData()

# Layer 1: every poll as received. Kept forever.
raw_reading = Table(
    "raw_reading",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("ts", Integer, nullable=False),
    Column("payload", Text, nullable=False),  # the gateway's answer, unchanged
    Column("checked", Text, nullable=False),  # JSON: checked values in storage units
    Column("flags", Text, nullable=False),  # JSON: name -> why it was left blank
    Index("ix_raw_reading_ts", "ts"),
)

# Layer 2: one row per 5 minutes (station) or per hour (imported). Kept forever.
archive = Table(
    "archive",
    metadata,
    Column("ts", Integer, primary_key=True, autoincrement=False),  # interval start
    Column("interval_s", Integer, nullable=False),
    Column("source", String(16), nullable=False),  # "station" or "ha_hourly"
    Column("readings", Integer, nullable=False),
    Column("coverage_s", Float, nullable=False),
    *[Column(name, Float, nullable=True) for name in ARCHIVE_COLUMNS],
)

# Layer 3: per value per local day. Kept forever; rebuilt from layers 1 and 2 when they change.
daily_summary = Table(
    "daily_summary",
    metadata,
    Column("day", String(10), primary_key=True),
    Column("obs", String(32), primary_key=True),
    Column("source", String(16), nullable=False),  # "station", "ha_hourly" or "mixed"
    Column("min", Float),
    Column("min_ts", Integer),
    Column("max", Float),
    Column("max_ts", Integer),
    Column("sum", Float),
    Column("count", Integer, nullable=False),
    Column("wsum", Float),
    Column("sumtime", Float),
    Column("xsum", Float),  # wind_speed only: time-weighted vector sums
    Column("ysum", Float),
    Column("max_dir", Float),  # wind_gust only: direction at the peak gust
)

# Home Assistant's hourly statistics, as imported (min/mean/max per value per hour). Kept forever.
import_hourly = Table(
    "import_hourly",
    metadata,
    Column("hour_ts", Integer, primary_key=True, autoincrement=False),
    Column("obs", String(32), primary_key=True),
    Column("min", Float),
    Column("mean", Float),
    Column("max", Float),
    Column("change", Float),
)

# Each Weather Service forecast fetched, with its fetch time. Kept forever (yard correction).
forecast_fetch = Table(
    "forecast_fetch",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("ts", Integer, nullable=False),
    Column("url", Text, nullable=False),
    # "hourly" / "daily" / "grid" / "alerts" (Weather Service), "air" (Open-Meteo), "points",
    # "pollen" (Kleenex pollen forecast).
    # Rows from the first versions (raw hourly bodies) carry "hourly".
    Column("kind", String(16), nullable=False, server_default="hourly"),
    Column("status", Integer, nullable=False),  # HTTP status, 0 for no answer
    Column("body", Text, nullable=False),  # the parsed forecast (JSON), or the error
    Index("ix_forecast_fetch_ts", "ts"),
    Index("ix_forecast_fetch_kind_ts", "kind", "ts"),
)

# The nightly scorecard: the afternoon's yard prediction for a night, written once, and what the
# station then measured. One row per night, kept forever (yard correction, prediction history).
night_score = Table(
    "night_score",
    metadata,
    Column("evening", String(10), primary_key=True),  # local date the night starts
    Column("window_start", Integer, nullable=False),
    Column("window_end", Integer, nullable=False),
    Column("predicted_ts", Integer, nullable=False),
    Column("forecast_hours", Integer, nullable=False),  # window hours the forecast covered
    Column("area_low", Float),  # Weather Service hourly forecast low for the window
    Column("yard_low", Float),  # the app's predicted yard low
    Column("feels_pred", Float),  # predicted coldest feels-like (the one the blankets used)
    Column("feels_area", Float),  # coldest feels-like with the forecast (area) wind
    Column("feels_yard", Float),  # coldest feels-like with the wind scaled to the yard
    Column("wind_ratio", Float),  # yard wind ratio in use that afternoon (None: none yet)
    Column("offset", Float),  # degrees taken off the area forecast
    Column("calm_clear", Integer, nullable=False),
    Column("evening_wind", Float),  # forecast night-average wind (mph)
    Column("evening_sky", Float),  # forecast night-average sky cover (%)
    Column("evening_dewpoint", Float),  # forecast dew point at the window start
    Column("evening_humidity", Float),
    Column("actual_low", Float),  # measured at the station
    Column("actual_low_ts", Integer),
    Column("actual_feels", Float),
    Column("coverage", Float),  # share of the window the station's readings cover
    Column("scored_ts", Integer),
)

# AREA HISTORY: NOAA daily summaries (GHCN-Daily) for nearby climate stations, one row per
# station per day as NOAA dates it. A separate layer: never mixed into the station tables. A day
# NOAA has no row for has no row here (gaps stay gaps); a value NOAA flagged as failing its
# quality checks is stored blank with the flag in ``flags``. Kept forever; refreshed in place.
area_daily = Table(
    "area_daily",
    metadata,
    Column("station", String(16), primary_key=True),
    Column("day", String(10), primary_key=True),
    Column("tmax", Float),  # °F
    Column("tmin", Float),  # °F
    Column("prcp", Float),  # inches
    Column("snow", Float),  # inches of snowfall
    Column("flags", Text, nullable=False, server_default="{}"),  # JSON: value -> NOAA flags
    Column("fetched_ts", Integer, nullable=False),
)

# Network lightning strikes within 60 miles (Blitzortung, from Home Assistant), kept forever as
# miles east and north of home, never as coordinates. ``strike_hour``: the hours in which the feed
# was heard, so an hour without strikes can be told from an hour without the feed.
area_strike = Table(
    "area_strike",
    metadata,
    Column("ts", Float, primary_key=True),
    Column("east", Float, primary_key=True),
    Column("north", Float, primary_key=True),
)
strike_hour = Table(
    "strike_hour",
    metadata,
    Column("hour_ts", Integer, primary_key=True, autoincrement=False),
)

# Small key -> JSON values the collector carries across restarts (rain counter, quality-check
# state, archive cursor, last poll). A fixed handful of rows.
collector_state = Table(
    "collector_state",
    metadata,
    Column("key", String(64), primary_key=True),
    Column("value", Text, nullable=False),
    Column("updated_ts", Integer, nullable=False),
)
