"""FastAPI application: JSON API under /api/v1, read-only except the lightning push
(POST /api/v1/strikes/ingest, only with ALMANAC_STRIKES=push).

These need no sign-in: run the app on a trusted network.
"""

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager, suppress
from datetime import date, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import select, text

from . import __version__, area, collector, forecast, page, past, pollen, strikes
from .archive import vector_mean_from_sums
from .config import Settings, get_settings
from .db import get_state, read_conn
from .fields import ARCHIVE_COLUMNS, FIELDS, units
from .models import archive, daily_summary, raw_reading

log = logging.getLogger("almanac.app")
API_V1 = "/api/v1"
MAX_ARCHIVE_DAYS = 31
MAX_DAILY_DAYS = 3700


def _iso(ts: int | None, settings: Settings) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, settings.zone).isoformat()


def _parse_time(value: str, settings: Settings, name: str) -> int:
    """An ISO date or date-time; without an offset it is local time."""
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(400, f"{name}: not an ISO date or date-time: {value!r}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=settings.zone)
    return int(parsed.timestamp())


def _parse_day(value: str, name: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(400, f"{name}: not an ISO date: {value!r}") from exc


def create_app() -> FastAPI:
    settings = get_settings()
    started = time.time()
    loops: dict[str, asyncio.Task[None]] = {}

    def start(name: str, loop: Coroutine[Any, Any, None]) -> None:
        def ended(task: asyncio.Task[None]) -> None:
            if not task.cancelled():
                log.error("the %s loop ended: %r", name, task.exception())

        loops[name] = asyncio.create_task(loop)
        loops[name].add_done_callback(ended)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if settings.collector_enabled:
            if not settings.gateway_url:
                log.error("ALMANAC_COLLECTOR=on but ALMANAC_GATEWAY_URL is empty: not polling")
            else:
                start("station", collector.run_forever(settings))
        else:
            log.warning("collector is off (no ALMANAC_GATEWAY_URL): nothing is being recorded")
        if settings.forecast_enabled:
            start("forecast", forecast.run_forever(settings))
        if settings.pollen_place:
            start("pollen", pollen.run_forever(settings))
        if strikes.strikes_enabled(settings):
            start("strikes", strikes.run_forever(settings))
        if settings.area_refresh == "on":
            start("area", area.run_forever(settings))
        try:
            yield
        finally:
            for task in loops.values():
                task.cancel()
            for task in loops.values():
                with suppress(asyncio.CancelledError, Exception):  # an ended loop is logged above
                    await task

    app = FastAPI(
        title="almanac",
        summary="The home weather station's own app",
        version=__version__,
        openapi_url=f"{API_V1}/openapi.json",
        docs_url=f"{API_V1}/docs",
        redoc_url=None,
        lifespan=lifespan,
    )
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_methods=["GET", "OPTIONS"],
            allow_headers=["Content-Type"],
            allow_credentials=False,
            allow_private_network=True,
        )
    api = APIRouter(prefix=API_V1)

    @api.get("/healthz", tags=["meta"])
    def healthz() -> JSONResponse:
        """Database state, the background loops and the age of the last saved reading.

        503 fails the container's health check, so the app is restarted. Only for what a restart
        can mend: a broken database, or a loop that has ended ("loop_ended"). A quiet gateway or
        a full disk shows as "stale" with 200; "saving" says which of the two it is."""
        now = int(time.time())
        try:
            with read_conn() as conn:
                conn.execute(text("SELECT 1"))
                last: dict[str, Any] = get_state(conn, "last_poll") or {}
        except Exception as exc:
            log.exception("database check failed")
            return JSONResponse(
                {"status": "error", "database": f"error: {type(exc).__name__}"}, status_code=503
            )
        ok_ts = last.get("ok_ts")
        age = None if ok_ts is None else now - int(ok_ts)
        ended = sorted(name for name, task in loops.items() if task.done())
        if ended:
            status = "loop_ended"
        elif not settings.collector_enabled:
            status = "collector_off"
        elif age is None:
            status = "waiting" if time.time() - started <= settings.stale_after else "stale"
        else:
            status = "ok" if age <= settings.stale_after else "stale"
        return JSONResponse(
            {
                "status": status,
                "version": __version__,
                "database": "ok",
                "collector": "on" if settings.collector_enabled else "off",
                "poll_interval_s": settings.poll_interval,
                "last_poll_ok": _iso(ok_ts, settings),
                "last_poll_age_s": age,
                "last_error": last.get("error"),
                "last_error_at": _iso(last.get("error_ts"), settings),
                "loops": {n: "ended" if t.done() else "running" for n, t in loops.items()},
                "saving": "failing" if collector.saving.failing_since else "ok",
                "saving_failed_since": _iso(collector.saving.failing_since, settings),
                "saving_error": collector.saving.error,
            },
            status_code=503 if ended else 200,
        )

    @api.get("/current", tags=["readings"])
    def current() -> dict[str, Any]:
        """The latest stored reading: checked values in storage units, and any value left blank
        with the reason."""
        with read_conn() as conn:
            row = conn.execute(
                select(raw_reading.c.ts, raw_reading.c.checked, raw_reading.c.flags)
                .order_by(raw_reading.c.ts.desc())
                .limit(1)
            ).first()
        if row is None:
            raise HTTPException(404, "no reading stored yet")
        ts = int(row[0])
        return {
            "time": _iso(ts, settings),
            "ts": ts,
            "age_s": int(time.time()) - ts,
            "values": json.loads(row[1]),
            "flags": json.loads(row[2]),
            "units": units(),
            "kinds": {name: spec[1] for name, spec in FIELDS.items()},
        }

    @api.get("/archive", tags=["readings"])
    def archive_records(
        from_: Annotated[str | None, Query(alias="from")] = None,
        to: str | None = None,
    ) -> dict[str, Any]:
        """Archive records with from <= interval start < to (ISO; local time without an
        offset). Default: the last 24 hours. At most 31 days per request."""
        end = _parse_time(to, settings, "to") if to else int(time.time())
        start = _parse_time(from_, settings, "from") if from_ else end - 86400
        if end <= start:
            raise HTTPException(400, "'to' must be after 'from'")
        if end - start > MAX_ARCHIVE_DAYS * 86400:
            raise HTTPException(400, f"at most {MAX_ARCHIVE_DAYS} days per request")
        with read_conn() as conn:
            rows = (
                conn.execute(
                    select(archive)
                    .where(archive.c.ts >= start, archive.c.ts < end)
                    .order_by(archive.c.ts)
                )
                .mappings()
                .all()
            )
        return {
            "from": _iso(start, settings),
            "to": _iso(end, settings),
            "units": {c: units().get(c, "mph") for c in ARCHIVE_COLUMNS},
            "records": [{"time": _iso(int(r["ts"]), settings), **dict(r)} for r in rows],
        }

    @api.get("/daily", tags=["readings"])
    def daily(
        from_: Annotated[str | None, Query(alias="from")] = None,
        to: str | None = None,
    ) -> dict[str, Any]:
        """Daily summaries for local days from..to inclusive (YYYY-MM-DD). Default: the last 7
        days. avg is the time-weighted average; wind_speed carries the day's vector-mean
        direction, wind_gust the direction at the peak gust."""
        today = datetime.now(settings.zone).date()
        last_day = _parse_day(to, "to") if to else today
        first_day = _parse_day(from_, "from") if from_ else last_day - timedelta(days=6)
        if last_day < first_day:
            raise HTTPException(400, "'to' must not be before 'from'")
        if (last_day - first_day).days >= MAX_DAILY_DAYS:
            raise HTTPException(400, f"at most {MAX_DAILY_DAYS} days per request")
        with read_conn() as conn:
            rows = (
                conn.execute(
                    select(daily_summary)
                    .where(
                        daily_summary.c.day >= first_day.isoformat(),
                        daily_summary.c.day <= last_day.isoformat(),
                    )
                    .order_by(daily_summary.c.day, daily_summary.c.obs)
                )
                .mappings()
                .all()
            )
        days: dict[str, dict[str, Any]] = {}
        for r in rows:
            day = days.setdefault(r["day"], {"day": r["day"], "source": r["source"], "obs": {}})
            entry: dict[str, Any] = {
                "min": r["min"],
                "min_time": _iso(r["min_ts"], settings),
                "max": r["max"],
                "max_time": _iso(r["max_ts"], settings),
                "sum": r["sum"],
                "count": r["count"],
                "avg": (r["wsum"] / r["sumtime"]) if r["sumtime"] else None,
                "covered_s": r["sumtime"],
            }
            if r["xsum"] is not None and r["ysum"] is not None:
                entry["avg_dir"] = vector_mean_from_sums(r["xsum"], r["ysum"])
            if r["obs"] == "wind_gust":
                entry["max_dir"] = r["max_dir"]
            day["obs"][r["obs"]] = entry
        return {
            "from": first_day.isoformat(),
            "to": last_day.isoformat(),
            "units": units(),
            "days": list(days.values()),
        }

    page.register(app, api, settings)
    past.register(app, api, settings)
    app.include_router(api)
    return app
