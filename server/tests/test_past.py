import asyncio
import json
from datetime import date, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from almanac import archive, area, config, past
from almanac.app import create_app
from almanac.db import read_conn, write_conn
from almanac.models import area_daily, raw_reading
from almanac.store import store_reading

from .conftest import FIXTURES, payload

PRIMARY, CROSS = "USC00999991", "USC00999992"


def fixture_rows() -> list[dict[str, Any]]:
    data: list[dict[str, Any]] = json.loads((FIXTURES / "noaa_daily_summaries.json").read_text())
    return data


def put(station: str, rows: list[tuple[str, float | None, float | None, float | None]]) -> None:
    days = [
        area.AreaDay(station, d, {"tmax": hi, "tmin": lo, "prcp": p, "snow": None})
        for d, hi, lo, p in rows
    ]
    with write_conn() as conn:
        area.store_days(conn, days, 1)
    area.clear_caches()  # each test has a fresh database; the cache keys would collide


def test_noaa_rows_parse_with_flags_and_gaps() -> None:
    days = {(d.station, d.day): d for d in area.parse_rows(fixture_rows())}
    first = days[(PRIMARY, "2024-03-05")]
    assert first.values["tmax"] == 60.0 and first.values["tmin"] == 35.0
    assert first.values["prcp"] is None and "prcp" not in first.flags  # blank stays a gap
    flagged = days[(PRIMARY, "2024-03-07")]
    assert flagged.values["tmin"] is None  # quality flag I: value dropped, flag kept
    assert flagged.flags["tmin"].startswith("quality flag I")
    assert flagged.values["prcp"] == 0.25  # a measurement flag (T) is not a quality failure
    assert days[(CROSS, "2024-03-06")].values["tmin"] == 41.0


def test_load_is_idempotent_and_sends_no_identity() -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        station = request.url.params["stations"]
        return httpx.Response(200, json=[r for r in fixture_rows() if r["STATION"] == station])

    settings = config.get_settings()
    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))

    for _ in range(2):
        asyncio.run(area.load(settings, date(2024, 1, 1), date(2024, 12, 31), client, pause=0))
    with read_conn() as conn:
        assert conn.execute(select(func.count()).select_from(area_daily)).scalar() == 4
    assert len(seen) == 4  # one request per station per year, twice
    assert all("key" not in str(r.url).lower() and "token" not in str(r.url) for r in seen)
    assert {r.headers["user-agent"] for r in seen} == {area.USER_AGENT}
    assert "@" not in area.USER_AGENT and "." not in area.USER_AGENT


def test_normals_records_and_dry_spell_maths() -> None:
    rows: list[dict[str, Any]] = []
    for y in (1991, 1992):
        d = date(y, 6, 1)
        while d < date(y, 6, 30):
            hot = 90.0 if y == 1991 else 80.0
            rows.append(
                {"day": d.isoformat(), "tmax": hot, "tmin": 60.0, "prcp": 0.0, "snow": None}
            )
            d += timedelta(days=1)
    rows[5]["prcp"] = 1.0  # 1991-06-06 breaks the first run
    del rows[20]  # a missing day ends a run too
    norm = area.normals(rows, (1991, 1992))
    jun15 = norm[area.doy_of(6, 15) - 1]
    # +-7 days pooled: 14 days at 90 (one deleted) and 15 at 80
    assert jun15["high"] == pytest.approx((14 * 90 + 15 * 80) / 29, abs=0.05) and jun15[
        "low"
    ] == pytest.approx(60.0)
    rec = area.date_records(rows, 6, 15)
    assert rec["high"] == {"value": 90.0, "day": "1991-06-15"}
    assert rec["low"]["value"] == 60.0
    ex = area.extremes(rows)
    assert ex["wettest"] == {"value": 1.0, "day": "1991-06-06"}
    assert ex["dry_spell"]["days"] == 29  # all of June 1992; 1991 is cut by rain and a gap


def test_pre_station_dates_use_area_history_only() -> None:
    settings = config.get_settings()
    put(PRIMARY, [("2020-11-30", 55.0, 33.0, 0.2)])
    put(CROSS, [("2020-11-30", 56.0, 31.0, 0.3)])
    early = past.day_view(settings, date(2020, 11, 30))
    assert early["before_station"] is True and early["station"] is None
    assert early["area_day"]["source"] == "area" and early["area_day"]["tmax"] == 55.0
    assert early["crosscheck_day"]["tmax"] == 56.0
    missing = past.day_view(settings, date(2020, 11, 29))
    assert missing["area_day"] is None  # a gap stays a gap


def test_trend_days_are_tagged_and_never_blended() -> None:
    settings = config.get_settings()
    put(PRIMARY, [("2020-12-03", 50.0, 30.0, 0.0), ("2020-12-06", 99.0, 99.0, 9.9)])
    now = int(datetime(2020, 12, 8, 12, tzinfo=settings.zone).timestamp())
    out = past.trends(settings, "30d", now=now)
    by_day = {d["day"]: d for d in out["days"]}
    assert by_day["2020-12-03"]["source"] == "area" and by_day["2020-12-03"]["high"] == 50.0
    assert by_day["2020-12-04"]["high"] is None  # no area row: a dash, not a fill
    assert by_day["2020-12-06"]["source"] == "station"
    assert by_day["2020-12-06"]["high"] is None  # area value never leaks into station days


def test_calendar_and_rain_by_year_aggregation() -> None:
    settings = config.get_settings()
    d, rows = date(2024, 1, 1), []
    while d <= date(2024, 12, 31):
        rows.append((d.isoformat(), 60.0, 40.0, 0.1))
        d += timedelta(days=1)
    rows.append(("2025-01-01", 61.0, 41.0, 0.5))
    put(PRIMARY, rows)
    now = int(datetime(2025, 6, 1, 12, tzinfo=settings.zone).timestamp())
    cal = past.calendar(settings, now)
    y24 = next(y for y in cal["years"] if y["year"] == 2024)
    assert y24["high"][0] == 60.0 and len(y24["high"]) == 366
    rain = {y["year"]: y for y in past.rain_years(settings, now)["years"]}
    assert rain[2024]["total"] == pytest.approx(36.6) and rain[2024]["complete"] is True
    assert rain[2025]["complete"] is False  # this year is never ranked
    assert rain[2025]["total"] == 0.5


def test_past_page_and_api_routes() -> None:
    put(PRIMARY, [("2020-12-01", 50.0, 30.0, 0.0)])
    with TestClient(create_app()) as client:
        page = client.get("/past")
        assert page.status_code == 200 and 'class="tab"' in page.text
        assert "frame-ancestors" in page.headers["content-security-policy"]
        for path in (
            "header",
            "context",
            "day?date=2020-12-01",
            "records",
            "trends?range=30d",
            "calendar",
            "rain-years",
            "normals?month=12&day=1",
            "station",
        ):
            r = client.get(f"/api/v1/past/{path}")
            assert r.status_code == 200, path
        assert client.get("/api/v1/past/day?date=nonsense").status_code in (400, 422)


def test_station_figures_come_from_station_readings_only() -> None:
    settings = config.get_settings()
    put(PRIMARY, [("2020-12-06", 70.0, 10.0, 2.0)])
    start = int(datetime(2020, 12, 6, 0, 5, tzinfo=settings.zone).timestamp())
    with write_conn() as conn:
        for i in range(0, 24 * 60, 5):
            temp = 40.0 + (8.0 if 12 * 60 <= i < 15 * 60 else 0.0)
            store_reading(conn, payload(temp=temp, gust=3.0), start + i * 60, settings)
    now = start + 30 * 3600
    with write_conn() as conn:
        archive.build_archive(conn, settings, now)
    rec = past.records(settings, now)
    assert rec["station"]["high"]["value"] == 48.0 and rec["area"]["high"]["value"] == 70.0
    day = past.day_view(settings, date(2020, 12, 6), now)
    assert day["station"]["high"] == 48.0 and day["area_day"]["tmax"] == 70.0
    week = past.trends(settings, "7d", now=now)
    assert week["table_day"] == "2020-12-06" and week["table"]
    st = past.station_view(settings, now)
    assert st["days"] and st["sensors"]
    # the station starts with its first outdoor readings (6 Dec), not the configured 4 Dec;
    # 5 Dec is an area day
    assert past.trends(settings, "7d", now=now)["since"] == "2020-12-06"
    assert past.day_view(settings, date(2020, 12, 5), now)["before_station"] is True
    with read_conn() as conn:
        assert past.header(conn, settings, now)["station"]["since"] == "2020-12-06"


def test_sensor_list_and_a_zero_volt_glitch() -> None:
    settings = config.get_settings()
    now = int(datetime(2020, 12, 14, 12, tzinfo=settings.zone).timestamp())
    rows = [
        {"out_temp": 40.0, "wh90_voltage": 3.2, "bucket_rain_total": 0.3, "bucket_voltage": 1.6,
         "bucket_battery": 5, "lightning_battery": 4},
        {"out_temp": 40.0, "wh90_voltage": 0.0},  # a glitch: kept, but not a battery reading
        {"out_temp": 40.0, "wh90_voltage": 3.28},
    ]  # fmt: skip
    with write_conn() as conn:
        for i, checked in enumerate(rows):
            conn.execute(
                raw_reading.insert().values(
                    ts=now - 600 + i * 60, payload="{}", flags="{}", checked=json.dumps(checked)
                )
            )
    st = {s["name"]: s for s in past.station_view(settings, now)["sensors"]}
    ws90 = st["Outdoor array (WS90)"]["volts"][0]
    assert (ws90["min"], ws90["max"], ws90["now"]) == (3.2, 3.28, 3.28)
    bucket, strikes = st["Rain bucket (WH40)"], st["Lightning (WH57)"]
    assert bucket["heard"] == now - 600 and bucket["volts"][0]["now"] == 1.6
    assert bucket["code"] == "5" and strikes["code"] == "4" and strikes["heard"] == now - 600
    with read_conn() as conn:
        assert conn.execute(select(func.count()).select_from(raw_reading)).scalar() == 3
