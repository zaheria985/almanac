"""Quality checks applied before a reading is stored.

1. Range limits per value. 2. Spike check: a jump larger than a set amount per minute against
the last accepted value (only if that value is at most SPIKE_LOOKBACK old, so a real step after a
gap is accepted). 3. Stuck check: a value unchanged for longer than a set time. Time without
readings (over OUTAGE) does not count: nobody saw whether it changed.

A value that fails is stored as missing with a reason; the gateway's answer is kept untouched in
the raw layer. Nothing is ever altered or interpolated. Every limit can be overridden with
ALMANAC_QC_LIMITS. Wind, rain, sun and UV have no stuck check (calm nights, dry weeks and dark
nights hold them still for hours, legitimately).

4. Lone gust: wind may jump at any time, so it has no spike check. But a storm gust does not stand
alone: the wind in the same reading or in the readings a minute either side is up as well. A gust
of at least ``lone_min`` mph that is ``lone_times`` the highest of those is a fault. This needs
the reading after it, so a gust counts at first and is taken out one poll later.
"""

from dataclasses import dataclass
from typing import Any

SPIKE_LOOKBACK = 600  # seconds
OUTAGE = 900  # seconds without the value before the stuck check leaves the gap out
# How far off (seconds) the readings either side may be to judge a lone gust. Closer, a single real
# gust can fall between them; further, a whole squall can.
LONE_NEIGHBOUR = (30, 180)

# name -> limits: min, max, spike_per_min, stuck_hours. A missing key means no such check.
DEFAULT_LIMITS: dict[str, dict[str, float]] = {
    "out_temp": {"min": -40, "max": 130, "spike_per_min": 5, "stuck_hours": 4},
    "out_humidity": {"min": 0, "max": 100, "spike_per_min": 20, "stuck_hours": 12},
    "wind_speed": {"min": 0, "max": 150},
    "wind_gust": {"min": 0, "max": 200, "lone_min": 50, "lone_times": 4},
    "day_max_gust": {"min": 0, "max": 200},
    "wind_dir": {"min": 0, "max": 360},
    "wind_dir_avg10": {"min": 0, "max": 360},
    "solar_radiation": {"min": 0, "max": 1800},
    "uv_index": {"min": 0, "max": 20},
    "globe_temp": {"min": -40, "max": 170, "spike_per_min": 15, "stuck_hours": 4},
    "wbgt": {"min": -40, "max": 130, "spike_per_min": 10},
    "vpd": {"min": 0, "max": 10},
    "pressure_abs": {"min": 25, "max": 32.5, "spike_per_min": 0.1, "stuck_hours": 6},
    "pressure_rel": {"min": 26, "max": 33, "spike_per_min": 0.1},
    "in_temp": {"min": 20, "max": 120, "spike_per_min": 5},
    "in_humidity": {"min": 0, "max": 100},
    "rain_rate": {"min": 0, "max": 20},
    "rain_total": {"min": 0, "max": 10000},
    "bucket_rain_rate": {"min": 0, "max": 20},
    "bucket_rain_total": {"min": 0, "max": 10000},
    "lightning_count": {"min": 0, "max": 100000},
    "lightning_distance": {"min": 0, "max": 100},
    "gw_feels_like": {"min": -80, "max": 170},
    "gw_dewpoint": {"min": -80, "max": 100},
    "gw_wind_chill": {"min": -80, "max": 60},
    "extra_temp1": {"min": -40, "max": 130},
    "extra_temp2": {"min": -40, "max": 130},
    "extra_temp3": {"min": -40, "max": 130},
}
# Humidity sits at 98-100 % for hours in fog or long rain, so it is not "stuck" up there.
STUCK_EXEMPT_ABOVE: dict[str, float] = {"out_humidity": 98}


@dataclass
class FieldState:
    last_value: float | None = None
    last_change_ts: int | None = None
    good_value: float | None = None
    good_ts: int | None = None
    seen_ts: int | None = None  # when the value last came, accepted or not

    def to_json(self) -> dict[str, Any]:
        return {
            "last_value": self.last_value,
            "last_change_ts": self.last_change_ts,
            "good_value": self.good_value,
            "good_ts": self.good_ts,
            "seen_ts": self.seen_ts,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "FieldState":
        return cls(
            last_value=data.get("last_value"),
            last_change_ts=data.get("last_change_ts"),
            good_value=data.get("good_value"),
            good_ts=data.get("good_ts"),
            seen_ts=data.get("seen_ts"),
        )


def merged_limits(overrides: dict[str, dict[str, float]]) -> dict[str, dict[str, float]]:
    limits = {name: dict(spec) for name, spec in DEFAULT_LIMITS.items()}
    for name, spec in overrides.items():
        limits.setdefault(name, {}).update(spec)
    return limits


def lone_gust(
    before: dict[str, float | None],
    reading: dict[str, float | None],
    after: dict[str, float | None],
    limits: dict[str, dict[str, float]],
) -> list[str]:
    """The wind values of ``reading`` that stand alone: [], ["wind_gust"], or also "wind_speed"
    when the reading's average is just as impossible next to its neighbours."""
    spec = limits.get("wind_gust", {})
    gust, sides = reading.get("wind_gust"), [before.get("wind_gust"), after.get("wind_gust")]
    around = [g for g in sides if g is not None]
    if gust is None or len(around) < 2 or "lone_min" not in spec or "lone_times" not in spec:
        return []

    def alone(value: float, near: float) -> bool:
        return value >= spec["lone_min"] and value >= spec["lone_times"] * near

    speed = reading.get("wind_speed") or 0.0
    if not alone(gust, max(around)):
        return []
    if alone(speed, max(around)):
        return ["wind_gust", "wind_speed"]
    return ["wind_gust"] if alone(gust, speed) else []


def check_value(
    name: str,
    value: float,
    ts: int,
    state: FieldState,
    limits: dict[str, dict[str, float]],
) -> str | None:
    """The reason a value is rejected, or None if it passes. Updates ``state``."""
    spec = limits.get(name, {})
    gap = ts - state.seen_ts if state.seen_ts is not None else 0
    if gap > OUTAGE and state.last_change_ts is not None:
        state.last_change_ts += gap
    state.seen_ts = ts
    if "min" in spec and value < spec["min"]:
        return f"range: {value} below {spec['min']}"
    if "max" in spec and value > spec["max"]:
        return f"range: {value} above {spec['max']}"

    reason: str | None = None
    if (
        "spike_per_min" in spec
        and state.good_value is not None
        and state.good_ts is not None
        and 0 < ts - state.good_ts <= SPIKE_LOOKBACK
    ):
        minutes = max((ts - state.good_ts) / 60.0, 1.0)
        rate = abs(value - state.good_value) / minutes
        if rate > spec["spike_per_min"]:
            reason = (
                f"spike: {rate:.2f}/min against {state.good_value} (limit {spec['spike_per_min']})"
            )

    if reason is None and "stuck_hours" in spec:
        exempt = value >= STUCK_EXEMPT_ABOVE.get(name, float("inf"))
        if state.last_value == value and state.last_change_ts is not None and not exempt:
            if ts - state.last_change_ts > spec["stuck_hours"] * 3600:
                reason = f"stuck: unchanged at {value} for over {spec['stuck_hours']} h"
        else:
            state.last_value, state.last_change_ts = value, ts

    if reason is None:
        state.good_value, state.good_ts = value, ts
    return reason
