# Home Assistant

Almanac does not need Home Assistant. Two optional links are useful if you run it.

## Showing the weather page on a dashboard

Add a **Webpage** card (type `iframe`) pointing at the app:

```yaml
type: iframe
url: http://almanac.example.lan:8000/
aspect_ratio: 120%
```

The browser will only frame the page if the dashboard's origin is allowed. Set it in Almanac:

```env
ALMANAC_FRAME_ANCESTORS=http://homeassistant.local:8123,https://ha.example.com
```

If a dashboard card also calls the JSON API from the browser (for example a Markdown or custom
card reading `/api/v1/notice`), add the same origins to `ALMANAC_CORS_ORIGINS`.

Both pages must be served the same way: a dashboard on `https://` cannot frame an `http://` page.
Put Almanac behind the same reverse proxy (with TLS) as Home Assistant if you use `https://`.

## Sending lightning strikes for the map (push)

The LIGHTNING card's numbers come from your own WH57 sensor. The map underneath shows network
strikes from the [Blitzortung](https://github.com/mrk-its/homeassistant-blitzortung) custom
integration (community lightning network; non-commercial use). Home Assistant pushes the strikes
it holds; Almanac keeps them only as miles east and north of home, in memory, for an hour.

In Almanac:

```env
ALMANAC_STRIKES=push
ALMANAC_INGEST_TOKEN=change-me-to-a-long-random-string
ALMANAC_TOWNS=[{"name": "Springfield", "lat": 39.80, "lon": -89.65}]
```

In Home Assistant's `configuration.yaml` (keep the token in `secrets.yaml`):

```yaml
rest_command:
  almanac_strikes:
    url: http://almanac.example.lan:8000/api/v1/strikes/ingest
    method: post
    content_type: application/json
    headers:
      X-Almanac-Token: !secret almanac_ingest_token
    payload: >-
      {"strikes": [
      {%- for s in states.geo_location
            if s.attributes.source == 'blitzortung'
            and s.attributes.latitude is number and s.attributes.longitude is number -%}
        {"lat": {{ s.attributes.latitude }}, "lon": {{ s.attributes.longitude }},
         "t": "{{ (s.attributes.publication_date or s.last_changed) | string }}"}
        {{- "," if not loop.last }}
      {%- endfor -%}
      ]}
```

And an automation that sends them once a minute (an empty list is a heartbeat; Almanac shows the
map as live while a push arrived in the last six minutes):

```yaml
alias: Almanac lightning push
mode: single
triggers:
  - trigger: time_pattern
    minutes: /1
actions:
  - action: rest_command.almanac_strikes
```

Without a token set in Almanac the header is not checked; set one anyway if anything else can
reach the app.

## Poller mode instead of push

`ALMANAC_STRIKES=auto` with `ALMANAC_HA_URL` and a long-lived access token
(`ALMANAC_HA_TOKEN`, or better `ALMANAC_HA_TOKEN_FILE`) makes Almanac read `GET /api/states`
every 30 seconds instead. The token can read everything in Home Assistant, which is why push is
the recommended mode.

## Importing history from Home Assistant

If Home Assistant already recorded your station, its hourly long-term statistics can fill the
days before Almanac started: see "History import" in [operations.md](operations.md) and
[import-map.example.json](import-map.example.json).
