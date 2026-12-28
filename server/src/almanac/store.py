"""Storing one poll: parse, calibrate, check, work out rain and the derived values, write the raw
row. The gateway's answer is kept unchanged; checked values sit beside it.

Rain: the amount is the difference between successive readings of the
gateway's cumulative piezo counter (id 0x14). The last counter value is kept in the database,
so a restart loses no rain. A counter that goes backwards is a reset: it gives no rain, is
logged and flagged, and becomes the new baseline. A rise faster than RAIN_MAX_PER_MIN is
rejected as a spike (and also becomes the baseline). The first reading ever has no baseline and
gives no rain amount. Rain that fell while nothing was read is counted at the first reading back,
and that amount is also given as "rain_catchup", so a page can say it did not fall just then.
The gateway's "raining" flag is stored but never used. The WH40 tipping
bucket's counter gets the same treatment under bucket_rain; it is a check on the piezo, which
stays the main rain source.
"""

import json
import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import Connection

from . import formulas
from .config import Settings
from .db import get_state, set_state
from .gateway import parse_livedata
from .models import raw_reading
from .qc import LONE_NEIGHBOUR, FieldState, check_value, lone_gust, merged_limits

log = logging.getLogger("almanac.store")

CATCHUP_AFTER = 600  # seconds without a counter reading before its rain is marked as catch-up
RAIN_MAX_PER_MIN = 1.0  # inches per minute; the world record is about 1.2


@dataclass
class Stored:
    ts: int
    values: dict[str, float | None]
    flags: dict[str, str]


def _rain_amount(
    conn: Connection,
    counter: float | None,
    ts: int,
    values: dict[str, float | None],
    flags: dict[str, str],
    name: str = "rain",
) -> float | None:
    """Rain since the previous reading of one counter; ``name`` is both the value's name and its
    state key ("rain" for the piezo, "bucket_rain" for the tipping bucket). After a gap the
    amount is also put in ``values`` as ``name``_catchup."""
    if counter is None:
        return None
    state = get_state(conn, name) or {}
    last, last_ts = state.get("counter"), state.get("ts")
    set_state(conn, name, {"counter": counter, "ts": ts})
    if last is None or last_ts is None:
        return None
    if counter < last - 1e-9:
        flags[name] = f"counter reset: {last} -> {counter}, no rain counted"
        log.warning("rain counter went backwards (%s -> %s): treated as a reset", last, counter)
        return 0.0
    delta = counter - last
    minutes = max((ts - last_ts) / 60.0, 1.0)
    if delta / minutes > RAIN_MAX_PER_MIN:
        flags[name] = f"spike: counter rose {delta:.3f} in in {minutes:.1f} min"
        log.warning("rain counter jumped %s -> %s: rejected", last, counter)
        return None
    amount = round(float(delta), 4)
    if amount > 0 and ts - last_ts > CATCHUP_AFTER:
        values[f"{name}_catchup"] = amount
    return amount


def _derived(values: dict[str, float | None]) -> None:
    t, rh, v = values.get("out_temp"), values.get("out_humidity"), values.get("wind_speed")
    for name, value in (
        ("dewpoint", formulas.dewpoint_f(t, rh)),
        ("wind_chill", formulas.wind_chill_f(t, v)),
        ("heat_index", formulas.heat_index_f(t, rh)),
        ("feels_like", formulas.feels_like_f(t, rh, v)),
    ):
        values[name] = None if value is None else round(value, 2)


def _take_out_lone_gust(
    conn: Connection, ts: int, values: dict[str, float | None], limits: dict[str, dict[str, float]]
) -> None:
    """Blank the previous reading's gust if it stands alone between the one before it and this
    one. Its 5-minute row is not written yet: build_archive waits for the reading after it."""
    rows = conn.execute(
        select(raw_reading.c.id, raw_reading.c.ts, raw_reading.c.checked, raw_reading.c.flags)
        .order_by(raw_reading.c.ts.desc())
        .limit(2)
    ).all()
    if len(rows) < 2:
        return
    last, before = rows
    near, far = LONE_NEIGHBOUR
    if not (near <= ts - last.ts <= far and near <= last.ts - before.ts <= far):
        return
    checked, flags = json.loads(last.checked), json.loads(last.flags)
    either_side = json.loads(before.checked)
    names = lone_gust(either_side, checked, values, limits)
    if not names:
        return
    for name in names:
        flags[name] = (
            f"spike: a lone {checked[name]} mph, gusts of {either_side['wind_gust']} and "
            f"{values['wind_gust']} either side"
        )
        checked[name] = None
        log.warning("taken out %s: %s", name, flags[name])
    _derived(checked)
    conn.execute(
        raw_reading.update()
        .where(raw_reading.c.id == last.id)
        .values(
            checked=json.dumps(checked, separators=(",", ":")),
            flags=json.dumps(flags, separators=(",", ":")),
        )
    )


def store_reading(conn: Connection, payload: dict[str, Any], ts: int, settings: Settings) -> Stored:
    """Write one poll (inside the caller's write transaction)."""
    parsed = parse_livedata(payload, settings.zone)
    values = dict(parsed.values)
    flags = dict(parsed.problems)

    for name, offset in settings.calibration.items():
        value = values.get(name)
        if value is not None:
            values[name] = value + offset

    limits = merged_limits(settings.qc_limits)
    saved = get_state(conn, "qc") or {}
    states = {name: FieldState.from_json(data) for name, data in saved.items()}
    for name, value in list(values.items()):
        if value is None:
            continue
        reason = check_value(name, value, ts, states.setdefault(name, FieldState()), limits)
        if reason is not None:
            values[name] = None
            flags[name] = reason
            log.info("rejected %s=%s: %s", name, value, reason)
    set_state(conn, "qc", {name: s.to_json() for name, s in states.items()})

    values["rain"] = _rain_amount(conn, values.get("rain_total"), ts, values, flags)
    if "bucket_rain_total" in values:  # the WH40 bucket; absent while it is offline
        values["bucket_rain"] = _rain_amount(
            conn, values["bucket_rain_total"], ts, values, flags, "bucket_rain"
        )
    _derived(values)
    _take_out_lone_gust(conn, ts, values, limits)

    conn.execute(
        raw_reading.insert().values(
            ts=ts,
            payload=json.dumps(payload, separators=(",", ":")),
            checked=json.dumps(values, separators=(",", ":")),
            flags=json.dumps(flags, separators=(",", ":")),
        )
    )
    return Stored(ts=ts, values=values, flags=flags)
