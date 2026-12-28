"""The polling loop: read the gateway, store the reading, build finished archive records.

The gateway is only ever read (one GET per poll). If it or the app is down, nothing is
written for that time: the gap stays a gap.
"""

import asyncio
import logging
import time
from typing import Any

import httpx

from .archive import build_archive
from .config import Settings
from .db import get_state, set_state, write_conn
from .gateway import fetch_livedata
from .store import Stored, store_reading

log = logging.getLogger("almanac.collector")


def _save(payload: dict[str, Any], ts: int, settings: Settings) -> Stored:
    with write_conn() as conn:
        stored = store_reading(conn, payload, ts, settings)
        last = get_state(conn, "last_poll") or {}
        set_state(conn, "last_poll", {**last, "ok_ts": ts})
        build_archive(conn, settings, ts)
    return stored


def _save_error(message: str, ts: int) -> None:
    with write_conn() as conn:
        last = get_state(conn, "last_poll") or {}
        set_state(conn, "last_poll", {**last, "error": message, "error_ts": ts})


async def poll_once(
    client: httpx.AsyncClient, settings: Settings, now: float | None = None
) -> Stored:
    payload = await fetch_livedata(client, settings.gateway_url)
    ts = int(time.time() if now is None else now)
    return await asyncio.to_thread(_save, payload, ts, settings)


async def run_forever(settings: Settings) -> None:  # pragma: no cover - the endless loop
    log.info("collector started: %s every %s s", settings.gateway_url, settings.poll_interval)
    async with httpx.AsyncClient(timeout=settings.gateway_timeout) as client:
        while True:
            started = time.monotonic()
            try:
                await poll_once(client, settings)
            except Exception as exc:  # keep polling; the failure is recorded for healthz
                log.warning("poll failed: %s", exc)
                await asyncio.to_thread(
                    _save_error, f"{type(exc).__name__}: {exc}", int(time.time())
                )
            elapsed = time.monotonic() - started
            await asyncio.sleep(max(1.0, settings.poll_interval - elapsed))
