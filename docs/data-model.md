# Data model

One SQLite database, `almanac.db`, in the data folder. Every table that grows is kept forever
(a permanent record); the nightly backup keeps checked copies of the last 14 days. Times are whole
seconds since 1 Jan 1970 UTC ("epoch"); days are local calendar days in `ALMANAC_TZ` (for
example America/Chicago), written `YYYY-MM-DD`. All stored values are in US units (°F, mph, inches,
inHg), except vapour pressure deficit in kPa. The value names and units are listed in
`server/src/almanac/fields.py`; the API's `units` and `kinds` maps repeat them.

## raw_reading: every poll, as received

| Column | Meaning |
| --- | --- |
| id | Row number |
| ts | When Almanac read the gateway (epoch) |
| payload | The gateway's answer, unchanged (JSON text) |
| checked | The values Almanac took from it, in storage units, after calibration and the quality checks, plus rain since the previous reading and the derived values (dew point, wind chill, heat index, feels like). `rain_catchup` (and `bucket_rain_catchup`) is there only on the first reading after more than 10 minutes without one, when the counter had risen: that part of `rain` fell some time during the gap. A value that failed a check is `null` here (JSON) |
| flags | For each value left blank, why: `range: ...`, `spike: ...`, `stuck: ...`, `unknown unit ...`, `blanked: ...` (taken out by hand), or for rain `counter reset ...` (JSON) |

About 526,000 rows a year at one poll a minute.

## archive: one row per 5 minutes (or per imported hour)

| Column | Meaning |
| --- | --- |
| ts | Start of the interval (epoch); the row covers ts to ts + interval_s |
| interval_s | 300 for the station's own records, 3600 for hours imported from Home Assistant |
| source | `station`, or `ha_hourly` for imported hours (never mistaken for full detail) |
| readings | How many polls fell in the interval (0 for imported hours) |
| coverage_s | Seconds of the interval the readings stand for; below 300 means part of it was a gap |
| out_temp ... gw_dewpoint | Time-weighted averages of each value over the interval |
| extra_temp1 ... lightning_battery | The same for the three extra temperature channels, the battery voltages and the battery levels (after an upgrade, the time before it is filled in from the stored readings). Exactly 0 V is a gateway glitch and is left out |
| wind_gust, rain_rate | The highest in the interval |
| bucket_rain_rate | The WH40 tipping bucket's highest rain rate in the interval (a check on the piezo) |
| lightning_count | The WH57's strikes-since-midnight counter: the highest in the interval |
| lightning_distance | The WH57's last-strike distance (miles): the lowest (closest) in the interval |
| rain | Rain in the interval (inches), summed from the counter differences |
| bucket_rain | The tipping bucket's rain in the interval, from its own counter (the piezo stays the main rain source) |
| wind_dir | Average wind direction: the vector mean weighted by speed and time; blank when calm |
| wind_x, wind_y | The average wind as east and north components (mph), kept so a day's direction can be worked out |

An interval with no readings has no row: gaps stay gaps.

## daily_summary: one row per value per local day

| Column | Meaning |
| --- | --- |
| day, obs | The local day and the value name |
| source | `station`, `ha_hourly`, or `mixed` if the day has both |
| min, min_ts | The day's lowest reading and when it happened (from individual readings; for imported hours, Home Assistant's hourly low at the start of that hour) |
| max, max_ts | The highest, likewise |
| sum | Sum of the archive values (meaningful for rain: the day's total) |
| count | Number of archive rows that had the value |
| wsum, sumtime | Value x seconds, and seconds covered; wsum / sumtime is the time-weighted daily average |
| xsum, ysum | For wind_speed: the summed wind vector, giving the day's average direction |
| max_dir | For wind_gust: the wind direction at the moment of the peak gust |

`rain_catchup` and `bucket_rain_catchup` have a row only on days with such rain: `sum` is how much
of the day's `rain` (it is already in it) arrived after a gap, `count` how many times, `max` and
`max_ts` the largest and the reading it was counted at. Readings stored by the first public release carry
no mark.

Rebuilt for a day whenever new archive rows or imported hours land in it. Week, month, year and
all-time figures are computed from these rows.

## import_hourly: Home Assistant's hourly statistics as imported

| Column | Meaning |
| --- | --- |
| hour_ts, obs | Start of the hour (epoch) and the value name |
| min, mean, max | Home Assistant's hourly low, average and high |
| change | For rain: the hour's change of the yearly rain total |

## area_daily: AREA HISTORY, NOAA daily climate records

Its own layer: never mixed into the station tables, and every figure drawn from it is tagged
AREA HISTORY on the pages.

| Column | Meaning |
| --- | --- |
| station, day | NOAA station id (e.g. `USC00123456`) and the local date (`YYYY-MM-DD`); the key |
| tmax, tmin | Daily high and low, °F (the observer's 24 h ending at the observation time, often early morning) |
| prcp, snow | Precipitation and snowfall, inches |
| flags | JSON: per value, why it is blank (a NOAA quality flag, or an unreadable value) |
| fetched_ts | When the row was last fetched (epoch) |

A day NOAA has no row for has no row here. Normals (1991-2020) and records are computed from
these rows when asked, not stored.

## forecast_fetch: every forecast fetched

| Column | Meaning |
| --- | --- |
| ts | When it was fetched |
| url | What was asked for |
| kind | `hourly`, `daily` (day/night periods), `grid` (sky cover and gust per hour), `alerts`, `points` (the Weather Service point lookup), `air` (Open-Meteo air quality) |
| status | The HTTP answer (200 is good; 0 means no answer) |
| body | The answer in parsed, compact form (JSON text, almanac/nws.py), or the error. A forecast whose temperatures are not numbers is stored as an error, never as good |

Kept forever: it is the forecast archive the yard correction and scorecard learn from. About
35,000 rows a year (hourly, daily, grid and air once an hour), about 34 KB an hour in all, so
roughly 0.3 GB a year; the full answers would be about 4 GB. Alerts are checked every 5 minutes but a row is
written only when the answer changes.

## night_score: the nightly scorecard

| Column | Meaning |
| --- | --- |
| evening | The local date the night starts (the window is 7 pm that evening to 8 am the next day) |
| window_start, window_end | The window (epoch) |
| predicted_ts | When the prediction was written: the first forecast after 4 pm that covers the whole night, never rewritten |
| forecast_hours | Window hours the forecast covered; a night it did not wholly cover is not learned from |
| area_low | The Weather Service hourly forecast low for the window |
| yard_low, feels_pred | The app's predicted yard low and coldest feels-like (the one the blankets used: the colder of feels_area and feels_yard) |
| feels_area, feels_yard, wind_ratio | Coldest feels-like with the forecast (area) wind and with the wind scaled to the yard, and the yard wind ratio in use (blank while none) |
| offset, calm_clear | Degrees taken off, and whether the night was forecast calm and clear |
| evening_wind, evening_sky, evening_dewpoint, evening_humidity | The forecast conditions that night (for grouping similar nights) |
| actual_low, actual_low_ts, actual_feels | What the station measured, filled in after the window ends |
| coverage | Share of the window the station's readings cover; nights with more than half an hour missing are not learned from |
| scored_ts | When it was scored |

One row a night, kept forever.

## collector_state: what the collector carries across restarts

| key | Holds |
| --- | --- |
| rain | The last rain counter value and its time, so a restart loses no rain |
| qc | Per value: the last accepted value and time (spike check), the last value, when it last changed and when it last came (stuck check) |
| archive_cursor | The start of the next 5-minute interval to write |
| last_poll | Time of the last good poll, and the last error with its time |
| blanked:ID | One `readings blank` by hand: its two times and every value it took out, for `readings undo`. Gone after the undo |

## Lightning map strikes: area_strike and strike_hour

Network strikes (Blitzortung, from Home Assistant) are held in memory for an hour for the LIGHTNING
card's map and kept forever for the history pages. area_strike has one row per
strike within 60 miles: its time and the miles east and north of home (0.1 mi); no strike
coordinates are kept. strike_hour has one row for each hour in which the feed was heard, so an
hour without strikes can be told from an hour without the feed. The card's numbers stay the WH57
rows in the archive.
