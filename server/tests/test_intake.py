"""Taking data in when things go wrong: a database that cannot be written, a loop that ends."""

import asyncio
import json
import sqlite3
import time
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from almanac import cli, collector, config, db, forecast, nws, pollen
from almanac.app import create_app
from almanac.archive import build_archive
from almanac.db import read_conn, write_conn
from almanac.models import archive, daily_summary, forecast_fetch, night_score, raw_reading
from almanac.page import page_data
from almanac.predict import score_nights
from almanac.store import store_reading

from .conftest import FIXTURES, payload


@pytest.fixture
def unlock(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[], Any]]:
    """Another program holds the database's write lock until the returned function is called."""
    monkeypatch.setattr(db, "BUSY_TIMEOUT_SECONDS", 0)
    monkeypatch.setattr(collector, "saving", collector.Saving())
    db.get_engine().dispose()
    db.set_engine(None)
    with read_conn():  # as in the running app: the database is already in WAL mode
        pass
    other = sqlite3.connect(config.get_settings().data_dir / "almanac.db", isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    yield lambda: other.execute("ROLLBACK")
    other.close()


def _count(table: Any) -> int:
    with read_conn() as conn:
        return int(conn.execute(select(func.count()).select_from(table)).scalar() or 0)


def _outlives_the_lock(loop: Any, unlock: Callable[[], Any], table: Any) -> None:
    async def go() -> None:
        task = asyncio.create_task(loop)
        await asyncio.sleep(0.5)
        assert not task.done(), "the loop ended"
        assert _count(table) == 0
        unlock()
        for _ in range(80):
            await asyncio.sleep(0.05)
            if _count(table):
                break
        task.cancel()

    asyncio.run(go())
    assert _count(table) > 0


def test_the_station_loop_outlives_a_locked_database(
    unlock: Callable[[], Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def livedata(_client: httpx.AsyncClient, _url: str) -> dict[str, Any]:
        return payload()

    monkeypatch.setattr(collector, "fetch_livedata", livedata)
    s = config.get_settings().model_copy(update={"poll_interval": 1})
    _outlives_the_lock(collector.run_forever(s), unlock, raw_reading)


@pytest.mark.parametrize("answer", ["good", "bad"])
def test_the_pollen_loop_outlives_a_locked_database(
    answer: str, unlock: Callable[[], Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    page = (FIXTURES / "kleenex_pollen_us.html").read_text(encoding="utf-8")
    text = page if answer == "good" else "<html></html>"
    real = httpx.AsyncClient
    mock = httpx.MockTransport(lambda _r: httpx.Response(200, text=text))
    monkeypatch.setattr(pollen.httpx, "AsyncClient", lambda **_k: real(transport=mock))
    monkeypatch.setattr(pollen, "RETRY_AFTER", 0.05)
    monkeypatch.setenv("ALMANAC_POLLEN_PLACE", "00000")
    config.get_settings.cache_clear()
    _outlives_the_lock(pollen.run_forever(config.get_settings()), unlock, forecast_fetch)


def test_healthz_fails_for_an_ended_loop_but_not_for_a_silent_station_or_a_full_disk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ALMANAC_GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("ALMANAC_COLLECTOR", "on")
    monkeypatch.setenv("ALMANAC_AREA_REFRESH", "off")
    monkeypatch.setattr(collector, "saving", collector.Saving())
    config.get_settings.cache_clear()

    async def silent(_client: httpx.AsyncClient, _url: str) -> dict[str, Any]:
        raise httpx.ConnectTimeout("no answer")

    monkeypatch.setattr(collector, "fetch_livedata", silent)
    with TestClient(create_app()) as client:
        real = time.time
        with monkeypatch.context() as later:
            later.setattr(time, "time", lambda: real() + 86400)  # a day without the station
            health = client.get("/api/v1/healthz")
        assert health.status_code == 200 and health.json()["status"] == "stale"
        assert health.json()["loops"] == {"station": "running"}
        assert health.json()["saving"] == "ok"
        monkeypatch.setattr(
            collector, "saving", collector.Saving(1_607_697_600, "OperationalError")
        )
        health = client.get("/api/v1/healthz")
        assert health.status_code == 200 and health.json()["saving"] == "failing"

    async def ends(_settings: config.Settings) -> None:
        raise RuntimeError("gone")

    monkeypatch.setattr(collector, "run_forever", ends)
    with TestClient(create_app()) as client:
        health = client.get("/api/v1/healthz")
        assert health.status_code == 503 and health.json()["status"] == "loop_ended"
        assert health.json()["loops"] == {"station": "ended"}


# ---- the Weather Service's answers ----------------------------------------------------------

NOW = 1_607_697_600


def _home(monkeypatch: pytest.MonkeyPatch) -> config.Settings:
    monkeypatch.setenv("ALMANAC_LATITUDE", "40.0")
    monkeypatch.setenv("ALMANAC_LONGITUDE", "-90.0")
    config.get_settings.cache_clear()
    return config.get_settings()


def _forecast(**changed: Any) -> dict[str, Any]:
    period = {
        "startTime": "2020-12-11T10:00:00-06:00",
        "endTime": "2020-12-11T11:00:00-06:00",
        "temperature": 46,
        "temperatureUnit": "F",
        "windSpeed": "5 to 10 mph",
        "dewpoint": {"unitCode": "wmoUnit:degC", "value": 0},
        **changed,
    }
    return {"properties": {"periods": [period]}}


def _tornado() -> dict[str, Any]:
    return {"id": "t1", "event": "Tornado Warning", "severity": "Extreme", "status": "Actual",
            "references": [], "headline": "Take cover", "description": "", "instruction": "",
            "area": "Here", "onset": NOW - 60, "ends": NOW + 3600}  # fmt: skip


@pytest.mark.parametrize(
    ("temperature", "wind", "expected"),
    [
        ({"unitCode": "wmoUnit:degF", "value": 46}, "10 mph", (46, 10)),
        ({"unitCode": "wmoUnit:degC", "value": 10}, None, (50, None)),
        (46, {"unitCode": "wmoUnit:km_h-1", "value": 16.09}, (46, 10)),
        (46, {"unitCode": "wmoUnit:km_h-1", "minValue": 8.05, "maxValue": 24.14}, (46, 10)),
        (46, {"unitCode": "wmoUnit:mi_h-1", "value": 10}, (46, 10)),
    ],
)
def test_both_forecast_shapes_are_read(temperature: Any, wind: Any, expected: Any) -> None:
    body = _forecast(temperature=temperature, windSpeed=wind)
    period = nws.parse_forecast(body)["periods"][0]
    assert (period["temp"], period["wind"]) == expected and period["dewpoint"] == 32


def test_a_forecast_without_number_temperatures_is_refused_and_a_stored_one_is_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = _home(monkeypatch)
    bad = [None, "46", float("nan"), {"value": None}, {"unitCode": "wmoUnit:K", "value": 280}]
    for temperature in bad:
        with pytest.raises(ValueError):
            nws.parse_forecast(_forecast(temperature=temperature))

    good = nws.parse_forecast(_forecast())
    old = json.loads(json.dumps(good))  # as an earlier release stored the new shape
    old["periods"][0]["temp"] = {"unitCode": "wmoUnit:degF", "value": 46}
    for kind in ("hourly", "daily"):
        forecast.save(kind, "u", NOW - 3600, 200, json.dumps(good), True)
        forecast.save(kind, "u", NOW - 60, 200, json.dumps(old), True)
    forecast.save("alerts", "u", NOW - 60, 200, json.dumps([_tornado()]), True)
    page = page_data(s, NOW)
    assert page["forecast"]["state"]["last_ok_ts"] == NOW - 3600
    assert [a["event"] for a in page["alerts"]["active"]] == ["Tornado Warning"]


def _feature(event: str, **more: Any) -> dict[str, Any]:
    return {"properties": {"id": event, "event": event, "status": "Actual",
                           "ends": "2099-01-01T00:00:00-06:00", **more}}  # fmt: skip


def _check_alerts(s: config.Settings, answer: Any) -> list[str]:
    """One alert check with this answer, then the alerts the page shows."""

    async def go() -> None:
        mock = httpx.MockTransport(lambda _r: httpx.Response(200, json=answer))
        async with httpx.AsyncClient(transport=mock) as client:
            await forecast.alert_cycle(client, s)

    asyncio.run(go())
    return [a["event"] for a in page_data(s, int(time.time()) + 1)["alerts"]["active"]]


def test_an_odd_alert_answer_keeps_the_warning_already_known(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = _home(monkeypatch)
    tornado = _feature("Tornado Warning")
    assert _check_alerts(s, {"features": [tornado]}) == ["Tornado Warning"]
    unreadable = _feature("Flood Watch", onset="soon")
    for odd in ({}, {"features": None}, {"title": "Oops", "status": 503},
                {"features": [unreadable, None]}):  # fmt: skip
        assert _check_alerts(s, odd) == ["Tornado Warning"]
    # one unreadable alert does not hide a new one sent with it
    new = _check_alerts(s, {"features": [tornado, unreadable, _feature("Flash Flood Warning")]})
    assert sorted(new) == ["Flash Flood Warning", "Tornado Warning"]
    assert _check_alerts(s, {"features": []}) == []  # a real "no alerts" still clears it


def test_tests_and_cancels_are_not_shown_as_warnings(monkeypatch: pytest.MonkeyPatch) -> None:
    s = _home(monkeypatch)
    drill = _feature("Tornado Warning", status="Test")
    cancel = _feature("Flood Warning", messageType="Cancel")
    real = _feature("Wind Advisory", messageType="Update")
    assert _check_alerts(s, {"features": [drill, cancel, real]}) == ["Wind Advisory"]
    assert _check_alerts(s, {"features": [drill, cancel]}) == []


def test_alerts_are_checked_first_and_on_time_when_everything_else_hangs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = _home(monkeypatch).model_copy(update={"alert_interval": 1})
    asked: list[str] = []
    third = asyncio.Event()

    async def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        if request.url.path == "/alerts/active":
            if asked.count("/alerts/active") == 3:
                third.set()
            return httpx.Response(200, json={"features": []})
        await asyncio.sleep(3600)
        return httpx.Response(200)

    real = httpx.AsyncClient
    monkeypatch.setattr(
        forecast.httpx, "AsyncClient", lambda **_k: real(transport=httpx.MockTransport(answer))
    )
    monkeypatch.setattr(forecast, "FETCH_CAP", 0.3)
    monkeypatch.setattr(forecast, "FORECAST_CAP", 0.5)

    async def go() -> None:
        task = asyncio.create_task(forecast.run_forever(s))
        try:
            await asyncio.wait_for(third.wait(), 30)  # never comes if a hanging service blocks
        finally:
            task.cancel()

    asyncio.run(go())
    # first the alerts; the address lookup hangs and is given up on, and the alerts come round again
    assert asked[:2] == ["/alerts/active", "/points/40.00,-90.00"]


def test_a_moved_forecast_address_is_asked_for_again_once_a_cycle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = _home(monkeypatch)
    where: str | None = "OLD"  # the grid the point lookup gives, and the only one that answers
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        asked.append(path)
        if path.startswith("/points/"):
            grid = where and f"https://api.weather.gov/gridpoints/{where}/1,1"
            return httpx.Response(200, json={"properties": {
                "forecast": grid and f"{grid}/forecast",
                "forecastHourly": grid and f"{grid}/forecast/hourly",
                "forecastGridData": grid}})  # fmt: skip
        if path.startswith("/gridpoints/") and f"/{where}/" not in path:
            return httpx.Response(404, json={"title": "Not Found"})
        return httpx.Response(200, json=_forecast())

    def cycle() -> list[str]:
        async def go() -> None:
            async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
                await forecast.forecast_cycle(client, s)

        asked.clear()
        asyncio.run(go())
        return [p for p in asked if "point" in p]

    cycle()
    where = "NEW"
    assert cycle() == [
        "/gridpoints/OLD/1,1/forecast/hourly",  # 404
        "/points/40.00,-90.00",
        "/gridpoints/NEW/1,1/forecast/hourly",
        "/gridpoints/NEW/1,1/forecast",
        "/gridpoints/NEW/1,1",
    ]
    assert "/points/40.00,-90.00" not in cycle()  # settled again
    where = None  # gone, and the lookup gives empty addresses: refused, one question a cycle
    for _ in range(2):
        assert cycle().count("/points/40.00,-90.00") == 1


# ---- false readings -------------------------------------------------------------------------


def _gusts(winds: list[tuple[float, float]], step: int = 60) -> list[float | None]:
    """Store (wind, gust) readings ``step`` seconds apart; the gusts kept in the end."""
    s = config.get_settings()
    with write_conn() as conn:
        conn.execute(raw_reading.delete())
        for i, (wind, gust) in enumerate(winds):
            store_reading(conn, payload(wind=wind, gust=gust), NOW + step * i, s)
        rows = conn.execute(select(raw_reading.c.checked).order_by(raw_reading.c.ts)).scalars()
        return [json.loads(c)["wind_gust"] for c in rows]


def test_a_lone_gust_is_taken_out_and_storm_gusts_stay() -> None:
    assert _gusts([(3, 5), (4, 140), (3, 6)]) == [5, None, 6]
    assert _gusts([(3, 5), (120, 140), (3, 6)]) == [5, None, 6]  # the average is false as well
    real = [
        [(3, 6), (22, 58), (15, 31), (10, 20)],  # a gust front out of calm air
        [(5, 9), (20, 62), (4, 8)],  # one minute only, but the wind itself was up
        [(3, 6), (8, 45), (3, 6)],  # a dust devil: under the limit
        [(3, 5), (4, 140)],  # nothing after it yet
    ]
    for storm in real:
        assert _gusts([(float(a), float(b)) for a, b in storm]) == [b for _, b in storm]
    assert _gusts([(3, 5), (4, 60), (3, 6)], step=600) == [5, 60, 6]  # too far apart to judge


def _everything() -> list[Any]:
    with read_conn() as conn:
        rows: list[Any] = []
        for table in (raw_reading, archive, daily_summary, night_score):
            for r in conn.execute(select(table)).mappings():
                rows.append({k: v for k, v in r.items() if k != "scored_ts"})
    return rows


def test_false_readings_can_be_blanked_and_put_back(capsys: pytest.CaptureFixture[str]) -> None:
    s = config.get_settings()
    start = NOW - NOW % 86400 + 86400 + 3 * 3600  # 9 pm in Chicago, inside the night
    false = range(60, 69)
    with write_conn() as conn:
        conn.execute(night_score.insert().values(
            evening="2020-12-11", window_start=start - 7200, window_end=start + 11 * 3600,
            predicted_ts=start - 18000, forecast_hours=13, calm_clear=0))  # fmt: skip
        for i in range(120):
            temp = 15.0 if i in false else 50.0 + i % 2 / 10
            reading = payload(temp=temp, wind=5, gust=8, counter=0.01 * i)
            store_reading(conn, reading, start + 60 * i, s.model_copy(
                update={"qc_limits": {"out_temp": {"spike_per_min": 999}}}))  # fmt: skip
        build_archive(conn, s, start + 9000)
        score_nights(conn, start + 12 * 3600, s.poll_interval)
    as_it_was = _everything()

    def low() -> tuple[Any, ...]:
        with read_conn() as conn:
            day = select(func.min(daily_summary.c.min)).where(daily_summary.c.obs == "out_temp")
            five = select(func.min(archive.c.out_temp))
            night = select(night_score.c.actual_low)
            return tuple(conn.execute(q).scalar() for q in (day, five, night))

    assert low()[0] == 15 and low()[1] < 20 and low()[2] == 15
    first, last = ("2020-12-11T22:00", "2020-12-11T22:08")
    command = ["readings", "blank", "--from", first, "--to", last, "--values", "out_temp"]
    assert cli.main(command) == 0
    out = capsys.readouterr().out
    assert "9 readings to blank" in out and "NOTHING CHANGED YET" in out
    assert "2020-12-11 out_temp lowest: 15.0 -> 50.0" in out
    assert "night of 2020-12-11 measured low: 15.0 -> 50.0" in out
    assert _everything() == as_it_was  # only shown

    assert cli.main([*command, "--yes"]) == 0
    assert low() == (50, pytest.approx(50.05, abs=0.06), 50)
    with read_conn() as conn:
        rain = select(daily_summary.c.sum).where(daily_summary.c.obs == "rain")
        assert conn.execute(rain).scalar() == pytest.approx(1.19)  # the rest of them stays
    blanking = capsys.readouterr().out.split("readings undo ")[1].split()[0]
    assert cli.main(["readings", "undo", blanking, "--yes"]) == 0
    assert _everything() == as_it_was


def test_rain_that_arrives_after_a_gap_is_counted_and_marked() -> None:
    s = config.get_settings()
    gap = 20 * 3600
    #        counter, at: a short pause of 5 minutes is not a gap; 20 hours are
    polls = [(1.0, 0), (1.1, 60), (1.2, 360), (2.7, 360 + gap), (2.8, 420 + gap)]
    with write_conn() as conn:
        stored = [store_reading(conn, payload(counter=c), NOW + t, s).values for c, t in polls]
        build_archive(conn, s, NOW + gap + 3600)
    assert [v["rain"] for v in stored] == [None, 0.1, 0.1, 1.5, 0.1]
    assert [v.get("rain_catchup") for v in stored] == [None, None, None, 1.5, None]

    back = datetime.fromtimestamp(NOW + 360 + gap, s.zone)
    days = TestClient(create_app()).get(
        f"/api/v1/daily?from={back.date() - timedelta(days=1)}&to={back.date()}"
    ).json()["days"]  # fmt: skip
    assert "rain_catchup" not in days[0]["obs"]
    after = days[1]["obs"]
    assert after["rain"]["sum"] == 1.6 and after["rain_catchup"]["sum"] == 1.5
    assert after["rain_catchup"]["max_time"] == back.isoformat()
