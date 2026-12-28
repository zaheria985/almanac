from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import Connection, select

from almanac.archive import build_archive, time_weights, vector_mean, weighted_mean
from almanac.config import Settings, get_settings
from almanac.db import write_conn
from almanac.gateway import parse_livedata
from almanac.importer import FORMAT, import_statistics
from almanac.models import archive, daily_summary, raw_reading
from almanac.store import store_reading

from .conftest import gateway_fixture, payload

CHICAGO = ZoneInfo("America/Chicago")
T0 = 1_607_697_600  # 2020-12-11, a 5-minute boundary


def test_parse_gateway_fixture() -> None:
    v = parse_livedata(gateway_fixture()).values
    assert v["out_temp"] == 61.0
    assert v["out_humidity"] == 40
    assert v["wind_speed"] == 2.5 and v["wind_gust"] == 5.0 and v["wind_dir"] == 200
    assert v["day_max_gust"] == 20.0
    assert v["solar_radiation"] == 100.0 and v["uv_index"] == 1
    assert v["globe_temp"] == 62.0 and v["wbgt"] == 52.0
    assert v["pressure_abs"] == 29.8 and v["pressure_rel"] == 30.0
    assert v["rain_total"] == 1.2 and v["rain_rate"] == 0.0
    assert v["vpd"] == 1.099 and v["gw_dewpoint"] == 36.5
    assert v["wh90_voltage"] == 3.0 and v["wn38_voltage"] == 1.5
    assert v["extra_temp1"] == 55.0
    assert "gw_wind_chill" not in v  # calm air: the gateway sends none


def test_rain_comes_from_counter_deltas_and_a_reset_gives_no_rain() -> None:
    settings = get_settings()
    rains = []
    with write_conn() as conn:
        for i, counter in enumerate([0.10, 0.12, 0.12, 0.03, 0.05]):
            stored = store_reading(conn, payload(counter=counter), T0 + 60 * i, settings)
            rains.append(stored.values["rain"])
            if counter == 0.03:
                assert stored.flags["rain"].startswith("counter reset")
    # first reading has no baseline; 0.12 -> 0.03 is a reset (no rain, never negative)
    assert rains == [None, 0.02, 0.0, 0.0, 0.02]


def test_spike_is_stored_as_missing_with_a_reason_and_the_payload_kept() -> None:
    settings = get_settings()
    with write_conn() as conn:
        store_reading(conn, payload(temp=40.0), T0, settings)
        stored = store_reading(conn, payload(temp=60.0), T0 + 60, settings)
        raw = conn.execute(select(raw_reading).order_by(raw_reading.c.id.desc())).first()
    assert stored.values["out_temp"] is None
    assert stored.flags["out_temp"].startswith("spike")
    assert stored.values["dewpoint"] is None  # nothing derived from a rejected value
    assert raw is not None and '"val":"60.0"' in raw.payload  # the gateway's answer, untouched


def test_stuck_value_is_rejected_after_the_limit() -> None:
    settings = get_settings()
    with write_conn() as conn:
        for ts in range(T0, T0 + 6 * 3600 + 1, 600):
            stored = store_reading(conn, payload(pressure=29.40), ts, settings)
            assert stored.values["pressure_abs"] == 29.40  # still within the 6 h limit
        late = store_reading(conn, payload(pressure=29.40), ts + 600, settings)
    assert late.values["pressure_abs"] is None
    assert late.flags["pressure_abs"].startswith("stuck")


def test_an_outage_does_not_count_as_unchanged() -> None:
    """The same temperature before and after 5 hours without readings is not "stuck";
    a sensor that really is stuck is still found, from the time it was seen."""
    settings = get_settings()

    def temps(conn: Connection, start: int, hours: float) -> list[float | None]:
        times = range(start, start + int(hours * 3600) + 1, 600)
        return [
            store_reading(conn, payload(temp=41.0), ts, settings).values["out_temp"] for ts in times
        ]

    with write_conn() as conn:
        assert None not in temps(conn, T0, 1)
        after = temps(conn, T0 + 6 * 3600, 4)
    assert after[:18] == [41.0] * 18  # 1 h before the outage and the first 3 h after it
    assert after[-1] is None


def test_time_weighted_average_uses_spans_and_caps_gaps() -> None:
    # readings at 0, 60, 90 s; next reading at 300; cap 150 s
    weights = time_weights([0, 60, 90], 300, nominal=60, cap=150)
    assert weights == [60.0, 30.0, 150.0]
    assert weighted_mean([10.0, 40.0, 20.0], weights) == pytest.approx(
        (10 * 60 + 40 * 30 + 20 * 150) / 240
    )
    assert weighted_mean([None, 40.0, None], weights) == 40.0  # missing values are left out
    assert time_weights([0], None, nominal=60, cap=150) == [60.0]


def test_vector_mean_wind() -> None:
    w = [60.0, 60.0]
    direction, _, _ = vector_mean([10.0, 10.0], [0.0, 90.0], w)
    assert direction == pytest.approx(45.0)
    direction, _, _ = vector_mean([10.0, 10.0], [350.0, 10.0], w)
    assert direction == pytest.approx(0.0, abs=1e-6) or direction == pytest.approx(360.0)
    # stronger wind weighs more
    direction, _, _ = vector_mean([30.0, 10.0], [0.0, 90.0], w)
    assert direction is not None and direction < 45
    # calm, or opposite winds that cancel: no direction
    assert vector_mean([0.0, 0.0], [0.0, 90.0], w)[0] is None
    assert vector_mean([5.0, 5.0], [0.0, 180.0], w)[0] is None


def _local(*args: int, fold: int = 0) -> int:
    return int(datetime(*args, tzinfo=CHICAGO, fold=fold).timestamp())  # type: ignore[misc]


def test_daily_low_and_high_with_times_across_midnight_on_a_dst_day() -> None:
    # 1 Nov 2020 is the 25-hour day (clocks go back at 2 am). Readings every 5 minutes.
    settings = Settings(poll_interval=300, qc_limits={"out_temp": {"spike_per_min": 1000}})
    start = _local(2020, 10, 31, 22, 0)
    end = _local(2020, 11, 2, 2, 0)
    special = {
        _local(2020, 10, 31, 23, 55): 20.0,  # Oct 31's low, five minutes before midnight
        _local(2020, 11, 1, 0, 0): 25.0,  # Nov 1's low, at local midnight exactly
        _local(2020, 11, 1, 1, 30, fold=1): 90.0,  # Nov 1's high, in the repeated hour (CST)
        _local(2020, 11, 2, 0, 0): 95.0,  # belongs to Nov 2
    }
    with write_conn() as conn:
        for i, ts in enumerate(range(start, end, 300)):
            temp = special.get(ts, 50.0 + 0.01 * i)
            store_reading(conn, payload(temp=temp), ts, settings)
        build_archive(conn, settings, end + 3600)
        rows = {
            (r.day, r.obs): r
            for r in conn.execute(select(daily_summary).where(daily_summary.c.obs == "out_temp"))
        }
    nov1 = rows[("2020-11-01", "out_temp")]
    assert (nov1.min, nov1.min_ts) == (25.0, _local(2020, 11, 1, 0, 0))
    assert (nov1.max, nov1.max_ts) == (90.0, _local(2020, 11, 1, 1, 30, fold=1))
    assert nov1.sumtime == 25 * 3600  # the whole 25-hour day is covered, no more, no less
    assert nov1.count == 300
    assert rows[("2020-10-31", "out_temp")].min == 20.0
    assert rows[("2020-11-02", "out_temp")].max == 95.0


def _export(rows_temp: list[dict[str, float]], rows_rain: list[dict[str, float]]) -> dict:  # type: ignore[type-arg]
    return {
        "format": FORMAT,
        "series": [
            {
                "statistic_id": "sensor.my_station_outdoor_temperature",
                "unit": "°F",
                "rows": rows_temp,
            },
            {
                "statistic_id": "sensor.my_station_yearly_rain_piezo",
                "unit": "in",
                "rows": rows_rain,
            },
            {"statistic_id": "sensor.something_else", "unit": "W", "rows": []},
        ],
    }


MAP = {
    "sensor.my_station_outdoor_temperature": ("out_temp", "°F"),
    "sensor.my_station_yearly_rain_piezo": ("rain", "in"),
}


def test_importer_is_idempotent_and_station_data_wins() -> None:
    settings = get_settings()
    h0 = _local(2020, 12, 9, 15, 0)
    temps = [
        {"start": (h0 + 3600 * i) * 1000, "min": 40.0 + i, "mean": 45.0 + i, "max": 50.0 + i}
        for i in range(4)
    ]
    rains = [{"start": (h0 + 3600 * i) * 1000, "change": c} for i, c in enumerate([0, 0.02, -1, 0])]
    data = _export(temps, rains)
    with write_conn() as conn:
        # the station's own first reading is in the fourth hour: that hour is not imported
        store_reading(conn, payload(temp=60.0), h0 + 3 * 3600 + 120, settings)
        first = import_statistics(conn, data, settings, MAP)
        second = import_statistics(conn, data, settings, MAP)
        rows = conn.execute(
            select(archive).where(archive.c.source == "ha_hourly").order_by(archive.c.ts)
        ).all()
        day = conn.execute(
            select(daily_summary).where(
                daily_summary.c.day == "2020-12-09", daily_summary.c.obs == "out_temp"
            )
        ).one()
    assert first.hours == second.hours == 3
    assert "sensor.something_else" in first.series_ignored
    assert len(rows) == 3  # not doubled by the second run
    assert [r.interval_s for r in rows] == [3600] * 3
    assert [r.rain for r in rows] == [0.0, 0.02, 0.0]  # a negative change is no rain
    # the day's low/high are Home Assistant's hourly extremes plus the station's own reading
    assert (day.min, day.min_ts) == (40.0, h0)
    assert day.max == 60.0
