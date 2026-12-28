"""The names Almanac uses for every value, and their storage units (US units throughout,
°F, mph, inches, inHg). Conversion to other units happens only at
display. Vapour pressure deficit stays in kPa (no one reads it in inHg).

Kinds: "measured" by the station, "calculated" by Almanac from
station readings, or "gateway" (a figure the gateway works out itself, kept beside ours for the
comparison).
"""

from typing import Literal

Kind = Literal["measured", "calculated", "gateway"]

# name -> (unit, kind, description)
FIELDS: dict[str, tuple[str, Kind, str]] = {
    "out_temp": ("°F", "measured", "outdoor air temperature (WH90)"),
    "out_humidity": ("%", "measured", "outdoor relative humidity (WH90)"),
    "dewpoint": ("°F", "calculated", "dew point, Magnus formula"),
    "feels_like": ("°F", "calculated", "feels like, US Weather Service convention"),
    "wind_chill": ("°F", "calculated", "wind chill, Weather Service 2001 formula"),
    "heat_index": ("°F", "calculated", "heat index, Weather Service Rothfusz regression"),
    "wind_speed": ("mph", "measured", "wind speed (WH90)"),
    "wind_gust": ("mph", "measured", "wind gust (WH90)"),
    "wind_dir": ("°", "measured", "wind direction, degrees from north (WH90)"),
    "wind_dir_avg10": ("°", "gateway", "the gateway's own 10-minute average direction"),
    "day_max_gust": ("mph", "gateway", "the gateway's highest gust since midnight"),
    "solar_radiation": ("W/m²", "measured", "solar radiation (WH90)"),
    "uv_index": ("index", "measured", "UV index (WH90)"),
    "globe_temp": ("°F", "measured", "black globe temperature (WN38)"),
    "wbgt": ("°F", "measured", "wet bulb globe temperature (WN38 with the WH90)"),
    "vpd": ("kPa", "gateway", "vapour pressure deficit, worked out by the gateway"),
    "pressure_abs": ("inHg", "measured", "station (absolute) pressure (gateway sensor)"),
    "pressure_rel": ("inHg", "gateway", "the gateway's relative (sea-level) pressure"),
    "in_temp": ("°F", "measured", "indoor temperature at the gateway"),
    "in_humidity": ("%", "measured", "indoor humidity at the gateway"),
    "rain_rate": ("in/h", "measured", "piezo rain rate (WH90)"),
    "rain": ("in", "calculated", "rain since the previous reading, from the counter"),
    "rain_catchup": ("in", "calculated", "the part of rain that fell unseen, during a gap"),
    "rain_total": ("in", "measured", "the gateway's cumulative piezo rain counter"),
    "rain_event": ("in", "gateway", "the gateway's rain event total"),
    "rain_hour": ("in", "gateway", "the gateway's rain in the last hour"),
    "rain_24h": ("in", "gateway", "the gateway's rain in the last 24 hours"),
    "rain_day": ("in", "gateway", "the gateway's rain since midnight"),
    "rain_week": ("in", "gateway", "the gateway's rain this week"),
    "rain_month": ("in", "gateway", "the gateway's rain this month"),
    "rain_year": ("in", "gateway", "the gateway's rain this year"),
    "bucket_rain_rate": ("in/h", "measured", "tipping-bucket rain rate (WH40)"),
    "bucket_rain": ("in", "calculated", "bucket rain since the previous reading, from its counter"),
    "bucket_rain_catchup": ("in", "calculated", "the part of bucket_rain that fell in a gap"),
    "bucket_rain_total": ("in", "measured", "the gateway's cumulative tipping-bucket counter"),
    "bucket_rain_event": ("in", "gateway", "the gateway's bucket rain event total"),
    "bucket_rain_hour": ("in", "gateway", "the gateway's bucket rain in the last hour"),
    "bucket_rain_24h": ("in", "gateway", "the gateway's bucket rain in the last 24 hours"),
    "bucket_rain_day": ("in", "gateway", "the gateway's bucket rain since midnight"),
    "bucket_rain_week": ("in", "gateway", "the gateway's bucket rain this week"),
    "bucket_rain_month": ("in", "gateway", "the gateway's bucket rain this month"),
    "bucket_rain_year": ("in", "gateway", "the gateway's bucket rain this year"),
    "bucket_battery": ("0-5", "measured", "WH40 battery level"),
    "bucket_voltage": ("V", "measured", "WH40 battery voltage"),
    "lightning_count": ("strikes", "measured", "WH57 strikes since midnight (gateway day counter)"),
    "lightning_distance": ("mi", "measured", "WH57 distance of the last strike"),
    "lightning_last_ts": ("epoch s", "measured", "WH57 time of the last strike"),
    "lightning_battery": ("0-5", "measured", "WH57 battery level"),
    "gw_rain_flag": ("0/1", "gateway", "the gateway's raining flag: NEVER used for raining"),
    "gw_feels_like": ("°F", "gateway", "the gateway's own feels like"),
    "gw_dewpoint": ("°F", "gateway", "the gateway's own dew point"),
    "gw_wind_chill": ("°F", "gateway", "the gateway's own wind chill (only when it sends one)"),
    "extra_temp1": ("°F", "measured", "channel 1 extra temperature sensor (not outdoor)"),
    "extra_temp2": ("°F", "measured", "channel 2 extra temperature sensor (not outdoor)"),
    "extra_temp3": ("°F", "measured", "channel 3 extra temperature sensor (not outdoor)"),
    "wh90_voltage": ("V", "measured", "WH90 battery voltage"),
    "wh90_cap_voltage": ("V", "measured", "WH90 super-capacitor voltage"),
    "wn38_voltage": ("V", "measured", "WN38 globe sensor battery voltage"),
}

EXTRA_TEMPS = ("extra_temp1", "extra_temp2", "extra_temp3")
# Exactly 0 V is a gateway glitch, not a battery reading: kept in the reading, left out above it.
VOLTAGES = ("wh90_voltage", "wh90_cap_voltage", "wn38_voltage", "bucket_voltage")
# Values the archive did not keep at first; archive.backfill fills them in for the time before.
ADDED_LATER = (*EXTRA_TEMPS, *VOLTAGES, "bucket_battery", "lightning_battery")

# Values averaged over time in the 5-minute archive.
AVERAGED = (
    "out_temp",
    "out_humidity",
    "dewpoint",
    "feels_like",
    "wind_chill",
    "heat_index",
    "wind_speed",
    "solar_radiation",
    "uv_index",
    "globe_temp",
    "wbgt",
    "vpd",
    "pressure_abs",
    "pressure_rel",
    "in_temp",
    "in_humidity",
    "gw_feels_like",
    "gw_dewpoint",
    *ADDED_LATER,
)
# Values kept as the highest in the interval. lightning_count is a running day counter, so its
# highest is the count so far.
MAXIMUM = ("wind_gust", "rain_rate", "bucket_rain_rate", "lightning_count")
# Values kept as the lowest in the interval (the closest strike).
MINIMUM = ("lightning_distance",)
# Values summed over the interval.
SUMMED = ("rain", "bucket_rain")
# Rain counted at the first reading after a gap: part of the sums above, not on top of them. On the
# reading, and as a daily summary row (only on days that have any); no archive column.
CATCHUP = ("rain_catchup", "bucket_rain_catchup")
# Every value column of the archive table; wind_dir is the speed-weighted vector mean, and
# wind_x / wind_y are its time-weighted vector components (mph), kept so daily summaries can
# build their own vector mean.
ARCHIVE_VALUES = (*AVERAGED, *MAXIMUM, *MINIMUM, *SUMMED, "wind_dir")
ARCHIVE_COLUMNS = (*ARCHIVE_VALUES, "wind_x", "wind_y")
# Values that get a row per day in the daily summaries.
DAILY_OBS = (*AVERAGED, *MAXIMUM, *MINIMUM, *SUMMED)


def units() -> dict[str, str]:
    return {name: spec[0] for name, spec in FIELDS.items()}
