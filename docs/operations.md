# Operations

## Settings

All settings are environment variables (or lines in a `.env` file in the working folder; see
`.env.example` at the top of the repository). Any of them can instead be read from a file with
`ALMANAC_<NAME>_FILE` (for Docker or Swarm secrets); the file wins. A fresh install needs only
`ALMANAC_TZ`, `ALMANAC_GATEWAY_URL`, `ALMANAC_LATITUDE` and `ALMANAC_LONGITUDE`; everything else
is optional and off or neutral until set.

Two settings can be secrets: the Home Assistant token for the lightning-map poller, and the
ingest token for the lightning push. The gateway's live-data page, the Weather Service API,
NOAA and Open-Meteo need no sign-in, key or account. The app's API is read-only except one
write: in push mode (`ALMANAC_STRIKES=push`) Home Assistant posts its current lightning strikes
to `POST /api/v1/strikes/ingest` (body `{"strikes": [{"lat", "lon", "t"}]}`, `t` ISO-8601 with
an offset or epoch seconds; answer `{"accepted": n}`; a bad body is 400 and is not logged). With
`ALMANAC_INGEST_TOKEN` set, that request must carry the token in an `X-Almanac-Token` header (or
`Authorization: Bearer <token>`), otherwise it is refused with 401. In every other mode the
endpoint answers 404. The app has **no login**: keep it on a trusted network.

| Variable | Default | Meaning |
| --- | --- | --- |
| ALMANAC_DATA_DIR | `data` | Folder for `almanac.db` (local disk, never a network share: SQLite needs real file locks) |
| ALMANAC_TZ | `UTC` | IANA time zone for local days and midnights, e.g. `America/Denver`. Set it: UTC is only a fallback. The pages take it from the server |
| ALMANAC_GATEWAY_URL | (empty) | The gateway's local web address, e.g. `http://192.0.2.10`. Empty: nothing is collected |
| ALMANAC_POLL_INTERVAL | `60` | Seconds between polls (10 to 600) |
| ALMANAC_GATEWAY_TIMEOUT | `10` | Seconds per gateway request |
| ALMANAC_COLLECTOR | `auto` | `auto` polls when a gateway address is set; `on` / `off` force it |
| ALMANAC_STATION_START | (empty) | The day the station went into service (`YYYY-MM-DD`); imports start here. Empty: the first day with outdoor readings. The pages count station days from the first day with outdoor readings (never before this day); earlier days come from area history |
| ALMANAC_CALIBRATION | `{}` | JSON offsets added to measured values, e.g. `{"out_temp": -0.5}` |
| ALMANAC_QC_LIMITS | `{}` | JSON overrides of the quality-check limits in `server/src/almanac/qc.py`, e.g. `{"out_temp": {"spike_per_min": 6}}` |
| ALMANAC_STALE_AFTER | `300` | Healthz says `stale` when the last good poll is older than this (seconds) |
| ALMANAC_PLACE_NAME | (empty) | Place name shown on the weather page |
| ALMANAC_LATITUDE, ALMANAC_LONGITUDE | (empty) | Position for the forecast, alerts, air quality, sunrise, sunset, the clear-sky sun, the radar map and the lightning map. 2 decimals is plenty (about 1 km); only 2 decimals are ever sent out. Empty: those parts show a dash |
| ALMANAC_CONTACT | (empty) | Contact added to the User-Agent sent to the Weather Service and NOAA, e.g. an email address or project URL (the Weather Service asks for one). Empty: a generic User-Agent |
| ALMANAC_FORECAST | `auto` | Weather Service forecast and alerts plus air quality: `auto` fetches when the position is set; `on` / `off` |
| ALMANAC_FORECAST_INTERVAL | `3600` | Seconds between forecast and air-quality fetches (at least 600) |
| ALMANAC_ALERT_INTERVAL | `300` | Seconds between Weather Service alert checks (at least 120). Checked before anything else; slow forecast services cannot hold it up. Tests, drills and cancel messages are left out |
| ALMANAC_FORECAST_OLD_AFTER | `7200` | Past this age (s) forecast cards grey out and say how old they are |
| ALMANAC_FORECAST_UNAVAILABLE_AFTER | `43200` | Past this age (s) no forecast numbers are shown: "forecast unavailable since ..." |
| ALMANAC_ALERT_STALE_AFTER | `1200` | Past this age (s) the area box says alerts are unavailable instead of "No active alerts" |
| ALMANAC_NIGHT_START_HOUR, ALMANAC_NIGHT_END_HOUR | `19`, `8` | The Tonight card's night window, local hours (7 pm to 8 am) |
| ALMANAC_BLANKETS | (empty) | Optional horse blanket guidance, JSON list, e.g. `[{"horses": "Pony", "below": [[20, "300 g"], [35, "sheet"]]}]`. A garment applies when the lower of the predicted yard low and the coldest feels-like is below its number; the coldest rule wins. Empty: no blanket lines on the Tonight card |
| ALMANAC_BLANKET_NONE | `no blankets` | What a blanket line says when no rule applies |
| ALMANAC_CALM_WIND_MPH, ALMANAC_CLEAR_SKY_PCT | `5`, `30` | A calm night: forecast night-average wind at or below this; clear: sky cover at or below this |
| ALMANAC_YARD_LEARN_AFTER_NIGHTS | `30` | Scored nights needed (and at least 5 like the coming night) before a learned yard correction is taken off the area forecast; until then nothing is |
| ALMANAC_YARD_WIND_KNOWN_AFTER_NIGHTS | `14` | Nights (each with ALMANAC_YARD_WIND_MIN_HOURS paired hours, default `4`) before the yard wind ratio counts as known |
| ALMANAC_YARD_WIND_RATIO_MIN, ALMANAC_YARD_WIND_RATIO_MAX | `0.2`, `1.0` | Limits on the yard wind ratio |
| ALMANAC_YARD_WIND_LOOKBACK_NIGHTS | `60` | Nights of paired hours the ratio is worked out from (once a day) |
| ALMANAC_FROST_F, ALMANAC_FREEZE_F, ALMANAC_HARD_FREEZE_F | `36`, `32`, `28` | Frost risk: possible at or below 36 (likely if calm), likely at or below 32, hard freeze at or below 28 |
| ALMANAC_HIGH_WIND_GUST_MPH | `30` | High-wind yard warning (measured gust, or forecast gust in the next 12 h as a notice) |
| ALMANAC_HEAVY_RAIN_IN_H | `0.30` | Heavy-rain yard warning (measured rain rate) |
| ALMANAC_HEAT_NOTICE_WBGT, ALMANAC_HEAT_WARNING_WBGT | `80`, `88` | Heat-stress yard warnings (measured WBGT, needs a WN38) |
| ALMANAC_FIRE_HUMIDITY, ALMANAC_FIRE_WIND_MPH, ALMANAC_FIRE_DRY_DAYS | `25`, `15`, `3` | Fire-weather yard warning: humidity at or below, wind at or above, after this many dry days |
| ALMANAC_STATION_SILENT_AFTER | `900` | Station-problem yard warning when no reading for this long (s) |
| ALMANAC_CORS_ORIGINS | (empty) | Browser origins allowed to call the API, comma separated, e.g. `https://ha.example.com`. Empty: only the app's own pages |
| ALMANAC_FRAME_ANCESTORS | (empty) | Pages allowed to frame the weather page (CSP `frame-ancestors`, after `'self'`), comma separated, e.g. your Home Assistant address. Empty: only the app itself |
| ALMANAC_STREAMS | (empty) | Optional live-stream links under the radar, JSON list: `[{"name": "Local storm channel", "url": "https://...", "always": true}]` (`always` marks a 24/7 stream). Empty: the box is hidden |
| ALMANAC_EXTRA_TEMP1_LABEL, ALMANAC_EXTRA_TEMP2_LABEL, ALMANAC_EXTRA_TEMP3_LABEL | (empty) | Names for the gateway's channel 1 to 3 temperature sensors. Empty: "Extra sensor 1" and so on under All readings, and not on the Station tab's list |
| ALMANAC_AREA_PRIMARY | (empty) | NOAA GHCN-Daily station id (e.g. `USC00123456`) for AREA HISTORY: normals, records, calendar. Find one near you with NOAA's Climate Data Online station search. Empty: no area history; the pages say so |
| ALMANAC_AREA_PRIMARY_NAME | (empty) | Display name for it (default: the id) |
| ALMANAC_AREA_CROSSCHECK, ALMANAC_AREA_CROSSCHECK_NAME | (empty) | An optional second station shown beside the first as a cross-check |
| ALMANAC_AREA_START | `1991-01-01` | First day `area-history load` fetches (normals are 1991-2020) |
| ALMANAC_AREA_REFRESH | `on` | Daily in-app refetch of recent area days (NOAA posts them days to weeks late); only once a first load has stored rows. `off` to stop |
| ALMANAC_AREA_REFRESH_HOUR, ALMANAC_AREA_REFRESH_DAYS | `5`, `120` | Refresh at 05:17 local, refetching the last 120 days |
| ALMANAC_AREA_REQUEST_PAUSE | `2.0` | Seconds between NOAA requests |
| ALMANAC_POLLEN_PLACE | (empty) | Town or US ZIP code for the Kleenex pollen forecast (an unofficial endpoint that may stop working). Empty: the pollen rows show a dash |
| ALMANAC_POLLEN_INTERVAL | 14400 | Seconds between pollen fetches (30 minutes after a failure) |
| ALMANAC_STRIKES | `auto` | Lightning map source (network strikes from Home Assistant's Blitzortung integration): `push` = Home Assistant posts strikes to `/api/v1/strikes/ingest` (see `docs/home-assistant.md`; the map counts as live while a push came in the last 6 min); `auto` = the poller runs when the URL, the token and the position are set; `on` / `off` |
| ALMANAC_INGEST_TOKEN | (empty) | Shared token for the push: when set, a push must carry it (`X-Almanac-Token` header or `Authorization: Bearer`). Recommended. Empty: no check |
| ALMANAC_TOWNS | (empty) | Town labels on the lightning map, JSON list: `[{"name": "Springfield", "lat": 39.80, "lon": -89.65}]`. Empty: rings and strikes only |
| ALMANAC_HA_URL | (empty) | Home Assistant address for the poller mode, e.g. `http://homeassistant.local:8123` (GET /api/states) |
| ALMANAC_HA_TOKEN | (empty) | A Home Assistant long-lived access token for the poller mode; best given as a secret with `ALMANAC_HA_TOKEN_FILE`. Never logged |
| ALMANAC_STRIKE_POLL_INTERVAL | `30` | Seconds between Home Assistant strike polls |

A setting with a fixed set of values, an unknown value name in the JSON settings, or an unknown
time zone stops the app at start with a message naming the setting.

## Running locally

Needs `uv` (it installs Python 3.12 and the packages).

    cd server
    uv sync
    make -C .. test                       # ruff, mypy, pytest with the coverage gate
    ALMANAC_DATA_DIR=../data/local ALMANAC_GATEWAY_URL=http://<gateway> \
      uv run uvicorn almanac.main:app --port 8000

Migrations run at start. Then:

- `GET /api/v1/healthz`: database state, collector on/off, time and age of the last saved reading,
  last error, `loops` (each background loop: `running` or `ended`) and `saving` (`failing` when
  readings arrive but cannot be saved: a full disk or a locked database). 503 when the database
  fails or a loop has ended (`"status": "loop_ended"`), because a restart mends those; otherwise
  200. `"stale"` means nothing was saved for ALMANAC_STALE_AFTER: with `saving` `ok` the station is
  silent, with `failing` look at the disk. After a full disk everything carries on by itself.
- `GET /api/v1/current`: the latest reading (checked values, flags with reasons, units, kinds).
- `GET /api/v1/archive?from=...&to=...`: archive records, ISO dates or date-times (local time
  without an offset); default the last 24 hours; at most 31 days.
- `GET /api/v1/daily?from=YYYY-MM-DD&to=YYYY-MM-DD`: daily summaries, inclusive; default the last
  7 days. `avg` is the time-weighted average, `avg_dir` the day's vector-mean wind direction,
  `max_dir` the direction of the peak gust.
- `GET /` (or `/weather`): the weather page.
- `GET /past`: the past-weather page (8 tabs, `#today` ... `#station`); its data comes from
  `GET /api/v1/past/{header,context,day?date=,records,trends?range=24h|7d|30d|ytd|5y&day=,calendar,rain-years,normals?month=&day=,station}`.
- `GET /api/v1/docs`: the generated API page.

One poll without the server: `uv run python -m almanac.cli poll-once` (prints what was stored).

The first archive record appears about 6 minutes after the first poll: an interval is written
once it has ended and the next reading (one poll later, plus 30 seconds) has had time to arrive.

## Taking a false reading out

A sensor fault that passed the quality checks (a false cold spell, a gust that never blew) can be
taken out by hand:

    uv run python -m almanac.cli readings blank --from 2025-01-15T21:00 --to 2025-01-15T21:09 --values out_temp
    uv run python -m almanac.cli readings blank ... --yes     # the same line again, to do it
    uv run python -m almanac.cli readings list                # what is blanked, with ids
    uv run python -m almanac.cli readings undo ID --yes       # put it back exactly as it was

Without `--yes` it only shows how many readings it would blank and which daily lows, highs, totals
and night scores would change. Times are local and both are included; at most 7 days in one go.
`--values` takes names from `server/src/almanac/fields.py`; without it everything but the rain
amounts goes. Figures worked out from a blanked value (dew point, feels like) go with it. The
5-minute rows, daily rows, records and night score are made again. The gateway's own answer is
never changed, and the values taken out are kept for the undo. The app can keep running.

## Area history (NOAA daily climate records)

    uv run python -m almanac.cli area-history load            # 1991-01-01 to today, about 36 requests per station
    uv run python -m almanac.cli area-history refresh         # the last ALMANAC_AREA_REFRESH_DAYS days
    uv run python -m almanac.cli area-history status          # rows, first and last day, gaps per station
    uv run python -m almanac.cli area-history load --from 2020-01-01 --to 2020-12-31

Source: NOAA NCEI Access Data Service, `daily-summaries` (TMAX, TMIN, PRCP, SNOW, with flags);
public, no account, key or token; a plain "Almanac weather station app" User-Agent (plus
ALMANAC_CONTACT when set). Needs ALMANAC_AREA_PRIMARY. Rows go to
`area_daily`, never to the station tables. Running a load again replaces rows by key, so it is
safe to repeat; days NOAA does not have stay absent (a gap, shown as a dash). A value carrying a
NOAA quality flag is stored blank with the flag in `flags`. The app refreshes recent days by
itself each morning once the table has rows.

## History import (Home Assistant hourly statistics)

    uv run python -m almanac.cli import-ha path/to/export.json --map path/to/map.json

The export file (format `almanac-ha-statistics/1`) is JSON:

    {"format": "almanac-ha-statistics/1",
     "exported_at": "2025-01-15T12:00:00+00:00",
     "series": [
       {"statistic_id": "sensor.my_station_outdoor_temperature",
        "unit": "°F",
        "rows": [{"start": 1736899200000, "min": 40.0, "mean": 41.0, "max": 42.0,
                  "change": null}, ...]},
       ...]}

`start` is the start of the hour, in epoch milliseconds (or seconds, or an ISO time with an
offset). The map file says which statistic is which Almanac value and the unit it must have:
`{"sensor.<id>": ["out_temp", "°F"], ...}`; start from `docs/import-map.example.json` and put in
your own entity ids. Statistics not in the map are listed as ignored. A series in the wrong unit is
ignored with the reason, except Home Assistant's vapour pressure deficit in inHg, which is
converted to kPa.

How to produce the file: read Home Assistant's long-term statistics for those ids with
`period=hour` from the day your station started (for example through Home Assistant's
`recorder/statistics_during_period` WebSocket command), and write each statistic's rows as one
series. Keep the file in the
ignored `data/` folder: it is never committed.

What it does: each hour becomes an archive row with source `ha_hourly` (hourly means, rain = the
hour's change of the yearly rain total, gust and rain rate = the hour's highest); the hourly low
and high go to `import_hourly`; the daily summaries of the touched days are rebuilt. Only hours
from ALMANAC_STATION_START, and only hours that end before Almanac's first own reading, are
imported. Running it again with the same file changes nothing (rows are replaced by key).

## Backups

The `backup` service runs `python scripts/backup.py` in the same image: a consistent online copy
of the database, checked with `PRAGMA integrity_check` and a row count per table, gzipped to
`almanac-YYYYmmdd-HHMMSS.db.gz`, once at start and then daily at `BACKUP_AT` (default 03:30) in
the container's `TZ`. Kept are the newest `KEEP` (14) files and one for each of the newest `KEEP`
days, so many restarts in one day cannot push out the nights before it.

A copy with no readings, or with fewer than 90% of the readings of the last good backup, is
refused: the log says `FAILED refused: ...` and no old backup is touched. If the drop is right
(you restored a much older backup), run it once by hand in the backup container:
`python scripts/backup.py --once --accept-fewer`.

`backup-status.json` in the **data** folder (the app cannot see the backup folder) tells how it
went:

| Field | Meaning |
| --- | --- |
| `last_good_ts` | When the last good backup was made (epoch seconds); missing if there never was one |
| `file`, `size_bytes`, `readings` | That backup's file name, its size (gzipped) and the readings in it |
| `last_run_ts` | When a backup last ran, good or not |
| `error` | Why the last run failed; `null` when it was good. Also in `last-error.log` in the backup folder |

### Before a database change

When a new version changes the database, the app first makes a checked copy beside it,
`almanac.db.before-upgrade-from-<version>-<time>`, and keeps the last two. It needs free room of
twice the size of the database; without it the app does not start, changes nothing and says how
much it needs in its log. Each change is all or nothing: if the app is stopped half way, start it
again. While a change has not finished, its copy is called `almanac.db.upgrading-from-<version>`.

To go back to the version before, follow the restore steps below with that copy instead of a
backup (`python scripts/restore.py /data/almanac.db.before-upgrade-...`) and start the old image.
Readings since the upgrade are not in it.

### Restore a backup

Do the steps in this order. The readings since the backup are not in it; they stay in the copy
that step 3 keeps. `<data dir>` and `<backup dir>` are the host folders mounted at `/data` and
`/backups`; the service names are those of a stack called `almanac`. The shipped
`docker-compose.yml` uses named volumes instead of host folders: use the lines marked Compose.

1. **Stop the app and the backup service.** With Docker Swarm set them to zero: Swarm starts a
   container again when it is only stopped or killed.

       docker service scale almanac_almanac=0 almanac_backup=0     # Swarm
       docker compose stop almanac backup                          # Compose

2. **Check that they are down**, on the machine that holds the data. This must print nothing:

       docker ps --format '{{.Names}}' | grep almanac

3. **Put the backup back.** Pick a file from the backup folder and run, with the image the app
   uses:

       docker compose run --rm --no-deps backup ls -l /backups                # Compose
       ls -l <backup dir>                                                     # Swarm
       docker run --rm -v <data dir>:/data -v <backup dir>:/backups <image> \
         python scripts/restore.py /backups/almanac-YYYYmmdd-HHMMSS.db.gz       # Swarm
       docker compose run --rm --no-deps backup \
         python scripts/restore.py /backups/almanac-YYYYmmdd-HHMMSS.db.gz       # Compose

   It checks the backup first (whole, not damaged, has readings), moves the current database and
   its leftover `-wal` and `-shm` files aside as `almanac.db.before-restore-<time>`, puts the
   backup in place and prints how many readings it holds and the time of the last one. If
   something still has the database open, or the backup is no good, it says so and changes
   nothing. Never unpack a backup over `almanac.db` by hand: a leftover `-wal` file damages it.

4. **Check the owner.** The app runs as user 10001 and must own the file:

       docker compose run --rm --no-deps backup ls -ln /data   # Compose; almanac.db: 10001
       ls -ln <data dir>                                       # Swarm; almanac.db: 10001
       sudo chown 10001:10001 <data dir>/almanac.db            # only if it is not

5. **Start again.**

       docker service scale almanac_almanac=1 almanac_backup=1     # Swarm
       docker compose start almanac backup                         # Compose

6. **Check that new readings arrive.** After two minutes `GET /api/v1/healthz` must say
   `"database": "ok"` and `"status": "ok"`, with `last_poll_age_s` under 120. Look again a
   minute later: `last_poll_ok` must have moved on.

Rain that fell between the backup and the restore is counted at the first new reading, so that
day can look too wet. When all is well, delete the `almanac.db.before-restore-*` files; until
then they are the way back (`restore.py` leaves them alone). After going back to a much older
backup, the next nightly backup refuses the smaller database; see `--accept-fewer` above.
