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


def test_rain_check_picks_rainy_days_and_sums_the_difference() -> None:
    days = {f"2020-12-{d:02d}": (0.20, 0.25) for d in range(1, 8)}
    days["2020-12-08"] = (0.05, 0.09)  # under 0.10 on both gauges: left out
    days["2020-12-09"] = (0.12, 0.0)  # either gauge counts; no bucket rain gives no percentage
    rows = past.rain_check_rows(days)
    assert [r["day"] for r in rows][:2] == ["2020-12-09", "2020-12-07"]  # newest first
    assert len(rows) == 8 and rows[0]["pct"] is None
    assert rows[1]["diff"] == -0.05 and rows[1]["pct"] == -20
    few = past.rain_check_summary(rows[:4])
    assert few == {"days": 4, "pct": None, "matches": False}  # too few days for an average
    # (1.52 - 1.75) / 1.75 = -13.1 %
    assert past.rain_check_summary(rows) == {"days": 8, "pct": -13, "matches": False}
    near = past.rain_check_rows({f"2020-10-{d:02d}": (1.01, 1.0) for d in range(1, 32)})
    assert len(near) == 30 and near[-1]["day"] == "2020-10-02"  # the last 30 only
    assert past.rain_check_summary(near)["matches"] is True  # within 2 %


def test_rain_check_leaves_out_days_a_gauge_was_silent_in_the_rain() -> None:
    settings = config.get_settings()
    zone = settings.zone
    day1 = int(datetime(2020, 12, 13, 0, 0, tzinfo=zone).timestamp())
    rows = [
        (day1 + 3600, 0.30, None),  # before the bucket's first reading: not counted
        (day1 + 7200, 0.10, 0.12),
        (day1 + 86400 + 3600, 0.08, 0.10),
        (day1 + 86400 + 3900, 0.01, None),  # silent for 5 minutes only: made up at once
        (day1 + 86400 + 4200, 0.0, 0.01),
        (day1 + 86400 + 23 * 3600 + 3300, 0.01, 0.02),  # 23:55 local: still 14 Dec
        (day1 + 2 * 86400 + 3600, 0.20, 0.22),
        (day1 + 2 * 86400 + 84000, 0.30, None),  # silent in the rain from 11:20 pm
        (day1 + 3 * 86400 + 3600, 0.0, None),
        (day1 + 3 * 86400 + 7200, 0.0, 0.33),  # back on 16 Dec, with the rain of 15 Dec
    ]
    with write_conn() as conn:
        assert past.rain_check(conn, zone, day1)["since"] is None
        for ts, p, b in rows:
            conn.execute(
                past.archive.insert().values(
                    ts=ts,
                    interval_s=300,
                    source="station",
                    readings=5,
                    coverage_s=300.0,
                    rain=p,
                    bucket_rain=b,
                )
            )
    with read_conn() as conn:
        rc = past.rain_check(conn, zone, day1 + 4 * 86400)
    assert rc["since"] == "2020-12-13"
    assert [(r["day"], r["piezo"], r["bucket"]) for r in rc["rows"]] == [
        ("2020-12-14", 0.10, 0.13),
        ("2020-12-13", 0.10, 0.12),
    ]
    assert rc["left_out"] == ["2020-12-16", "2020-12-15"]
    assert rc["summary"]["days"] == 2 and rc["summary"]["pct"] is None


def _station_month(settings: config.Settings) -> None:
    """Readings from 5 Dec 2020 to noon on 2 Jan 2021, one every 2 hours."""
    first = datetime(2020, 12, 5, 12, tzinfo=settings.zone)
    with write_conn() as conn:
        for i in range(28 * 12 + 1):
            ts = int(first.timestamp()) + i * 7200
            store_reading(conn, payload(temp=45.0 + i % 3), ts, settings)  # changing: never "stuck"
        archive.build_archive(conn, settings, int(first.timestamp()) + 29 * 86400)


def test_december_stays_on_the_past_pages_in_january() -> None:
    settings = config.get_settings()
    put(PRIMARY, [(f"2020-{m:02d}-10", 80.0, 40.0, 0.0) for m in range(1, 12)])
    _station_month(settings)
    now = int(datetime(2021, 1, 2, 12, 30, tzinfo=settings.zone).timestamp())
    st = past.calendar(settings, now)["station"]
    drawn = {y["year"]: sum(v is not None for v in y["high"]) for y in st["years"]}
    assert drawn == {2020: 27, 2021: 2} and sum(drawn.values()) == st["days"]
    assert st["year"] == 2021 and st["high"] == st["years"][-1]["high"]
    # the start line is drawn only on the start day itself
    assert past.trends(settings, "ytd", now=now)["station_starts"] is None
    assert past.trends(settings, "30d", now=now)["station_starts"] == "2020-12-05"
    gdd = past.normals_view(settings, now=now)["seasons"]["gdd"]
    assert gdd["area_until"] is None and gdd["area"] == 0
    dec = int(datetime(2020, 12, 20, 12, tzinfo=settings.zone).timestamp())
    assert past.normals_view(settings, now=dec)["seasons"]["gdd"]["area_until"] == "2020-12-04"


def test_every_past_tab_works_on_29_february() -> None:
    settings = config.get_settings()
    put(PRIMARY, [("2023-02-28", 50.0, 30.0, 0.0), ("2024-02-29", 60.0, 40.0, 0.2)])
    now = int(datetime(2028, 2, 29, 12, tzinfo=settings.zone).timestamp())
    five = past.trends(settings, "5y", now=now)
    assert five["start"] == "2023-02-28" and five["days"][-1]["day"] == "2028-02-29"
    for rng in ("24h", "7d", "30d", "ytd"):
        past.trends(settings, rng, now=now)
    past.records(settings, now)
    past.calendar(settings, now)
    past.rain_years(settings, now)
    past.normals_view(settings, now=now)
    past.station_view(settings, now)
    past.context(settings, now)
    assert past.day_view(settings, date(2028, 2, 29), now)["date"] == "2028-02-29"


def test_one_cold_night_is_one_frost_night() -> None:
    settings = config.get_settings()
    zone = settings.zone
    start = int(datetime(2020, 12, 6, 12, 5, tzinfo=zone).timestamp())
    with write_conn() as conn:
        for i in range(0, 72 * 60, 10):  # 31 °F from 10 pm to 6 am, two nights of the three
            hour = (12 + i // 60) % 24
            cold = (hour >= 22 or hour < 6) and i < 48 * 60
            temp = 31.0 if cold else 45.0
            store_reading(conn, payload(temp=temp + i % 3 / 10), start + i * 60, settings)
        archive.build_archive(conn, settings, start + 73 * 3600)
    sea = past.normals_view(settings, now=start + 73 * 3600)["seasons"]["frost"]
    assert sea["station"] == 2  # by day it was 3


def test_old_sky_cover_is_not_used(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = config.get_settings()
    now = int(datetime(2020, 12, 20, 12, tzinfo=settings.zone).timestamp())
    grid_ts = now - settings.forecast_unavailable_after
    hourly = (now, {"periods": []})
    monkeypatch.setattr(
        past.forecast,
        "latest",
        lambda _c, kind: hourly if kind == "hourly" else (grid_ts, {"sky": {"1": 5.0}}),
    )
    seen: list[Any] = []
    monkeypatch.setattr(past.predict, "predict_night", lambda _e, _p, sky, *_: seen.append(sky))
    past.context(settings, now)
    past.context(settings, now + 1)
    assert seen == [{"1": 5.0}] * 3 + [{}] * 3


def test_part_days_are_marked_and_catch_up_rain_makes_no_record() -> None:
    settings = config.get_settings()
    start = int(datetime(2020, 12, 6, 0, 5, tzinfo=settings.zone).timestamp())
    with write_conn() as conn:
        for i in range(0, 72 * 60, 2):  # 6 Dec whole; 7 Dec read until 7 am only; 8 Dec whole
            if 31 * 60 <= i < 48 * 60:
                continue
            rain = 0.4 if i >= 12 * 60 else 0.0
            rain += 1.5 if i >= 48 * 60 else 0.0  # fell on the 7th, unseen
            warm = 20.0 if 24 * 60 <= i < 48 * 60 else 0.0
            reading = payload(temp=40.0 + warm + i % 5, counter=rain)
            store_reading(conn, reading, start + i * 60, settings)
        now = start + 73 * 3600
        archive.build_archive(conn, settings, now)
        blank = dict.fromkeys(c.name for c in past.daily_summary.columns)
        conn.execute(  # as archive.rebuild_daily writes it for a marked reading
            past.daily_summary.insert()
            .prefix_with("OR REPLACE")
            .values(
                **{**blank, "day": "2020-12-08", "obs": "rain_catchup", "source": "station"}
                | {"sum": 1.5, "count": 1}
            )
        )
    rec = past.records(settings, now)["station"]
    assert rec["high"]["day"] == "2020-12-07" and rec["high"]["part_day"] is True
    assert rec["low"]["part_day"] is False
    assert (rec["wettest"]["day"], rec["wettest"]["value"]) == ("2020-12-06", 0.4)
    with write_conn() as conn:  # all rain so far came after a gap: no wettest day, not "0.00 in"
        rain = past.daily_summary.c.obs == "rain"
        conn.execute(past.daily_summary.update().where(rain).values(sum=0.0))
    assert past.records(settings, now)["station"]["wettest"] is None
    assert past.day_view(settings, date(2020, 12, 8), now)["station"]["rain_catchup"] == 1.5
    for part in (
        past.trends(settings, "30d", now=now)["part_days"],
        past.calendar(settings, now)["station"]["part_days"],
    ):
        assert [p["day"] for p in part] == ["2020-12-07"] and 0.28 < part[0]["coverage"] < 0.31
