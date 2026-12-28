# Almanac

A self-hosted web app for an Ecowitt home weather station. It reads the gateway on your own
network about once a minute, keeps every reading in a local SQLite database, works out the
values that matter (feels like, dew point, rain totals, records, frost risk, heat stress) with
named, published formulas, and serves two pages: a live weather page and a past-weather
almanac. It adds the National Weather Service forecast and alerts, air quality, pollen, a radar
map and, optionally, a lightning map and a horse-blanket guide.

Tap a reading to see its history by day, week, month or year. During a severe weather warning the
weather page switches to a storm display. A false reading can be taken out, and put back, with one
command ([docs/operations.md](docs/operations.md)).

![The weather page with sample data](docs/screens/weather-desktop.png)

<img src="docs/screens/weather-phone.png" alt="The weather page on a phone" width="280">

**United States only.** Forecasts and alerts come from the National Weather Service, area
history from NOAA climate stations, pollen from a US-only source, and everything is shown in
US units (°F, mph, inches). There is no metric or non-US support in this release.

## What it was built for

- **Ecowitt GW2000B** gateway (read over its local web page, `GET /get_livedata_info`; nothing
  goes through the Ecowitt cloud) with a **WS90** outdoor array (temperature, humidity, wind,
  solar, UV, piezo rain).
- Optional sensors it understands: **WH40** rain bucket, **WH57** lightning detector, **WN38**
  black-globe thermometer (heat stress, WBGT), **WH25**-style indoor/pressure readings, and up to
  three extra channel temperature sensors.

Other Ecowitt gateways that serve the same local live-data page may work but are untested.

## Quick start (Docker Compose)

```sh
git clone https://github.com/zaheria985/almanac.git
cd almanac
cp .env.example .env        # then edit .env: at least ALMANAC_TZ, ALMANAC_GATEWAY_URL,
                            # ALMANAC_LATITUDE, ALMANAC_LONGITUDE, ALMANAC_PLACE_NAME
docker compose up -d --build
```

Open `http://<host>:8000/`. The past-weather pages are at `/past`, the API description at
`/api/v1/docs`, a health check at `/api/v1/healthz`.

The image runs as uid 10001. `docker-compose.yml` uses named volumes, which just work; if you
change them to host folders, create those first and `chown 10001` them. Keep the data on local
disk: SQLite over a network share is not safe.

Without Docker: install [uv](https://docs.astral.sh/uv/), then

```sh
cd server
uv sync
ALMANAC_TZ=America/Chicago ALMANAC_GATEWAY_URL=http://192.0.2.10 uv run uvicorn almanac.main:app --port 8000
```

(A `.env` file in the folder you start from, here `server`, is read too.) Tests and checks: `make test`.

## Settings

Everything is an environment variable (or a line in `.env`). [`.env.example`](.env.example) has
every setting with a comment; [docs/operations.md](docs/operations.md) has the full table with
defaults. With nothing set the app starts and shows "not set up" states instead of errors.

| You want | Set |
| --- | --- |
| Live readings | `ALMANAC_GATEWAY_URL` (the gateway's LAN address) |
| Correct local days and times | `ALMANAC_TZ` (default UTC) |
| Forecast, alerts, air quality, sunrise/sunset, radar | `ALMANAC_LATITUDE`, `ALMANAC_LONGITUDE` (2 decimals), `ALMANAC_PLACE_NAME`; please also `ALMANAC_CONTACT` |
| Pollen | `ALMANAC_POLLEN_PLACE` (US ZIP code or town) |
| Normals, records and "vs normal" | `ALMANAC_AREA_PRIMARY` (a NOAA GHCN-Daily station id near you), then run the area-history load once |
| Horse blanket lines on the Tonight card | `ALMANAC_BLANKETS` |
| Lightning map | `ALMANAC_STRIKES=push`, `ALMANAC_INGEST_TOKEN`, optional `ALMANAC_TOWNS` (see [docs/home-assistant.md](docs/home-assistant.md)) |
| Live-stream links under the radar | `ALMANAC_STREAMS` |
| Embedding in Home Assistant | `ALMANAC_FRAME_ANCESTORS`, `ALMANAC_CORS_ORIGINS` |

### What happens when an optional part is off

| Part | Off when | What the page shows |
| --- | --- | --- |
| Station readings | no gateway address | dashes; the station box says no reading yet |
| Forecast, alerts, air quality, radar | no position | a dash or "radar needs the place's position" |
| Pollen | no pollen place | pollen rows show a dash |
| Area history | no area station, or not loaded yet | "no area history yet" with how to load it |
| Blanket guide | no `ALMANAC_BLANKETS` | the Tonight card shows only the lows and frost risk |
| Lightning map | strikes `off`, or nothing pushed | the LIGHTNING card shows your WH57 numbers only |
| Stream links | no `ALMANAC_STREAMS` | the box is not shown |

Area history, once: inside the container

```sh
docker compose exec almanac python -m almanac.cli area-history load
```

(about 36 requests per station, paced; after that the app refreshes recent days itself).

## Home Assistant

Optional. You can show the weather page on a dashboard (iframe card) and have Home Assistant
push lightning strikes from the Blitzortung integration for the map. Both, with a ready
`rest_command` and automation, are in [docs/home-assistant.md](docs/home-assistant.md).

## Security

Almanac has **no login**. Its pages and API are read-only apart from the lightning push, but
anyone who can reach it can read your station's data. Keep it on a trusted network (or behind
a reverse proxy with authentication), set `ALMANAC_INGEST_TOKEN` if you use the push, and give
the Home Assistant token (poller mode only) as a file secret. Your position is only ever sent
out rounded to 2 decimals.

## Data sources and their terms

| Source | Used for | Terms |
| --- | --- | --- |
| Your Ecowitt gateway | everything marked "Your station" | local network only |
| [National Weather Service API](https://www.weather.gov/documentation/services-web-api) | forecast, alerts | US government work, public domain. NWS asks every client to send a User-Agent with contact details: set `ALMANAC_CONTACT` |
| [Open-Meteo](https://open-meteo.com/) Air Quality API | air quality | free for non-commercial use, data under CC BY 4.0: attribution "Weather data by Open-Meteo.com" |
| Kleenex pollen forecast | pollen | an unofficial endpoint, not a published API: it may change or stop at any time, and the pollen card then says so |
| [Windy](https://www.windy.com/) embed | radar map | Windy's embed widget; keep its branding visible as Windy requires |
| [NOAA NCEI](https://www.ncei.noaa.gov/) daily summaries (GHCN-Daily) | area history, normals, records | public US government data, no key |
| [Blitzortung.org](https://www.blitzortung.org/) via the Home Assistant integration | lightning map | community network, non-commercial use only |

## Documentation

| | |
| --- | --- |
| Settings, running, API, history import, backups | [docs/operations.md](docs/operations.md) |
| Home Assistant embed and lightning push | [docs/home-assistant.md](docs/home-assistant.md) |
| Formulas and their sources | [docs/formulas.md](docs/formulas.md) |
| Tables in plain words | [docs/data-model.md](docs/data-model.md) |

Built with Python 3.12, FastAPI, SQLAlchemy 2, Alembic (migrations run at start) and SQLite; the
pages are plain HTML, CSS and JavaScript with no build step and no outside scripts. A second
container from the same image makes a checked nightly backup of the database.

## Credits

- [Roboto](https://github.com/googlefonts/roboto-classic) font 5.3.1 (latin subset, from
  @fontsource/roboto), The Roboto Project Authors, SIL Open Font License 1.1
  (`server/src/almanac/static/vendor/roboto/LICENSE`).
- [Material Design Icons](https://pictogrammers.com/library/mdi/) 7.4.47 (a subset),
  Pictogrammers, Pictogrammers Free License, icons under Apache License 2.0
  (`server/src/almanac/static/vendor/mdi/LICENSE`).

## License

Copyright (C) 2026 zaheria985.

This program is free software: you can redistribute it and/or modify it under the terms of the
GNU General Public License version 3 as published by the Free Software Foundation. It is
distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the
implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See [LICENSE](LICENSE)
for the full text.

Attribution is required: if you share Almanac or something based on it, keep the [NOTICE](NOTICE)
file and credit "Almanac by zaheria985" with a link to https://github.com/zaheria985/almanac.
