"""The WH40 tipping bucket ("rain") and the WH57 lightning sensor ("lightning")."""

import json
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from almanac.archive import build_archive
from almanac.config import Settings
from almanac.db import set_state, write_conn
from almanac.gateway import parse_livedata
from almanac.models import archive, daily_summary
from almanac.page import lightning_part, page_data, strikes_between
from almanac.store import store_reading

from .conftest import payload

CHICAGO = ZoneInfo("America/Chicago")
T0 = 1_607_697_600  # a 5-minute boundary

# Made-up samples in the gateway's shape.
BUCKET = json.loads(
    '[{"id":"0x0D","val":"0.05 in"},{"id":"0x0E","val":"0.00 in/Hr"},'
    '{"id":"0x7D","val":"0.05 in"},{"id":"0x7C","val":"0.05 in"},{"id":"0x10","val":"0.05 in"},'
    '{"id":"0x11","val":"0.05 in"},{"id":"0x12","val":"0.05 in"},'
    '{"id":"0x13","val":"0.05 in","battery":"5","voltage":"1.5"},{"id":"0x14","val":"0.05 in"}]'
)
NO_STRIKE = json.loads(
    '[{"distance":"--.-","date":"","timestamp":"--/--/---- --:--:--","count":"0","battery":"5"}]'
)


def _strike(distance: str = "6.2 mi", count: str = "3") -> list[dict[str, Any]]:
    return [
        {
            "distance": distance,
            "date": "",
            "timestamp": "12/13/2020 14:05:22",
            "count": count,
            "battery": "4",
        }
    ]


def test_bucket_and_no_strike_samples() -> None:
    p = parse_livedata({**payload(counter=0.04), "rain": BUCKET, "lightning": NO_STRIKE})
    v = p.values
    for name in ("event", "hour", "24h", "day", "week", "month", "year", "total"):
        assert v[f"bucket_rain_{name}"] == 0.05
    assert v["bucket_rain_rate"] == 0.0
    assert v["bucket_battery"] == 5 and v["bucket_voltage"] == 1.5
    assert v["rain_total"] == 0.04  # the piezo is untouched
    assert v["lightning_count"] == 0
    assert v["lightning_distance"] is None and v["lightning_last_ts"] is None
    assert v["lightning_battery"] == 5
    assert not p.problems  # placeholders are "no strike yet", not unreadable values


def test_real_strike_and_km() -> None:
    v = parse_livedata({"lightning": _strike()}, CHICAGO).values
    assert v["lightning_count"] == 3 and v["lightning_distance"] == 6.2
    assert v["lightning_last_ts"] == datetime(2020, 12, 13, 14, 5, 22, tzinfo=CHICAGO).timestamp()
    km = parse_livedata({"lightning": _strike("10 km")}).values
    assert km["lightning_distance"] == pytest.approx(6.21371)
    iso = [{"date": "2020-12-13T14:05:22", "count": "1", "distance": "3 mi"}]
    assert (
        parse_livedata({"lightning": iso}, CHICAGO).values["lightning_last_ts"]
        == (v["lightning_last_ts"])
    )


def test_both_sections_missing() -> None:
    p = parse_livedata(payload())
    assert not any(k.startswith(("bucket_", "lightning_")) for k in p.values)
    assert not p.problems


def test_bucket_rain_and_lightning_through_archive_and_daily() -> None:
    settings = Settings(poll_interval=60)
    distances = ["--.-", "9.0 mi", "4.5 mi", "7.0 mi", "8.0 mi"]
    with write_conn() as conn:
        rains = []
        for i, counter in enumerate([0.10, 0.12, 0.15, 0.15, 0.16]):
            body = {
                **payload(counter=0.0),
                "rain": [{"id": "0x14", "val": f"{counter} in"}],
                "lightning": _strike(distances[i], str(i)),
            }
            rains.append(store_reading(conn, body, T0 + 60 * i, settings).values["bucket_rain"])
        assert rains == [None, 0.02, 0.03, 0.0, 0.01]
        store_reading(conn, payload(), T0 + 300, settings)  # bucket and WH57 offline
        build_archive(conn, settings, T0 + 3600)
        row = conn.execute(select(archive).where(archive.c.ts == T0)).mappings().one()
        daily = {
            r.obs: r
            for r in conn.execute(
                select(daily_summary).where(
                    daily_summary.c.obs.in_(["lightning_count", "lightning_distance"])
                )
            )
        }
    assert row["bucket_rain"] == pytest.approx(0.06)
    assert row["rain"] == 0.0  # the piezo counter did not move
    assert row["lightning_count"] == 4 and row["lightning_distance"] == 4.5
    assert daily["lightning_count"].max == 4
    assert daily["lightning_distance"].min == 4.5


def test_strikes_between_counts_rises_and_the_midnight_reset() -> None:
    assert strikes_between([2, 2, 5, None, 7]) == 5
    assert strikes_between([9, 11, 0, 3]) == 5  # 2 before midnight, 3 after the reset
    assert strikes_between([4]) is None


def test_page_lightning_part() -> None:
    settings = Settings(poll_interval=60)
    now = T0 + 300
    with write_conn() as conn:
        set_state(conn, "last_poll", {"ok_ts": now})
        for i, count in enumerate(["1", "1", "3", "4", "7"]):
            body = {**payload(), "lightning": _strike("4.3 mi", count)}
            store_reading(conn, body, now - 240 + 60 * i, settings)
    lt = page_data(settings, now=now)["lightning"]
    assert lt["reporting"] and lt["today"] == 7 and lt["distance"] == 4.3
    assert lt["last_hour"] == 6 and lt["last_ts"] is not None
    assert lightning_part({"out_temp": 50.0}, [], False) == {"reporting": False}  # WH57 offline
    assert lightning_part({"lightning_count": 0}, [], True) == {"reporting": False}  # silent
    none = lightning_part({"lightning_count": 0, "lightning_battery": 5}, [], False)
    assert none["today"] == 0 and none["last_ts"] is None and none["last_hour"] is None
