"""Lightning strike map: network strikes from Home Assistant's Blitzortung integration.

The integration (mrk-its/homeassistant-blitzortung) keeps one ``geo_location.*`` entity per
strike, source ``blitzortung``, with ``latitude``/``longitude`` and ``publication_date``
attributes, for its configured window. Almanac polls Home Assistant's REST API (GET
/api/states, LAN only) about every 30 s and keeps the last hour of strikes in memory for the map;
``keep`` stores them for the history pages (area_strike). Each strike is turned into an offset
from home straight away (miles east and north, rounded to 0.1 mi), so no strike coordinates are
kept, logged or served.

Push mode (``ALMANAC_STRIKES=push``, no token): Home Assistant POSTs the strikes it holds to
``POST /api/v1/strikes/ingest`` after new strikes and at least every 2 minutes as a heartbeat;
they go through the same offset maths into the same store (``ingest``).

The headline numbers on the LIGHTNING card stay the station's own WH57 sensor; these strikes only
draw the map, which shows when at least one strike in the last hour is within ``near_mi``.
"""

import asyncio
import logging
import math
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx
from sqlalchemy.dialects.sqlite import insert

from .config import Settings
from .db import write_conn
from .models import area_strike, strike_hour

log = logging.getLogger("almanac.strikes")

MILES_PER_DEG_LAT = 69.05  # mean, good to well under 1% at this latitude
WINDOW_S = 3600  # strikes older than this are dropped
NEAR_MI = 40.0  # the map shows when a strike in the window is this close
SHOW_MI = 60.0  # strikes farther than this are not served at all
PUSH_FRESH_S = 360  # push mode: the feed counts as live this long after the last push
PUSH_FUTURE_S = 120  # pushed strikes dated further ahead than this are ignored
PUSH_MAX = 2000  # at most this many pushed strikes are looked at per request


def home_of(settings: Settings) -> tuple[float, float] | None:
    """Home as the app holds it, never finer than 2 decimals."""
    if settings.latitude is None or settings.longitude is None:
        return None
    return round(settings.latitude, 2), round(settings.longitude, 2)


def offset_mi(home: tuple[float, float], lat: float, lon: float) -> tuple[float, float]:
    """Miles east and north of home (flat-earth offset; fine within 60 mi)."""
    mid = math.radians((home[0] + lat) / 2)
    east = (lon - home[1]) * MILES_PER_DEG_LAT * math.cos(mid)
    north = (lat - home[0]) * MILES_PER_DEG_LAT
    return east, north


@dataclass(frozen=True)
class Strike:
    east: float  # miles, rounded to 0.1
    north: float
    ts: float  # epoch seconds of the strike

    @property
    def distance(self) -> float:
        return math.hypot(self.east, self.north)


def to_strike(home: tuple[float, float], lat: float, lon: float, ts: float) -> Strike:
    east, north = offset_mi(home, lat, lon)
    return Strike(round(east, 1), round(north, 1), ts)


def _ts(value: Any) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.timestamp()


def parse_states(states: Any, home: tuple[float, float]) -> dict[str, Strike]:
    """The Blitzortung strikes in a GET /api/states answer, by entity id."""
    found: dict[str, Strike] = {}
    if not isinstance(states, list):
        return found
    for st in states:
        if not isinstance(st, dict):
            continue
        eid = st.get("entity_id")
        attrs = st.get("attributes")
        if not isinstance(eid, str) or not eid.startswith("geo_location."):
            continue
        if not isinstance(attrs, dict) or attrs.get("source") != "blitzortung":
            continue
        lat, lon = attrs.get("latitude"), attrs.get("longitude")
        if not isinstance(lat, int | float) or not isinstance(lon, int | float):
            continue
        ts = _ts(attrs.get("publication_date")) or _ts(st.get("last_changed"))
        if ts is None:
            continue
        found[eid] = to_strike(home, float(lat), float(lon), ts)
    return found


class StrikeStore:
    """The last hour of strikes, in memory, shared by the poller and the endpoint."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._strikes: dict[str, Strike] = {}
        self.last_ok: float | None = None

    def merge(self, found: dict[str, Strike], now: float) -> None:
        with self._lock:
            self._strikes.update(found)
            self._strikes = {k: s for k, s in self._strikes.items() if now - s.ts <= WINDOW_S}
            self.last_ok = now

    def recent(self, now: float) -> list[Strike]:
        with self._lock:
            return [s for s in self._strikes.values() if 0 <= now - s.ts <= WINDOW_S + 60]

    def clear(self) -> None:
        with self._lock:
            self._strikes = {}
            self.last_ok = None


STORE = StrikeStore()


def keep(found: dict[str, Strike], now: float) -> None:
    """Store the strikes that are served (within SHOW_MI), and that the feed was heard this hour.
    A strike sent again is the same row. Never raises: the map goes on without the record."""
    rows = [
        {"ts": round(s.ts, 1), "east": s.east, "north": s.north}
        for s in found.values()
        if s.distance <= SHOW_MI
    ]
    try:
        with write_conn() as conn:
            conn.execute(
                insert(strike_hour).on_conflict_do_nothing(), [{"hour_ts": int(now) // 3600 * 3600}]
            )
            if rows:
                conn.execute(insert(area_strike).on_conflict_do_nothing(), rows)
    except Exception as exc:
        log.warning("strikes could not be saved: %s", type(exc).__name__)


def strikes_enabled(settings: Settings) -> bool:
    """Whether the Home Assistant POLLER runs (never in push mode)."""
    ready = bool(settings.ha_url and settings.ha_token.get_secret_value() and home_of(settings))
    if settings.strikes == "auto":
        return ready
    return settings.strikes == "on" and ready


def push_enabled(settings: Settings) -> bool:
    return settings.strikes == "push" and home_of(settings) is not None


def _push_ts(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value) if math.isfinite(value) else None
    return _ts(value)


def _coord(value: Any, limit: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    v = float(value)
    return v if math.isfinite(v) and -limit <= v <= limit else None


def parse_push(body: Any, home: tuple[float, float], now: float) -> dict[str, Strike] | None:
    """The strikes of a push body ``{"strikes": [{"lat", "lon", "t"}, ...]}``, keyed by offset
    and time so a strike sent again is the same entry. None: the body itself is malformed. A bad
    or out-of-window item is skipped; only the first PUSH_MAX items are looked at."""
    if not isinstance(body, dict) or not isinstance(body.get("strikes"), list):
        return None
    found: dict[str, Strike] = {}
    for item in body["strikes"][:PUSH_MAX]:
        if not isinstance(item, dict):
            continue
        lat, lon = _coord(item.get("lat"), 90), _coord(item.get("lon"), 180)
        ts = _push_ts(item.get("t"))
        if lat is None or lon is None or ts is None:
            continue
        if ts - now > PUSH_FUTURE_S or now - ts > WINDOW_S:
            continue
        s = to_strike(home, lat, lon, ts)
        found[f"push:{s.east}:{s.north}:{round(s.ts, 1)}"] = s
    return found


def ingest(settings: Settings, body: Any, now: float | None = None) -> int | None:
    """Merge a push into the store; the number of strikes taken, or None for a bad body.
    A push with no strikes still counts as a heartbeat. Nothing of the body is logged."""
    home = home_of(settings)
    if home is None:
        return None
    now = time.time() if now is None else now
    found = parse_push(body, home, now)
    if found is None:
        return None
    STORE.merge(found, now)
    keep(found, now)
    return len(found)


async def poll_once(
    client: httpx.AsyncClient, settings: Settings, now: float | None = None
) -> bool:
    home = home_of(settings)
    if home is None:
        return False
    try:
        r = await client.get(
            settings.ha_url.rstrip("/") + "/api/states",
            headers={"Authorization": f"Bearer {settings.ha_token.get_secret_value()}"},
        )
        r.raise_for_status()
        found = parse_states(r.json(), home)
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("strike poll failed: %s", type(exc).__name__)
        return False
    now = time.time() if now is None else now
    STORE.merge(found, now)
    await asyncio.to_thread(keep, found, now)
    return True


async def run_forever(settings: Settings) -> None:  # pragma: no cover - the endless loop
    async with httpx.AsyncClient(timeout=15.0) as client:
        while True:
            await poll_once(client, settings)
            await asyncio.sleep(settings.strike_poll_interval)


def _test_strikes(now: float) -> list[Strike]:
    """Invented strikes for ?strikes=test: a cell south-west of home moving north-east."""
    out: list[Strike] = []
    seed = 7

    def rnd() -> float:
        nonlocal seed
        seed = (seed * 16807) % 2147483647
        return (seed - 1) / 2147483646

    def gauss() -> float:
        return (rnd() + rnd() + rnd() - 1.5) / 1.5

    for i in range(40):
        age = 1 + round(rnd() * 4) if i < 7 else round(rnd() * 58) + 1
        d = 14 + 22 * age / 60 + gauss() * 7
        across = gauss() * 20
        east = -d * 0.707 - across * 0.707
        north = -d * 0.707 + across * 0.707
        r = math.hypot(east, north)
        if r < 8.6:
            east, north = east * 8.6 / r, north * 8.6 / r
        out.append(Strike(round(east, 1), round(north, 1), now - age * 60))
    return out


def strikes_data(
    settings: Settings, now: float | None = None, test: bool = False
) -> dict[str, Any]:
    """The answer of GET /api/v1/strikes (offsets only, never coordinates)."""
    now = time.time() if now is None else now
    home = home_of(settings)
    push = push_enabled(settings)
    enabled = strikes_enabled(settings) or push
    last_ok = STORE.last_ok
    limit = PUSH_FRESH_S if push else max(180, 4 * settings.strike_poll_interval)
    fresh = last_ok is not None and now - last_ok <= limit
    available = test or (enabled and fresh)
    if home is None:
        available = False
    raw = (_test_strikes(now) if test else STORE.recent(now)) if available else []
    shown = sorted(
        (s for s in raw if s.distance <= SHOW_MI), key=lambda s: (-(now - s.ts), s.east, s.north)
    )
    near = sum(1 for s in shown if s.distance <= NEAR_MI)
    towns = []
    if home is not None:
        for town in settings.towns:  # ALMANAC_TOWNS: faint labels on the map
            east, north = offset_mi(home, town["lat"], town["lon"])
            towns.append(
                {"name": town["name"], "east_mi": round(east, 1), "north_mi": round(north, 1)}
            )
    return {
        "available": available,
        "test": test,
        "window_s": WINDOW_S,
        "near_mi": NEAR_MI,
        "near_count": near,
        "show_map": available and near > 0,
        "strikes": [
            {
                "east_mi": s.east,
                "north_mi": s.north,
                "distance_mi": round(s.distance, 1),
                "age_s": max(0, round(now - s.ts)),
            }
            for s in shown
        ],
        "towns": towns,
        "last_poll_age_s": None if last_ok is None or test else max(0, round(now - last_ok)),
    }
