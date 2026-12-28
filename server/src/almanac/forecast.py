"""Forecast, alerts and air quality fetching, and the forecast archive: each
forecast the app fetches is stored with its fetch time.

- National Weather Service (api.weather.gov): the point lookup once a week (sooner when the
  address it gave is no longer there), then the hourly
  forecast, the day/night forecast and the raw grid (for sky cover and gusts) every
  ALMANAC_FORECAST_INTERVAL, and the active alerts for the point every ALMANAC_ALERT_INTERVAL.
- Open-Meteo air quality (no account or key): current US AQI and particulates, with the
  forecast interval.

Only ALMANAC_LATITUDE/LONGITUDE as set (2 decimals) and a generic User-Agent (plus
ALMANAC_CONTACT when set) are sent. Every
fetch is stored in forecast_fetch in its parsed, compact form (the full Weather Service answers
run to about 4 MB a day); a failed fetch is stored too, with its status, so the record shows when
forecasts were missing. The page always reads the newest good row and says how old it is.
"""

import asyncio
import json
import logging
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.engine import Connection

from . import nws, predict
from .config import Settings
from .db import get_state, read_conn, set_state, write_conn
from .models import forecast_fetch, raw_reading

log = logging.getLogger("almanac.forecast")

USER_AGENT = "Almanac weather station app"


def user_agent(settings: Settings) -> str:
    """Generic, plus ALMANAC_CONTACT when set (the Weather Service asks for a contact)."""
    contact = settings.contact.strip()
    return f"{USER_AGENT} ({contact})" if contact else USER_AGENT


NWS = "https://api.weather.gov"
AIR_URL = (
    "https://air-quality-api.open-meteo.com/v1/air-quality?latitude={lat}&longitude={lon}"
    "&current=us_aqi,pm2_5,pm10,ozone&timezone=UTC"
)
POINTS_MAX_AGE = 7 * 86400
GONE = {301, 308, 400, 404, 410}  # answers that say the forecast is not at this address
FORECASTS = (
    ("hourly", "hourly", nws.parse_forecast),
    ("daily", "forecast", nws.parse_forecast),
    ("grid", "grid", nws.parse_grid),
)
FETCH_CAP = 20  # seconds one fetch may take in all; the client's own timeout is per read
# Seconds one round of forecasts may take in all. Below the shortest ALMANAC_ALERT_INTERVAL (120),
# so slow services never hold up the next alert check.
FORECAST_CAP = 90
RETRY_AFTER = 600  # seconds before the forecast is tried again when it could not be saved
SCORE_FROM_HOUR = 16  # the afternoon prediction is written from 4 pm


def _pos(settings: Settings) -> tuple[str, str]:
    assert settings.latitude is not None and settings.longitude is not None
    return f"{settings.latitude:.2f}", f"{settings.longitude:.2f}"


def _status(conn: Connection, kind: str, ok: bool, ts: int, error: str | None = None) -> None:
    state: dict[str, Any] = get_state(conn, "fetch_status") or {}
    entry = state.get(kind, {})
    if ok:
        entry.update(ok_ts=ts)
    else:
        entry.update(error_ts=ts, error=error)
    state[kind] = entry
    set_state(conn, "fetch_status", state)


def save(
    kind: str, url: str, ts: int, status: int, body: str, ok: bool, dedupe: bool = False
) -> None:
    """Store one fetch and note its outcome. ``dedupe``: skip storing an answer identical to the
    last stored one (alerts, checked every few minutes), but still note the fetch as good."""
    with write_conn() as conn:
        last = None
        if dedupe:
            last = conn.execute(
                select(forecast_fetch.c.body)
                .where(forecast_fetch.c.kind == kind, forecast_fetch.c.status == 200)
                .order_by(forecast_fetch.c.ts.desc())
                .limit(1)
            ).scalar()
        if not (dedupe and ok and last == body):
            conn.execute(
                forecast_fetch.insert().values(ts=ts, url=url, kind=kind, status=status, body=body)
            )
        _status(conn, kind, ok, ts, None if ok else body[:300])


async def save_failure(kind: str, url: str, ts: int, status: int, msg: str) -> None:
    """Note a failed fetch. Never raises: with a full disk or a locked database the note is
    lost, and the loop that asked for it must go on."""
    try:
        await asyncio.to_thread(save, kind, url, ts, status, msg, False)
    except Exception as exc:
        log.warning("the failed %s fetch could not be saved: %s", kind, exc)


async def fetch(
    client: httpx.AsyncClient,
    kind: str,
    url: str,
    parse: Callable[[Any], Any],
    dedupe: bool = False,
    agent: str = USER_AGENT,
    gone: list[str] | None = None,
) -> Any:
    """Fetch, parse, store. Returns the parsed value, or None when the fetch failed; ``kind`` is
    then added to ``gone`` if the answer says there is nothing at this address.

    Any failure, including an answer that arrives (HTTP 200) but does not parse, is stored as a
    failed row (status 0 for "answered, not parsed"), never as a good 200 row: the page reads
    the newest good row, so the last good forecast stays on the cards with its age."""
    ts = int(time.time())
    accept = "application/geo+json" if url.startswith(NWS) else "application/json"
    status = 0
    try:
        async with asyncio.timeout(FETCH_CAP):
            response = await client.get(url, headers={"User-Agent": agent, "Accept": accept})
        status = response.status_code
        if status != 200:
            raise ValueError(f"HTTP {status}: {response.text[:200]}")
        parsed = parse(response.json())
    except Exception as exc:  # whatever went wrong, the last good row stays the newest good one
        msg = f"{type(exc).__name__}: {exc}"
        if gone is not None and status in GONE:
            gone.append(kind)
        if status == 200:
            msg, status = f"HTTP 200, not parsed: {msg}", 0
        await save_failure(kind, url, ts, status, msg)
        log.warning("%s fetch failed: %s", kind, msg[:200])
        return None
    body = json.dumps(parsed, separators=(",", ":"))
    await asyncio.to_thread(save, kind, url, ts, 200, body, True, dedupe)
    return parsed


def parse_air(body: dict[str, Any]) -> dict[str, Any]:
    cur = body["current"]
    return {
        "time": int(datetime.fromisoformat(cur["time"] + "+00:00").timestamp()),
        "aqi": cur.get("us_aqi"),
        "pm2_5": cur.get("pm2_5"),
        "pm10": cur.get("pm10"),
        "ozone": cur.get("ozone"),
    }


async def points(
    client: httpx.AsyncClient, settings: Settings, again: bool = False
) -> dict[str, Any] | None:
    """The forecast addresses for the position, asked for once a week, or now with ``again``."""
    lat, lon = _pos(settings)
    with read_conn() as conn:
        cached = get_state(conn, "nws_points")
    if cached and not all(cached.get(key) for _, key, _ in FORECASTS):
        cached = None  # an earlier release could keep empty addresses
    now = int(time.time())
    fresh = cached and cached.get("pos") == [lat, lon] and now - cached["ts"] < POINTS_MAX_AGE
    if cached and fresh and not again:
        return dict(cached)
    found = await fetch(
        client, "points", f"{NWS}/points/{lat},{lon}", nws.parse_points, agent=user_agent(settings)
    )
    if found is None:
        return dict(cached) if cached else None
    found.update(pos=[lat, lon], ts=now)
    with write_conn() as conn:
        set_state(conn, "nws_points", found)
    return dict(found)


async def forecast_cycle(client: httpx.AsyncClient, settings: Settings) -> None:
    try:
        async with asyncio.timeout(FORECAST_CAP):
            await _fetch_forecasts(client, settings)
    except TimeoutError:
        log.warning("forecast fetching stopped after %s s", FORECAST_CAP)
    await asyncio.to_thread(update_scorecard, settings)


async def _fetch_forecasts(client: httpx.AsyncClient, settings: Settings) -> None:
    pts = await points(client, settings)
    if pts is not None:
        ua = user_agent(settings)
        gone: list[str] = []
        asked = False
        for kind, key, parse in FORECASTS:
            await fetch(client, kind, pts[key], parse, agent=ua, gone=gone)
            if gone and not asked:  # moved: ask for the address again, once a cycle at most
                asked = True
                new = await points(client, settings, again=True)
                if new is not None and new[key] != pts[key]:
                    pts = new
                    await fetch(client, kind, pts[key], parse, agent=ua)
    lat, lon = _pos(settings)
    await fetch(client, "air", AIR_URL.format(lat=lat, lon=lon), parse_air)


async def alert_cycle(client: httpx.AsyncClient, settings: Settings) -> None:
    lat, lon = _pos(settings)
    await fetch(
        client,
        "alerts",
        f"{NWS}/alerts/active?point={lat},{lon}",
        nws.parse_alerts,
        dedupe=True,
        agent=user_agent(settings),
    )


# ---- reading back -------------------------------------------------------------------------


def latest(conn: Connection, kind: str) -> tuple[int, Any] | None:
    """The newest good fetch of a kind: (fetch time, parsed body). A stored 200 row that is not
    JSON (a raw body, or an error text from an older release) is skipped, so it never
    hides the good row before it."""
    rows = recent(conn, kind, 1)
    return rows[0] if rows else None


def recent(conn: Connection, kind: str, keep: int = 20) -> list[tuple[int, Any]]:
    """Up to ``keep`` good fetches of a kind, newest first, among the newest 20 stored (non-JSON
    200 rows skipped as in latest, and forecasts whose values are not numbers)."""
    rows = conn.execute(
        select(forecast_fetch.c.ts, forecast_fetch.c.body)
        .where(forecast_fetch.c.kind == kind, forecast_fetch.c.status == 200)
        .order_by(forecast_fetch.c.ts.desc())
        .limit(20)
    ).all()
    out: list[tuple[int, Any]] = []
    for ts, body in rows:
        try:
            parsed = json.loads(body)
        except ValueError:
            continue
        if not nws.usable(kind, parsed):
            continue
        out.append((int(ts), parsed))
        if len(out) >= keep:
            break
    return out


def freshness(
    ok_ts: int | None, error_ts: int | None, now: int, old_after: int, gone_after: int
) -> dict[str, Any]:
    """'ok', 'old' (show it, greyed, with its age) or 'unavailable' (show no numbers)."""
    if ok_ts is None:
        state = "unavailable"
    else:
        age = now - ok_ts
        state = "ok" if age <= old_after else "old" if age <= gone_after else "unavailable"
    return {
        "state": state,
        "last_ok_ts": ok_ts,
        "age_s": None if ok_ts is None else now - ok_ts,
        "failing_since": error_ts if error_ts and (ok_ts is None or error_ts > ok_ts) else None,
    }


def measured_in(
    conn: Connection, start: int, end: int
) -> list[tuple[int, float | None, float | None]]:
    """Station (time, temperature, feels-like) readings in a window."""
    rows = conn.execute(
        select(raw_reading.c.ts, raw_reading.c.checked).where(
            raw_reading.c.ts >= start, raw_reading.c.ts < end
        )
    ).all()
    out = []
    for t, c in rows:
        v = json.loads(c)
        out.append((int(t), v.get("out_temp"), v.get("feels_like")))
    return out


def measured_wind(conn: Connection, window: tuple[int, int], now: int) -> dict[str, Any]:
    """The station's mean wind speed for the night so far, or, before the night starts, for the
    last hour: the yard-wind stand-in while no paired hours exist yet."""
    start, span = (window[0], "night") if window[0] <= now else (now - 3600, "hour")
    rows = conn.execute(
        select(raw_reading.c.checked).where(
            raw_reading.c.ts >= start, raw_reading.c.ts < min(window[1], now + 1)
        )
    ).all()
    vals = [w for (c,) in rows if (w := json.loads(c).get("wind_speed")) is not None]
    if not vals:
        return {"measured_wind": None, "measured_span": None}
    return {"measured_wind": sum(vals) / len(vals), "measured_span": span}


def yard_wind_for(conn: Connection, evening: Any, now: int, settings: Settings) -> dict[str, Any]:
    """The yard wind inputs for predict_night (ratio state plus the station stand-in)."""
    window = predict.night_window(evening, settings)
    return {**predict.yard_wind_state(conn, now, settings), **measured_wind(conn, window, now)}


def update_scorecard(settings: Settings, now: int | None = None) -> None:
    """Write the afternoon prediction for tonight once, from 4 pm, and score ended nights."""
    now = int(time.time()) if now is None else now
    local = datetime.fromtimestamp(now, settings.zone)
    with write_conn() as conn:
        predict.score_nights(conn, now, settings.poll_interval)
        predict.yard_wind_state(conn, now, settings, write=True)  # once a local day
        if local.hour < SCORE_FROM_HOUR:
            return
        hourly, grid = latest(conn, "hourly"), latest(conn, "grid")
        if hourly is None or now - hourly[0] > settings.forecast_unavailable_after:
            return  # too old for the page is too old to be scored and learned from
        evening = local.date()
        fresh = grid is not None and now - grid[0] <= settings.forecast_unavailable_after
        sky = grid[1]["sky"] if grid and fresh else {}
        p = predict.predict_night(
            evening,
            hourly[1]["periods"],
            sky,
            predict.history(conn, evening),
            settings,
            now,
            yard_wind=yard_wind_for(conn, evening, now, settings),
        )
        if p["known"]:  # a night the forecast does not cover is no prediction to score
            predict.record_prediction(conn, p, hourly[1]["periods"], now)


async def run_forever(settings: Settings) -> None:  # pragma: no cover - the endless loop
    """Alerts first and on time: the forecasts come after them, with a cap on their time."""
    async with httpx.AsyncClient(timeout=30.0) as client:
        next_forecast = 0.0
        while True:
            started = time.monotonic()
            try:
                await alert_cycle(client, settings)
            except Exception:
                log.exception("the alert check failed")
            try:
                if time.monotonic() >= next_forecast:
                    next_forecast = time.monotonic() + settings.forecast_interval
                    await forecast_cycle(client, settings)
            except Exception:
                log.exception("forecast fetching failed")
                next_forecast = min(next_forecast, time.monotonic() + RETRY_AFTER)
            elapsed = time.monotonic() - started
            await asyncio.sleep(max(1.0, settings.alert_interval - elapsed))
