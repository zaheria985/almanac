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

## Reading tonight's blanket and frost advice

`GET /api/v1/page` answers with everything on the page; the advice is under `tonight`. **Check
`known` first.**

| Field | Meaning |
| --- | --- |
| `evening`, `start`, `end` | The night: its evening date and the window (epoch seconds) |
| `known` | `true` when every hour of the night has station readings or a usable forecast. `false`: do not act on this night as if nothing were needed |
| `unknown_reason` | Why not, in words: `no forecast`, `forecast is missing some hours`, `forecast has no wind`, `station readings are missing`; `null` when known |
| `blankets` | A list of `{"horses", "garment"}`, the heavier answer where two differ. **`null` when not known**, never "no blankets" |
| `blankets_yard`, `blankets_area`, `blankets_differ` | The answer by the yard's wind and by the forecast (area) wind, and whether they differ |
| `yard_low`, `area_low`, `coldest_feels`, `feels_yard`, `feels_area`, `blanket_basis` | The figures behind it (°F); `null` when not known |
| `frost`, `frost_word` | `none`, `possible`, `likely` or `hard_freeze`, and the word shown; `null` when not known |
| `correction_lighter` | `true` when the yard correction learned from past nights makes the advice lighter than the area forecast. `blankets` and `frost` then carry the area low's answer |
| `blankets_area_low`, `frost_yard_low`, `frost_yard_low_word` | Only then: the blankets by the area low (`null` when the same), and the frost level by the corrected yard low |
| `blankets_at_least` | Only when not known: the same list, with what the known hours already call for, `garment` `null` where nothing yet |
| `frost_at_least`, `frost_at_least_word` | Only when not known: the frost level already reached in the known hours, or `null` |
| `known_low`, `known_feels` | The lowest figures among the hours that are known, always given |
| `shown` | The same figures as the page shows them, as text without the degree sign: whole degrees, or one decimal where a whole number would contradict the advice |

The frost warning in `yard_warnings`, and so in `/api/v1/notice`, is still raised for a frost
already reached while the rest of the night is not known.

## The dashboard notice

`GET /api/v1/notice` is a small answer to poll once a minute, for a strip that shows only while
there is a weather notice.

| Field | Meaning |
| --- | --- |
| `state` | `none`, `yard` or `area` (a Weather Service warning; it wins over a yard warning) |
| `text`, `count` | The first notice in a few words, and how many there are |
| `items` | Each notice: `kind`, `text`, `severity`, `until` (words), `ends` (epoch seconds), `starts` (epoch seconds, only for a warning that is out but starts later; `text` then says "from") |
| `alerts`, `forecast` | Whether Almanac could look: `state` and `last_ok_ts`. `ok`; `old` (forecast only: over 2 hours); `unavailable`; `off` (no position set, so nothing is fetched) |
| `ts` | When this was answered |

**`state` `none` with `alerts.state` `unavailable` means "not known", not "no warnings".** The
same goes for the forecast and frost. Neither ever raises the notice by itself.

## Is the station heard?

`stale` in `GET /api/v1/page` goes by the last outdoor temperature:

| Field | Meaning |
| --- | --- |
| `stale`, `age_s`, `last_ok_ts` | Whether the outdoor temperature is too old to show as current, its age in seconds, and its time |
| `why` | `null` when all is well; `station` (the gateway does not answer), `outdoor` (it answers, without its outdoor sensors), `temperature` (only the outdoor temperature is missing), `saving` (readings come but cannot be stored) |
| `since` | The time that goes with `why`, or `null` when it was never heard |
| `gateway_ok_ts` | The last answer from the gateway |

`current.raining` is `null` when there is no rain reading from now.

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
