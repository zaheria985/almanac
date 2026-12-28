"""Every reading's own history (almanac/history.py) and the values added to the archive later."""

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from almanac import history, strikes
from almanac.archive import backfill, build_archive
from almanac.collector import fill_added
from almanac.config import Settings, get_settings
from almanac.db import get_state, set_state, write_conn
from almanac.fields import ADDED_LATER, ARCHIVE_VALUES, FIELDS
from almanac.gateway import parse_livedata
from almanac.main import app
from almanac.models import archive, daily_summary, forecast_fetch, night_score, raw_reading
from almanac.store import store_reading

from .conftest import payload

DAY = 86400
NOON = 1_608_400_800  # 19 Dec 2020, 12:00 in Chicago
STATIC = Path(history.__file__).parent / "static"


def body(globe: float = 60.0, extra: str = "-4.0", volts: str = "3.1", **kw: Any) -> dict[str, Any]:
    out = payload(**kw)
    out["common_list"].append({"id": "0xA1", "val": f"{globe}", "unit": "F", "voltage": volts})
    out["ch_aisle"] = [
        {"channel": "1", "temp": "38.0", "unit": "F", "humidity": "None", "battery": "0"},
        {"channel": "2", "temp": extra, "unit": "F", "humidity": "None", "battery": "0"},
        {"channel": "3", "temp": "-20.0", "unit": "C", "humidity": "None", "battery": "0"},
    ]
    return out


def record(start: int, bodies: list[dict[str, Any]], step: int = 60) -> int:
    settings = get_settings()
    with write_conn() as conn:
        for i, b in enumerate(bodies):
            store_reading(conn, b, start + i * step, settings)
        end = start + len(bodies) * step + 600
        build_archive(conn, settings, end)
    return end


def view(name: str, rng: str = "24h", back: int = 0, now: int = NOON) -> dict[str, Any]:
    found = history.history_view(get_settings(), name, rng, back, now)
    assert found is not None
    return found


def test_all_three_extra_channels_are_read() -> None:
    v = parse_livedata(body()).values
    assert (v["extra_temp1"], v["extra_temp2"], v["extra_temp3"]) == (38.0, -4.0, -4.0)


def test_everything_kept_in_the_archive_has_a_history() -> None:
    """A reading added to the record later cannot be left without a page again."""
    assert {r.name for r in history.READINGS} == set(ARCHIVE_VALUES)
    assert all(r.name in FIELDS for r in history.READINGS)


def test_black_globe_over_a_day_and_a_month() -> None:
    record(NOON - 7200, [body(globe=60 + i / 10) for i in range(30)])
    day = view("globe_temp")
    assert day["now"] == 62.9 and day["since"] == "2020-12-19" and not day["older"]
    assert day["low"] == {"v": 60.0, "ts": NOON - 7200}
    assert day["high"] == {"v": 62.9, "ts": NOON - 7200 + 29 * 60}  # the reading, not the average
    assert len(day["points"]) == 6 and day["points"][0]["v"] == pytest.approx(60.2)
    month = view("globe_temp", "30d")
    assert month["start"] == "2020-12-13" and month["end"] == "2020-12-19"  # no empty weeks before
    assert [p["v"] is None for p in month["points"]] == [True] * 6 + [False]
    assert month["points"][-1]["low"] == 60.0 and month["points"][-1]["high"] == 62.9


def test_earlier_days_can_be_reached_and_gaps_stay_gaps() -> None:
    record(NOON - 3 * 86400 - 3600, [body(globe=70.0)] * 10)
    record(NOON - 3600, [body(globe=50.0)] * 10)
    assert view("globe_temp")["high"]["v"] == 50.0 and view("globe_temp")["older"]
    assert view("globe_temp", back=1)["points"] == []
    back = view("globe_temp", back=3)
    assert back["high"]["v"] == 70.0
    assert (back["start"], back["end"]) == (NOON - 3 * DAY - DAY // 2, NOON - 3 * DAY + DAY // 2)
    assert view("globe_temp", back=10**9)["back"] == 3  # stops where the record begins
    week = view("globe_temp", "7d")
    assert week["by"] == "time" and len(week["points"]) == 2


def test_rain_is_totalled_and_gusts_are_the_highest() -> None:
    counters = [0.10, 0.12, 0.15, 0.15, 0.16]
    record(NOON - 3600, [body(counter=c, wind=5, gust=g, direction=90) for c, g in
                         zip(counters, (8, 21, 9, 9, 9), strict=True)])  # fmt: skip
    rain = view("rain")
    assert rain["total"] == 0.06 and rain["now"] == 0.06 and rain["most"]["v"] == 0.06
    assert view("rain", "7d")["by"] == "day" and view("rain", "7d")["total"] == 0.06
    gust = view("wind_gust")
    assert gust["high"]["v"] == 21 and gust["low"] is None and gust["average"] is None
    assert view("wind_dir")["points"][0]["v"] == 90.0 and view("wind_dir")["now"] == 90.0
    record(NOON - 1200, [body(counter=0.16, wind=0, direction=90)])
    assert view("wind_dir")["now"] is None and view("wind_dir")["calm"]
    assert view("wind_dir", "30d")["points"][-1]["v"] == 90.0


def test_strikes_are_counted_once_and_a_quiet_day_is_zero() -> None:
    def strike(count: int, far: str) -> dict[str, Any]:
        return {**body(), "lightning": [{"count": str(count), "distance": far, "battery": "5"}]}

    record(NOON - 86400 - 3600, [strike(0, "--.-")] * 5 + [strike(3, "6.0 mi")] * 10)
    record(NOON - 3600, [strike(0, "6.0 mi")] * 10)
    assert view("lightning_count")["total"] == 0  # yesterday's strikes are not today's
    week = {p["day"]: p["v"] for p in view("lightning_count", "7d")["points"]}
    assert week["2020-12-18"] == 3 and week["2020-12-19"] == 0 and week["2020-12-17"] is None
    far = view("lightning_distance", "30d")
    assert far["closest"]["v"] == 6.0 and far["points"][-1]["v"] is None


def test_zero_volts_is_not_a_battery_reading() -> None:
    record(NOON - 3600, [body(volts=v) for v in ("3.1", "0", "3.1", "3.1", "3.1")])
    volts = view("wn38_voltage")
    assert volts["low"]["v"] == 3.1 and volts["points"][0]["v"] == 3.1


def test_values_added_later_are_filled_in_for_the_time_before() -> None:
    """A database from before channels 2 and 3 were read: nothing else in it may change."""
    record(NOON - 86400, [body(extra=f"{-4 + i}.0") for i in range(10)])
    record(NOON - 3600, [body(extra="300.0", counter=0.2)] * 10)
    with write_conn() as conn:
        for r in conn.execute(select(raw_reading)).all():
            old = {
                k: v
                for k, v in json.loads(r.checked).items()
                if k not in ("extra_temp2", "extra_temp3")
            }
            conn.execute(
                raw_reading.update().where(raw_reading.c.id == r.id).values(checked=json.dumps(old))
            )
        conn.execute(archive.update().values(dict.fromkeys(ADDED_LATER)))
        conn.execute(daily_summary.delete().where(daily_summary.c.obs.in_(ADDED_LATER)))
        conn.execute(text("delete from collector_state where key = 'added_later_filled_to'"))
        rest = [c for c in archive.c if c.name not in ADDED_LATER]
        before = conn.execute(select(*rest)).all(), conn.execute(select(daily_summary)).all()
    fill_added(get_settings())
    with write_conn() as conn:
        others = daily_summary.c.obs.not_in(ADDED_LATER)
        assert (
            conn.execute(select(*rest)).all(),
            conn.execute(select(daily_summary).where(others)).all(),
        ) == before
        assert backfill(conn, get_settings()) is None
    extra = view("extra_temp2", "7d")
    assert extra["low"]["v"] == -4.0 and extra["high"]["v"] == 5.0  # 300 is out of range
    assert view("extra_temp3")["now"] == -4.0
    assert view("wn38_voltage", "30d")["points"][-2]["v"] == 3.1


def test_filling_carries_on_after_a_stop_and_never_stops_the_polling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record(NOON - 86400, [body()] * 10)
    record(NOON - 3600, [body()] * 10)
    with write_conn() as conn:
        assert backfill(conn, get_settings()) == "2020-12-18"
        assert get_state(conn, "added_later_filled_to") > 0
        assert backfill(conn, get_settings()) == "2020-12-19"
        assert backfill(conn, get_settings()) is None
        set_state(conn, "added_later_filled_to", 0)

    def broken(*_: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("almanac.collector.backfill", broken)
    fill_added(get_settings())  # says so in the log, raises nothing


def test_list_and_addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALMANAC_EXTRA_TEMP2_LABEL", "Garden shed")
    get_settings.cache_clear()
    record(NOON - 3600, [body()] * 10)
    rows = {r["name"]: r for r in history.readings_view(get_settings(), NOON)["readings"]}
    assert rows["globe_temp"]["now"] == 60.0 and rows["extra_temp2"]["label"] == "Garden shed"
    assert "lightning_count" not in rows  # never recorded: not listed
    with TestClient(app) as client:
        assert client.get("/api/v1/past/readings").status_code == 200
        assert client.get("/api/v1/past/history?reading=globe_temp&range=1y").status_code == 200
        for bad in ("nonsense", "lightning_count"):
            assert client.get(f"/api/v1/past/history?reading={bad}").status_code == 404
        assert client.get("/api/v1/past/history?reading=rain&range=5y").status_code == 422


def test_every_reading_tapped_on_the_weather_page_has_a_history() -> None:
    import re

    tapped = set(re.findall(r'data-read="(\w+)"', (STATIC / "index.html").read_text("utf-8")))
    assert {"globe_temp", "pressure_rel", "wind_gust", "rain", "uv_index"} <= tapped
    assert tapped <= set(history.BY_NAME)


def test_labels_default_to_empty() -> None:
    assert Settings().extra_temp2_label == "" == Settings().extra_temp3_label


def fetched(kind: str, ts: int, body: Any) -> None:
    with write_conn() as conn:
        conn.execute(
            forecast_fetch.insert().values(
                ts=ts, url="", kind=kind, status=200, body=json.dumps(body)
            )
        )


def test_air_quality_and_pollen_have_a_history() -> None:
    for i, aqi in enumerate((40, 60, 50)):
        fetched("air", NOON - 7200 + i * 3600, {"aqi": aqi, "pm2_5": 9.5, "pm10": 20, "ozone": 70})
    fetched("air", NOON - 2 * DAY, {"aqi": 90, "pm2_5": None, "pm10": None, "ozone": None})
    days = [
        {"date": "2020-12-19", "tree": {"level": "low", "ppm": 12}, "grass": {}, "weed": None},
        {"date": "2020-12-20", "tree": {"level": "high", "ppm": 300}},
    ]
    fetched("pollen", NOON - 3600, {"days": days})
    day = view("aqi", now=NOON + 60)
    assert day["area"] and day["now"] == 50 and day["high"] == {"v": 60.0, "ts": NOON - 3600}
    assert [p["v"] for p in day["points"]] == [40, 60, 50]
    month = view("aqi", "30d", now=NOON + 60)
    assert [p["v"] for p in month["points"]][-3:] == [90, None, 50] and month["average"] == 70
    assert view("pollen_tree")["now"] == 12  # today's own number, not tomorrow's forecast
    assert view("pollen_grass")["now"] is None and view("pollen_grass")["points"] == []
    assert view("pm2_5", "30d")["points"][-3]["v"] is None


def test_network_strikes_are_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALMANAC_LATITUDE", "40.0")
    monkeypatch.setenv("ALMANAC_LONGITUDE", "-90.0")
    get_settings.cache_clear()
    strikes.STORE.clear()
    push = [
        {"lat": 40.1, "lon": -90.0, "t": NOON - 60},
        {"lat": 40.2, "lon": -90.0, "t": NOON - 30},
        {"lat": 40.8, "lon": -90.0, "t": NOON - 20},  # 55 miles: kept, not counted as near
        {"lat": 42.0, "lon": -90.0, "t": NOON - 10},  # too far to keep
    ]
    for _ in range(2):  # sent again: the same strikes
        assert strikes.ingest(get_settings(), {"strikes": push}, NOON) == 4
    strikes.ingest(get_settings(), {"strikes": []}, NOON - 7200)
    near = view("strikes_near", now=NOON + 60)
    assert near["now"] == 2 and near["total"] == 2
    assert [p["v"] for p in near["points"]] == [0, 2, 0]  # quiet hours heard, too
    assert view("strikes_near", "30d", now=NOON + 60)["points"][-1]["v"] == 2
    far = view("strikes_closest", now=NOON + 60)
    assert far["closest"]["v"] == 6.9 and far["now"] == 13.8
    with write_conn() as conn:
        assert conn.execute(text("select count(*) from area_strike")).scalar() == 3


def test_the_map_goes_on_when_strikes_cannot_be_saved(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> Any:
        raise OSError("disk full")

    monkeypatch.setattr(strikes, "write_conn", broken)
    strikes.keep({"a": strikes.Strike(1.0, 1.0, NOON)}, NOON)


def test_forecast_lows_beside_what_the_station_measured() -> None:
    begin = NOON - DAY + 6 * 3600
    with write_conn() as conn:
        conn.execute(
            night_score.insert().values(
                evening="2020-12-18", window_start=begin, window_end=begin + 50400,
                predicted_ts=begin - 7200, forecast_hours=14, calm_clear=0, area_low=30.0,
                actual_low=26.5, scored_ts=begin + 60000,
            )
        )  # fmt: skip
    a, b = view("night_forecast"), view("night_low", "30d")
    assert a["range"] == "7d" and a["area"] and not b["area"]
    assert {p["day"]: p["v"] for p in a["points"]}["2020-12-18"] == 30.0
    assert b["now"] == 26.5 and b["low"]["v"] == 26.5


def test_past_alerts() -> None:
    def alert(i: str, start: int, end: int, *refs: str) -> dict[str, Any]:
        return {"id": i, "event": f"Alert {i[0]}", "references": refs, "onset": start, "ends": end}

    t = NOON - DAY
    fetched("alerts", t, [alert("a1", t, t + 9000)])
    fetched("alerts", t + 600, [alert("a2", t + 600, t + 7200, "a1"), alert("b1", t, t + 9000)])
    fetched("alerts", t + 1200, [alert("a2", t + 600, t + 7200, "a1")])  # b called off early
    fetched("alerts", t + 7300, [])
    fetched("alerts", NOON - 60, [alert("c1", NOON - 60, NOON + 600)])
    got = history.readings_view(get_settings(), NOON)["alerts"]
    assert [(a["event"], a["start"], a["end"], a["on"]) for a in got] == [
        ("Alert c", NOON - 60, NOON + 600, True),
        ("Alert a", t, t + 7200, False),
        ("Alert b", t, t + 1200, False),
    ]
