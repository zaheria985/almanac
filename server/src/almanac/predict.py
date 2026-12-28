"""Yard predictions and yard warnings.

The app does not forecast. It takes the Weather Service hourly forecast for the night window,
takes the yard's typical difference off it (nothing until enough nights are scored, so the area
low is used as it is; then the middle miss of similar nights), and from that states the low,
the coldest feels-like, the frost risk and what each horse wears. Hours outside the night
window never count.

Pure functions, except the scorecard helpers at the bottom that read and write night_score.
"""

import json
import math
from collections.abc import Sequence
from contextlib import suppress
from datetime import date, datetime, timedelta
from itertools import pairwise
from statistics import median
from threading import Lock
from typing import Any

from sqlalchemy import Integer, func, select
from sqlalchemy.engine import Connection
from sqlalchemy.exc import OperationalError

from .config import Settings
from .db import get_state, read_conn, set_state, write_conn
from .formulas import feels_like_f
from .models import archive, forecast_fetch, import_hourly, night_score, raw_reading

Hour = dict[str, Any]  # one hourly forecast period (almanac.nws._period)


# ---- the night window -------------------------------------------------------------------


def night_window(evening: date, settings: Settings) -> tuple[int, int]:
    """Start and end (epoch) of the night that begins on ``evening``: start hour that evening
    to end hour the next morning, local time. Built from local clock times, so a night that
    crosses a daylight-saving change is an hour longer or shorter, as the clock says."""
    zone = settings.zone
    start = datetime(
        evening.year, evening.month, evening.day, settings.night_start_hour, tzinfo=zone
    )
    nxt = evening + timedelta(days=1)
    end = datetime(nxt.year, nxt.month, nxt.day, settings.night_end_hour, tzinfo=zone)
    return int(start.timestamp()), int(end.timestamp())


def current_night(now: int, settings: Settings) -> date:
    """The night the Tonight card is about: the one in progress before the morning end hour,
    otherwise the one starting this evening."""
    local = datetime.fromtimestamp(now, settings.zone)
    if local.hour < settings.night_end_hour:
        return local.date() - timedelta(days=1)
    return local.date()


def in_window(start: int, window: tuple[int, int]) -> bool:
    return window[0] <= start < window[1]


Reading = tuple[int, float | None, float | None]  # station (time, temperature, feels-like)
MAX_GAP_S = 1800  # a past hour is measured when no half hour of it is without a reading


def measured_hours(measured: Sequence[Reading], window: tuple[int, int], now: int) -> set[int]:
    """Starts of the window's hours that are over and that the station covered (temperature and
    feels-like, no gap longer than ``MAX_GAP_S``)."""
    times: dict[int, list[int]] = {}
    for t, v, f in measured:
        if in_window(t, window) and v is not None and f is not None:
            times.setdefault(t - (t - window[0]) % 3600, []).append(t)
    out = set()
    for start, seen in times.items():
        edges = [start, *sorted(seen), start + 3600]
        if start + 3600 <= now and max(b - a for a, b in pairwise(edges)) <= MAX_GAP_S:
            out.add(start)
    return out


def night_hours(
    conn: Connection,
    latest: Sequence[Hour],
    measured: Sequence[Reading],
    window: tuple[int, int],
    now: int,
    settings: Settings,
) -> list[Hour]:
    """``latest`` (the usable forecast's hours; empty when there is none) plus, for the hours
    already begun that it no longer lists and the station did not cover, the newest stored
    forecast that has them, so a cold hour is not forgotten when the station is silent. That
    forecast must not have been over the unavailable limit when the hour began."""
    out = {h["start"]: h for h in latest}
    covered = measured_hours(measured, window, now)
    want = {
        s for s in range(window[0], min(window[1], now + 1), 3600)
        if s not in covered and (s not in out or out[s].get("temp") is None)
    }  # fmt: skip
    if want:
        limit = settings.forecast_unavailable_after
        rows = conn.execute(
            select(forecast_fetch.c.ts, forecast_fetch.c.body)
            .where(
                forecast_fetch.c.kind == "hourly",
                forecast_fetch.c.status == 200,
                forecast_fetch.c.ts >= min(want) - limit,
                forecast_fetch.c.ts <= now,
            )
            .order_by(forecast_fetch.c.ts.desc())
        )
        for ts, body in rows:
            try:
                periods = json.loads(body).get("periods", [])
            except (ValueError, AttributeError):
                continue
            for p in periods:
                s = p.get("start")
                if s in want and p.get("temp") is not None and s - ts <= limit:
                    out[s] = p
                    want.discard(s)
            if not want:
                break
    return list(out.values())


# ---- blankets and frost ---------------------------------------------------------------


def blankets(low: float | None, feels: float | None, settings: Settings) -> dict[str, Any]:
    """Blanket guidance from the lower of the predicted yard low and the coldest feels-like.
    A garment applies when that value is below its threshold; the coldest rule wins."""
    present = [v for v in (low, feels) if v is not None]
    if not present:
        return {"basis": None, "groups": []}
    basis = min(present)
    groups = []
    for g in settings.blankets:
        garment = settings.blanket_none
        for limit, name in sorted(g["below"], key=lambda p: float(p[0])):
            if basis < float(limit):
                garment = name
                break
        groups.append({"horses": g["horses"], "garment": garment})
    return {"basis": basis, "groups": groups}


FROST_WORDS = {
    "none": "None",
    "possible": "Possible",
    "likely": "Likely",
    "hard_freeze": "Hard freeze",
}


def frost_risk(low: float | None, calm: bool, settings: Settings) -> str | None:
    """Frost risk for a night from the predicted yard low:
    hard freeze at or below hard_freeze_f; likely at or below freeze_f, or at or below frost_f
    on a calm night (radiative cooling frosts the grass before the air at 4 ft reaches 32);
    possible at or below frost_f otherwise; none above it."""
    if low is None:
        return None
    if low <= settings.hard_freeze_f:
        return "hard_freeze"
    if low <= settings.freeze_f or (low <= settings.frost_f and calm):
        return "likely"
    if low <= settings.frost_f:
        return "possible"
    return "none"


# ---- shown numbers --------------------------------------------------------------------


def _side(v: float, settings: Settings) -> tuple[bool, ...]:
    """Which side of every limit a figure is on: below a blanket limit, at or below a frost one."""
    below = [v < float(limit) for g in settings.blankets for limit, _ in g["below"]]
    levels = (settings.hard_freeze_f, settings.freeze_f, settings.frost_f)
    return (*below, *(v <= level for level in levels))


def _same_side(v: float, digits: int, settings: Settings) -> float:
    """``v`` rounded, then moved one step back when rounding took it across a limit."""
    out, step = round(v, digits), 10.0**-digits
    if _side(out, settings) != _side(v, settings):
        out = round(out + (step if v > out else -step), digits)
    return out


def tenth(v: float | None, settings: Settings) -> float | None:
    """A figure for the API: one decimal, or two where one would put it on the other side of a
    limit (19.991 is 19.99, not 20.0), so a reader that applies the limits gets our answer."""
    if v is None:
        return None
    out = round(v, 1)
    return out if _side(out, settings) == _side(v, settings) else _same_side(v, 2, settings)


def shown(v: float | None, settings: Settings) -> str | None:
    """The one rounding rule for the card, the warnings and the dashboard notice: whole degrees,
    halves up, unless that puts the figure on the other side of a limit; then one decimal."""
    if v is None:
        return None
    whole = math.floor(v + 0.5)
    if _side(whole, settings) == _side(v, settings):
        return str(whole)
    return f"{_same_side(v, 1, settings):.1f}"


# ---- yard correction ------------------------------------------------------------------


def night_conditions(
    hours: Sequence[Hour], sky: dict[str, float], settings: Settings
) -> dict[str, Any]:
    """Average forecast wind and sky cover over the night's hours, and whether that makes a
    calm, clear night. Without sky cover the night is never called clear."""
    winds = [h["wind"] for h in hours if h.get("wind") is not None]
    skies = [sky[str(h["start"])] for h in hours if str(h["start"]) in sky]
    wind = sum(winds) / len(winds) if winds else None
    cover = sum(skies) / len(skies) if skies else None
    calm = wind is not None and wind <= settings.calm_wind_mph
    clear = cover is not None and cover <= settings.clear_sky_pct
    return {"wind": wind, "sky": cover, "calm": calm, "calm_clear": calm and clear}


UNADJUSTED = "area forecast, not yet adjusted for your yard"


def yard_offset(
    calm_clear: bool, history: Sequence[dict[str, Any]], settings: Settings
) -> tuple[float, str]:
    """Degrees the yard runs below the area forecast low, and where that figure comes from.
    Nothing is taken off (the area forecast low is used as it is, basis ``UNADJUSTED``) until
    ``yard_learn_after_nights`` good nights are scored and at least five of them are like this
    one; then the middle miss (median of area forecast low minus measured low) of the similar
    nights, so one odd night does not move it. The figure has no limit; when it makes the advice
    lighter predict_night also gives the area answer.
    The miss is worked from the recorded area low and measured low only, never from the offset
    used that night, so running at 0 does not hold the learning back."""
    good = [h for h in history if h.get("actual_low") is not None and h.get("area_low") is not None]
    same = [h for h in good if bool(h.get("calm_clear")) == calm_clear]
    if len(good) >= settings.yard_learn_after_nights and len(same) >= 5:
        miss = median(h["area_low"] - h["actual_low"] for h in same)
        return round(miss, 1), f"middle of {len(same)} similar nights"
    return 0.0, UNADJUSTED


# ---- yard wind ratio ----------------------------------------------------------------------


def wind_ratio(pairs: Sequence[tuple[str, float, float]], settings: Settings) -> dict[str, Any]:
    """The yard wind ratio from paired night-window hours (evening, station hourly mean mph,
    forecast mph): the median of station / forecast over hours with at least 1 mph forecast,
    clamped to the ratio limits. Known once ``yard_wind_known_after_nights`` nights each have
    ``yard_wind_min_hours`` paired hours; until then the ratio is the best guess so far."""
    usable = [(e, s, f) for e, s, f in pairs if s is not None and f is not None and f >= 1.0]
    per_night: dict[str, int] = {}
    for e, _, _ in usable:
        per_night[e] = per_night.get(e, 0) + 1
    nights = sum(1 for n in per_night.values() if n >= settings.yard_wind_min_hours)
    ratio = None
    if usable:
        r = median(s / f for _, s, f in usable)
        ratio = round(min(settings.yard_wind_ratio_max, max(settings.yard_wind_ratio_min, r)), 3)
    return {
        "ratio": ratio,
        "paired_hours": len(usable),
        "nights": nights,
        "need": settings.yard_wind_known_after_nights,
        "known": ratio is not None and nights >= settings.yard_wind_known_after_nights,
    }


def wind_pairs(conn: Connection, now: int, settings: Settings) -> list[tuple[str, float, float]]:
    """Night-window hours (complete, within the look-back) that have both a station hourly mean
    wind (at least half the hour covered) and a Weather Service forecast wind from a forecast
    fetched before the hour began (the newest such fetch)."""
    first = current_night(now, settings) - timedelta(days=settings.yard_wind_lookback_nights)
    t0 = night_window(first, settings)[0]
    forecast_wind: dict[int, tuple[int, float]] = {}  # hour start -> (fetch ts, mph)
    rows = conn.execute(
        select(forecast_fetch.c.ts, forecast_fetch.c.body).where(
            forecast_fetch.c.kind == "hourly",
            forecast_fetch.c.status == 200,
            forecast_fetch.c.ts >= t0 - 2 * 86400,
            forecast_fetch.c.ts < now,
        )
    )  # read one by one: 60 nights of them are about 50 MB
    for ts, body in rows:
        try:
            periods = json.loads(body).get("periods", [])
        except (ValueError, AttributeError):
            continue
        for p in periods:
            start, wind = p.get("start"), p.get("wind")
            if start is None or wind is None or start < t0 or start < ts or start + 3600 > now:
                continue
            seen = forecast_wind.get(start)
            if seen is None or ts > seen[0]:
                forecast_wind[start] = (int(ts), float(wind))
    if not forecast_wind:
        return []
    hour = (archive.c.ts / 3600).cast(Integer) * 3600
    station = conn.execute(
        select(hour, func.avg(archive.c.wind_speed), func.sum(archive.c.coverage_s))
        .where(archive.c.ts >= t0, archive.c.ts < now, archive.c.wind_speed.is_not(None))
        .group_by(hour)
    ).all()
    out = []
    for h, mean, covered in station:
        h = int(h)
        if h not in forecast_wind or mean is None or (covered or 0) < 1800:
            continue
        evening = current_night(h, settings)
        if not in_window(h, night_window(evening, settings)):
            continue
        out.append((evening.isoformat(), float(mean), forecast_wind[h][1]))
    return out


def yard_wind_state(
    conn: Connection, now: int, settings: Settings, write: bool = False
) -> dict[str, Any]:
    """The ratio, recomputed once a local day and kept in collector_state ("yard_wind")."""
    today = datetime.fromtimestamp(now, settings.zone).date().isoformat()
    cached = get_state(conn, "yard_wind")
    if cached and cached.get("day") == today:
        return dict(cached)
    state = {**wind_ratio(wind_pairs(conn, now, settings), settings), "day": today, "ts": now}
    if write:
        set_state(conn, "yard_wind", state)
    return state


_yard_wind_lock = Lock()


def keep_yard_wind(now: int, settings: Settings) -> None:
    """Store the day's ratio the first time a page or notice request needs it, one request at a
    time: after midnight the others wait for the answer instead of all working it out. Call it
    before opening a read connection, which would not see the stored value."""
    today = datetime.fromtimestamp(now, settings.zone).date().isoformat()

    def stored(conn: Connection) -> bool:
        return (get_state(conn, "yard_wind") or {}).get("day") == today

    with read_conn() as conn:
        if stored(conn):
            return
    with _yard_wind_lock:
        with read_conn() as conn:
            if stored(conn):
                return
            state = yard_wind_state(conn, now, settings)
        # a page must still answer when the database cannot be written
        with suppress(OperationalError), write_conn() as conn:
            set_state(conn, "yard_wind", state)


def predict_night(
    evening: date,
    hourly: Sequence[Hour],
    sky: dict[str, float],
    history: Sequence[dict[str, Any]],
    settings: Settings,
    now: int,
    measured: Sequence[Reading] = (),
    yard_wind: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The yard prediction for one night. ``measured`` holds station (time, temperature,
    feels-like) readings already taken inside the window, for a night in progress; a past hour
    the station covered needs no forecast, one it did not cover keeps its forecast.

    ``known`` is False when an hour of the night has neither, or when a forecast hour at 50 °F
    or below has no wind (its feels-like depends on it). Then every field that states the night
    (lows, feels-like, frost, blankets) is None, ``unknown_reason`` says why, and what the known
    hours already call for is in ``frost_at_least`` and ``blankets_at_least``.

    ``yard_wind`` (yard_wind_state plus "measured_wind", the station's mean wind for the night so
    far) gives a second coldest feels-like with the forecast wind scaled to the yard. Both
    figures and both blanket answers are always returned, learned ratio or not (the ratio is one
    middle value over many nights, too low for a windy one); ``blankets`` and ``coldest_feels``
    carry the heavier answer. A learned correction that makes the yard warmer than the area
    forecast can make the advice lighter: then ``correction_lighter`` is True, the answers by the
    area low are returned too, and ``blankets`` and ``frost`` carry those."""
    window = night_window(evening, settings)
    seen = [(t, v, f) for t, v, f in measured if window[0] <= t < min(window[1], now + 1)]
    covered = measured_hours(seen, window, now)
    by_start = {h["start"]: h for h in hourly if h.get("temp") is not None}
    need = [s for s in range(window[0], window[1], 3600) if s not in covered]
    hours = [by_start[s] for s in need if s in by_start]
    cond = night_conditions(hours, sky, settings)
    offset, basis = yard_offset(cond["calm_clear"], history, settings)
    reason = _unknown_reason(need, by_start, offset, now)
    known_night = reason is None
    area_low = min((h["temp"] for h in hours), default=None)
    low: float | None = None
    low_ts: int | None = None
    yw = yard_wind or {}
    ratio, known = yw.get("ratio"), bool(yw.get("known"))
    measured_wind = yw.get("measured_wind")
    if ratio is not None:
        source = "ratio" if known else "ratio_so_far"
    elif measured_wind is not None:
        source = "station"
    else:
        source = None
    feels: float | None = None  # with the area (forecast) wind
    feels_ts: int | None = None
    feels_y: float | None = None  # with the wind scaled to the yard
    feels_y_ts: int | None = None
    yard_winds: list[float] = []
    for h in hours:
        t = h["temp"] - offset
        f = feels_like_f(t, h.get("rh"), h.get("wind"))
        if low is None or t < low:
            low, low_ts = t, h["start"]
        if f is not None and (feels is None or f < feels):
            feels, feels_ts = f, h["start"]
        if source is None:
            continue
        w = measured_wind if source == "station" else (
            None if h.get("wind") is None else h["wind"] * ratio
        )  # fmt: skip
        if w is not None:
            yard_winds.append(w)
        fy = feels_like_f(t, h.get("rh"), w)
        if fy is not None and (feels_y is None or fy < feels_y):
            feels_y, feels_y_ts = fy, h["start"]
    low_measured = False
    for t, v, f in seen:
        if v is not None and (low is None or v < low):
            low, low_ts, low_measured = v, t, True
        if f is not None and (feels is None or f < feels):
            feels, feels_ts = f, t
        if source is not None and f is not None and (feels_y is None or f < feels_y):
            feels_y, feels_y_ts = f, t
    # the calm-night rule needs the whole night's wind
    risk = frost_risk(low, cond["calm"] and known_night, settings)
    guide_area = blankets(low, feels, settings)
    guide_yard = blankets(low, feels_y, settings) if source is not None else None
    guide, main_feels, main_ts = guide_area, feels, feels_ts
    if feels_y is not None and (feels is None or feels_y < feels):
        guide, main_feels, main_ts = guide_yard or guide_area, feels_y, feels_y_ts
    risk_yard, lighter, known_low = risk, False, low
    guide_low: dict[str, Any] | None = None
    if offset < 0 and hours:  # learned warmer than the area: what the area low says
        chills = [(feels_like_f(h["temp"], h.get("rh"), h.get("wind")), h["start"]) for h in hours]
        chills += [(f, t) for t, _, f in seen]
        feels_a, feels_a_ts = min(
            ((f, t) for f, t in chills if f is not None), default=(None, None)
        )
        low_a = min([float(h["temp"]) for h in hours] + [v for _, v, _ in seen if v is not None])
        by_low = blankets(low_a, feels_a, settings)
        if by_low["basis"] < guide["basis"] and by_low["groups"] != guide["groups"]:
            guide = guide_low = by_low
        risk = frost_risk(low_a, cond["calm"] and known_night, settings)
        lighter = guide_low is not None or risk != risk_yard
        if lighter:
            known_low = low_a
            if feels_a is not None and (main_feels is None or feels_a < main_feels):
                main_feels, main_ts = feels_a, feels_a_ts
    night = {
        "evening": evening.isoformat(),
        "start": window[0],
        "end": window[1],
        "in_progress": window[0] <= now < window[1],
        "forecast_hours": len(hours),
        "measured_readings": len(seen),
        "area_low": area_low,
        "yard_low": tenth(low, settings),
        "yard_low_ts": low_ts,
        "coldest_feels": tenth(main_feels, settings),
        "coldest_feels_ts": main_ts,
        "feels_area": tenth(feels, settings),
        "feels_yard": tenth(feels_y, settings),
        "yard_wind": {
            "ratio": ratio,
            "known": known,
            "nights": yw.get("nights", 0),
            "need": yw.get("need", settings.yard_wind_known_after_nights),
            "paired_hours": yw.get("paired_hours", 0),
            "source": source,  # "ratio", "ratio_so_far", "station" or None
            "measured_wind": None if measured_wind is None else round(measured_wind, 1),
            "wind": round(sum(yard_winds) / len(yard_winds), 1) if yard_winds else None,
        },
        "blankets_area": guide_area["groups"],
        "blankets_yard": None if guide_yard is None else guide_yard["groups"],
        "blankets_differ": guide_yard is not None and guide_yard["groups"] != guide_area["groups"],
        "offset": offset,
        "offset_basis": basis,
        # the low is the area forecast as it is (no yard correction learned, none measured lower)
        "low_is_area": basis == UNADJUSTED and low is not None and not low_measured,
        "wind": cond["wind"],
        "sky": cond["sky"],
        "calm": cond["calm"],
        "calm_clear": cond["calm_clear"],
        "frost": risk,
        "frost_word": None if risk is None else FROST_WORDS[risk],
        "blankets": guide["groups"],
        "blanket_basis": guide["basis"],
        "correction_lighter": lighter,
        "blankets_area_low": None if guide_low is None else guide_low["groups"],
        "frost_yard_low": risk_yard if lighter else None,
        "frost_yard_low_word": FROST_WORDS[risk_yard] if lighter and risk_yard else None,
        "known": known_night,
        "unknown_reason": reason,
        "known_low": tenth(known_low, settings),
        "known_feels": tenth(main_feels, settings),
        "frost_at_least": None,
        "frost_at_least_word": None,
        "blankets_at_least": None,
    }
    if not known_night:
        if risk not in (None, "none"):
            night["frost_at_least"], night["frost_at_least_word"] = risk, night["frost_word"]
        worn = {g["horses"]: g["garment"] for g in guide["groups"]}
        night["blankets_at_least"] = [
            {
                "horses": g["horses"],
                "garment": None
                if worn.get(g["horses"], settings.blanket_none) == settings.blanket_none
                else worn[g["horses"]],
            }
            for g in settings.blankets
        ]
        night.update(dict.fromkeys(STATES_THE_NIGHT))
    night["shown"] = {
        name: shown(night[name], settings)
        for name in ("yard_low", "area_low", "known_low", "coldest_feels", "feels_yard",
                     "feels_area", "known_feels")
    }  # fmt: skip
    return night


# what predict_night leaves None when the night is not known
STATES_THE_NIGHT = (
    "area_low", "yard_low", "yard_low_ts", "coldest_feels", "coldest_feels_ts", "feels_area",
    "feels_yard", "frost", "frost_word", "blankets", "blankets_area", "blankets_yard",
    "blankets_differ", "blanket_basis", "correction_lighter", "blankets_area_low",
    "frost_yard_low", "frost_yard_low_word",
)  # fmt: skip


def _unknown_reason(
    need: Sequence[int], by_start: dict[int, Hour], offset: float, now: int
) -> str | None:
    """Why the night cannot be stated (words the page shows as they are), or None when it can.
    ``need``: the starts of the hours the station has not covered."""
    ahead = [s for s in need if s + 3600 > now]
    if ahead and not any(s in by_start for s in ahead):
        return "no forecast"
    if any(s not in by_start for s in ahead):
        return "forecast is missing some hours"
    hours = [by_start[s] for s in need if s in by_start]
    if any(h.get("wind") is None and min(h["temp"], h["temp"] - offset) <= 50 for h in hours):
        return "forecast has no wind"
    if len(hours) < len(need):
        return "station readings are missing"
    return None


def yard_lows_ahead(
    first_evening: date,
    hourly: Sequence[Hour],
    sky: dict[str, float],
    history: Sequence[dict[str, Any]],
    settings: Settings,
    now: int,
) -> dict[str, dict[str, Any]]:
    """Low for each later night the hourly forecast covers completely (evening date ->
    ``{"low": °F, "adjusted": bool}``); ``adjusted`` when a learned yard correction was taken
    off that night (each kind of night learns on its own). Nights the forecast only partly
    covers get none."""
    out: dict[str, dict[str, Any]] = {}
    if not hourly:
        return out
    last_end = max(h["end"] for h in hourly)
    evening = first_evening
    for _ in range(10):
        window = night_window(evening, settings)
        if window[1] > last_end:
            break
        p = predict_night(evening, hourly, sky, history, settings, now)
        if p["yard_low"] is not None and p["start"] >= now:
            out[evening.isoformat()] = {
                "low": p["yard_low"],
                "adjusted": p["offset_basis"] != UNADJUSTED,
            }
        evening += timedelta(days=1)
    return out


# ---- yard warnings ----------------------------------------------------------------------


def _clock(ts: int, settings: Settings) -> str:
    d = datetime.fromtimestamp(ts, settings.zone)
    return d.strftime("%I:%M %p").lstrip("0").replace(":00 ", " ")


def _since(ts: int, now: int | None, settings: Settings) -> str:
    """The clock time, with the date when it is over a day ago (as the page's header does)."""
    clock = _clock(ts, settings)
    if now is None or now - ts <= 86400:
        return clock
    d = datetime.fromtimestamp(ts, settings.zone)
    return f"{clock} {d:%b} {d.day}"


def yard_warnings(
    tonight: dict[str, Any] | None,
    current: dict[str, Any],
    gust_1h: float | None,
    forecast_gust: tuple[float, int] | None,
    dry_days: int | None,
    stale: dict[str, Any],
    now: int,
    settings: Settings,
) -> list[dict[str, Any]]:
    """The yard's own warnings whose inputs exist. Each has a level
    (notice, warning, severe), an icon and a few words. Area (Weather Service) alerts are kept
    elsewhere and never mixed in."""
    out: list[dict[str, Any]] = []

    def add(key: str, level: str, icon: str, text: str) -> None:
        out.append({"key": key, "level": level, "icon": icon, "text": text})

    silent = stale.get("last_ok_ts")
    if silent is None or now - int(silent) > settings.station_silent_after:
        when = "yet" if silent is None else "since " + _since(int(silent), now, settings)
        add("station", "warning", "access-point-off", f"Station not heard {when}")
    # a night that is not known still warns of what its known hours already call for
    partly = tonight is not None and tonight.get("known") is False
    risk = (tonight or {}).get("frost_at_least" if partly else "frost")
    if tonight and risk in ("possible", "likely", "hard_freeze"):
        low = tonight.get("known_low" if partly else "yard_low")
        area = bool(tonight.get("low_is_area"))
        if tonight.get("correction_lighter") and tonight.get("frost_yard_low") != risk:
            low, area = tonight.get("area_low"), True  # the area low is what calls for it
        lo = f", {'area ' if area else ''}low {shown(low, settings)}°" if low is not None else ""
        lo += " or lower" if partly and lo else ""
        word = "tonight" if not tonight.get("in_progress") else "this night"
        if risk == "hard_freeze":
            add("frost", "severe", "snowflake-alert", f"Hard freeze {word}{lo}")
        elif risk == "likely":
            add("frost", "warning", "snowflake", f"Frost likely {word}{lo}")
        else:
            add("frost", "notice", "snowflake", f"Frost possible {word}{lo}")
        if area:  # the ticker labels it as the area forecast, not as the yard
            out[-1]["ticker"] = "AREA FORECAST: " + out[-1]["text"].upper().replace(
                ", AREA LOW ", ", LOW "
            )
    t, dp, w = current.get("temp"), current.get("dewpoint"), current.get("wind_speed")
    if (
        t is not None and dp is not None and w is not None
        and t <= settings.frost_f and t - dp <= 3.0 and w <= 3.0
    ):  # fmt: skip
        add("frost_now", "notice", "snowflake", "Frost forming now")
    gust_now = max([g for g in (current.get("wind_gust"), gust_1h) if g is not None], default=None)
    if gust_now is not None and gust_now >= settings.high_wind_gust_mph:
        add("wind", "warning", "weather-windy", f"High wind, gusts {round(gust_now)} mph")
    elif forecast_gust is not None and forecast_gust[0] >= settings.high_wind_gust_mph:
        add(
            "wind_forecast", "notice", "weather-windy",
            f"Gusts to {round(forecast_gust[0])} mph forecast at "
            + _clock(forecast_gust[1], settings),
        )  # fmt: skip
    rate = current.get("rain_rate")
    if rate is not None and rate >= settings.heavy_rain_in_h:
        add("rain", "warning", "weather-pouring", f"Heavy rain, {rate:.2f} in/h")
    wbgt = current.get("wbgt")
    if wbgt is not None and wbgt >= settings.heat_warning_wbgt:
        add("heat", "severe", "sun-thermometer", f"Heat stress, WBGT {round(wbgt)}°")
    elif wbgt is not None and wbgt >= settings.heat_notice_wbgt:
        add("heat", "warning", "sun-thermometer", f"Heat stress, WBGT {round(wbgt)}°")
    hum = current.get("humidity")
    if (
        hum is not None and w is not None and dry_days is not None
        and hum <= settings.fire_humidity and w >= settings.fire_wind_mph
        and dry_days >= settings.fire_dry_days
    ):  # fmt: skip
        add("fire", "warning", "fire-alert", f"Fire weather: dry air and wind, {dry_days} dry days")
    return out


# ---- ticker ---------------------------------------------------------------------------


def _hour_word(ts: int, settings: Settings) -> str:
    return datetime.fromtimestamp(ts, settings.zone).strftime("%I %p").lstrip("0")


def rain_line(next12: Sequence[Hour], settings: Settings) -> str:
    """The rain outlook in the words of Home Assistant's ticker: the first hour at 50 % or more,
    else the peak if it is 20 % or more, else no rain expected."""
    for h in next12:
        if (h.get("pop") or 0) >= 50:
            return f"RAIN LIKELY AT {_hour_word(h['start'], settings)} — {h['pop']}%"
    peak = None
    for h in next12:
        if peak is None or (h.get("pop") or 0) > (peak.get("pop") or 0):
            peak = h
    if peak is not None and (peak.get("pop") or 0) >= 20:
        return f"RAIN CHANCE PEAKS {peak['pop']}% AT {_hour_word(peak['start'], settings)}"
    return "NO RAIN EXPECTED NEXT 12 HOURS"


def ticker_lines(
    alerts: Sequence[dict[str, Any]],
    warnings: Sequence[dict[str, Any]],
    next12: Sequence[Hour] | None,
    forecast_state: dict[str, Any],
    settings: Settings,
    now: int | None = None,
) -> dict[str, Any]:
    """The ticker's items. Storm mode (any active Weather Service alert) lists each alert, red;
    otherwise the rain outlook. Yard warnings are added to the rotation in both, labelled.
    ``ends`` holds the end time (or None) of each alert line, in the order of the first lines, so
    the page can take a line down when its alert ends. An alert that starts after ``now`` says
    from when."""
    yard = [w.get("ticker") or f"YOUR YARD: {w['text'].upper()}" for w in warnings]
    if alerts:

        def when(ts: int) -> str:
            d = datetime.fromtimestamp(ts, settings.zone)
            return d.strftime("%a %I:%M %p").upper().replace(" 0", " ")

        lines = []
        for a in alerts:
            s = "⚠ " + str(a["event"]).upper()
            if now is not None and a.get("onset") and a["onset"] > now:
                s += " FROM " + when(a["onset"])
            if a.get("ends"):
                s += " UNTIL " + when(a["ends"])
            if a.get("headline"):
                s += " — " + str(a["headline"]).upper()[:120]
            lines.append(s)
        return {"storm": True, "lines": lines + yard, "ends": [a.get("ends") for a in alerts]}
    if forecast_state.get("state") == "unavailable" or next12 is None:
        since = forecast_state.get("last_ok_ts")
        first = "FORECAST UNAVAILABLE" + (
            f" SINCE {_since(int(since), now, settings).upper()}" if since else ""
        )
    else:
        first = rain_line(next12, settings)
    return {"storm": False, "lines": [first, *yard], "ends": []}


# ---- scorecard (night_score) -------------------------------------------------------------


def history(conn: Connection, before: date, nights: int = 365) -> list[dict[str, Any]]:
    """Scored nights before ``before`` without gaps, to learn from: the forecast covered every
    hour of the night, and the station's readings all but half an hour of it (``MAX_GAP_S``)."""
    span = night_score.c.window_end - night_score.c.window_start
    rows = conn.execute(
        select(night_score)
        .where(
            night_score.c.evening < before.isoformat(),
            night_score.c.evening >= (before - timedelta(days=nights)).isoformat(),
            night_score.c.actual_low.is_not(None),
            night_score.c.forecast_hours * 3600 >= span,
            night_score.c.coverage * span >= span - MAX_GAP_S,
        )
        .order_by(night_score.c.evening)
    ).mappings()
    return [dict(r) for r in rows]


def record_prediction(
    conn: Connection, p: dict[str, Any], hourly: Sequence[Hour], now: int
) -> bool:
    """Write the afternoon prediction for a night once (the first forecast after the cut-off
    hour); it is never rewritten, so the scorecard compares like with like."""
    exists = conn.execute(
        select(night_score.c.evening).where(night_score.c.evening == p["evening"])
    ).first()
    if exists is not None:
        return False
    evening_hour = next((h for h in hourly if h["start"] == p["start"]), None)
    conn.execute(
        night_score.insert().values(
            evening=p["evening"],
            window_start=p["start"],
            window_end=p["end"],
            predicted_ts=now,
            forecast_hours=p["forecast_hours"],
            area_low=p["area_low"],
            yard_low=p["yard_low"],
            feels_pred=p["coldest_feels"],
            feels_area=p.get("feels_area"),
            feels_yard=p.get("feels_yard"),
            wind_ratio=(p.get("yard_wind") or {}).get("ratio"),
            offset=p["offset"],
            calm_clear=1 if p["calm_clear"] else 0,
            evening_wind=p["wind"],
            evening_sky=p["sky"],
            evening_dewpoint=None if evening_hour is None else evening_hour.get("dewpoint"),
            evening_humidity=None if evening_hour is None else evening_hour.get("rh"),
        )
    )
    return True


def score_nights(conn: Connection, now: int, poll_interval: int) -> int:
    """Fill in what the station measured for every predicted night that has ended."""
    open_rows = conn.execute(
        select(night_score.c.evening, night_score.c.window_start, night_score.c.window_end).where(
            night_score.c.actual_low.is_(None), night_score.c.window_end <= now
        )
    ).all()
    for evening, start, end in open_rows:
        temp = func.json_extract(raw_reading.c.checked, "$.out_temp")
        feels = func.json_extract(raw_reading.c.checked, "$.feels_like")
        lo, lo_ts, n = conn.execute(
            select(func.min(temp), raw_reading.c.ts, func.count(temp)).where(
                raw_reading.c.ts >= start, raw_reading.c.ts < end
            )
        ).one()
        fmin = conn.execute(
            select(func.min(feels)).where(raw_reading.c.ts >= start, raw_reading.c.ts < end)
        ).scalar()
        hours = conn.execute(
            select(func.min(import_hourly.c.min), func.count()).where(
                import_hourly.c.obs == "out_temp",
                import_hourly.c.hour_ts >= start,
                import_hourly.c.hour_ts < end,
            )
        ).one()
        covered = (n or 0) * poll_interval + (hours[1] or 0) * 3600
        lows = [v for v in (lo, hours[0]) if v is not None]
        conn.execute(
            night_score.update()
            .where(night_score.c.evening == evening)
            .values(
                actual_low=min(lows) if lows else None,
                actual_low_ts=lo_ts
                if lo is not None and (hours[0] is None or lo <= hours[0])
                else None,
                actual_feels=fmin,
                coverage=round(min(1.0, covered / max(1, end - start)), 3),
                scored_ts=now,
            )
        )
    return len(open_rows)


def scorecard(conn: Connection, limit: int = 7) -> list[dict[str, Any]]:
    rows = conn.execute(select(night_score).order_by(night_score.c.evening.desc()).limit(limit))
    return [dict(r) for r in rows.mappings()]
