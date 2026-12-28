"""The polling loop: read the gateway, store the reading, build finished archive records.

The gateway is only ever read (one GET per poll). If it or the app is down, nothing is
written for that time: the gap stays a gap.

No failure ends the loop, not even one while noting a failure (a full disk, a locked database):
the next poll tries again. What cannot be written down is kept in ``saving`` for healthz.
"""

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any

import httpx

from .archive import backfill, build_archive
from .config import Settings
from .db import get_state, set_state, write_conn
from .gateway import fetch_livedata
from .store import Stored, store_reading

log = logging.getLogger("almanac.collector")


@dataclass
class Saving:
    """Whether readings that did arrive could be saved. In memory: a full disk cannot hold it."""

    failing_since: int | None = None
    error: str | None = None


saving = Saving()


def _save(payload: dict[str, Any], ts: int, settings: Settings) -> Stored:
    try:
        with write_conn() as conn:
            stored = store_reading(conn, payload, ts, settings)
            last = get_state(conn, "last_poll") or {}
            set_state(conn, "last_poll", {**last, "ok_ts": ts})
            build_archive(conn, settings, ts)
    except Exception as exc:
        saving.failing_since = saving.failing_since or ts
        saving.error = type(exc).__name__
        raise
    saving.failing_since = saving.error = None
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


async def poll_step(client: httpx.AsyncClient, settings: Settings) -> None:
    """One turn of the loop. Never raises."""
    try:
        await poll_once(client, settings)
    except Exception as exc:  # keep polling; the failure is recorded for healthz
        log.warning("poll failed: %s", exc)
        try:
            await asyncio.to_thread(_save_error, f"{type(exc).__name__}: {exc}", int(time.time()))
        except Exception as again:  # the same full disk or lock: healthz has it from memory
            log.warning("the failure could not be saved either: %s", again)


def fill_added(settings: Settings) -> None:
    """Fill values the archive did not keep before (archive.backfill), a day at a time. Never
    raises: what is left is done at the next start, and polling goes on without it."""
    try:
        while True:
            with write_conn() as conn:
                day = backfill(conn, settings)
            if day is None:
                return
            log.info("filled the added values into %s", day)
    except Exception as exc:
        log.warning("filling the added values stopped, next start goes on: %s", exc)


async def run_forever(settings: Settings) -> None:  # pragma: no cover - the endless loop
    log.info("collector started: %s every %s s", settings.gateway_url, settings.poll_interval)
    await asyncio.to_thread(fill_added, settings)  # before polling: nothing else is writing rows
    async with httpx.AsyncClient(timeout=settings.gateway_timeout) as client:
        while True:
            started = time.monotonic()
            await poll_step(client, settings)
            elapsed = time.monotonic() - started
            await asyncio.sleep(max(1.0, settings.poll_interval - elapsed))
