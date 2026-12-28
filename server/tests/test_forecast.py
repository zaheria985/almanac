"""The forecast step: blankets, the night window, the yard correction and scorecard, frost risk,
Weather Service parsing, alert expiry, stale forecasts, the moon and the ticker."""

import asyncio
import json
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest

from almanac import config, forecast, moon, notice, nws, predict
from almanac.db import read_conn, set_state, write_conn
from almanac.models import collector_state, forecast_fetch, night_score, raw_reading
from almanac.page import page_data

from .conftest import FIXTURES

CHICAGO = ZoneInfo("America/Chicago")


def local(*args: int) -> int:
    return int(datetime(*args, tzinfo=CHICAGO).timestamp())  # type: ignore[misc]


def hour(
    start: int, temp: float, wind: float = 2.0, rh: float = 80, pop: int = 0
) -> dict[str, Any]:
    return {"start": start, "end": start + 3600, "temp": temp, "wind": wind, "rh": rh,
            "pop": pop, "day": False, "short": "Clear", "dewpoint": temp - 5}  # fmt: skip


def settings() -> config.Settings:
    config.get_settings.cache_clear()
    return config.get_settings()


def test_blankets_use_the_lower_of_low_and_feels_like() -> None:
    s = settings()

    def wear(low: float | None, feels: float | None) -> list[str]:
        return [g["garment"] for g in predict.blankets(low, feels, s)["groups"]]

    assert wear(40.0, 40.0) == ["no blankets", "no blankets"]  # 35 is not below 35
    assert wear(40.0, 34.9) == ["200 g", "sheet"]  # feels-like decides when lower
    assert wear(20.0, 25.0) == ["200 g", "sheet"]  # 20 is not below 20
    assert wear(19.9, 30.0) == ["300 g", "200 g"]
    assert predict.blankets(None, None, s)["groups"] == []
    assert [g["horses"] for g in predict.blankets(30, 30, s)["groups"]] == [
        "Pony A, Pony B",
        "Pony C",
    ]


def test_night_window_edges_and_a_daylight_saving_night() -> None:
    s = settings()
    start, end = predict.night_window(date(2020, 12, 13), s)
    assert (start, end) == (local(2020, 12, 13, 19), local(2020, 12, 14, 8))
    assert predict.in_window(local(2020, 12, 13, 19), (start, end))  # 7 pm counts
    assert not predict.in_window(local(2020, 12, 14, 8), (start, end))  # 8 am does not
    assert not predict.in_window(local(2020, 12, 13, 18), (start, end))
    # 31 Oct 2020 to 1 Nov: clocks go back at 2 am, so the night is 14 hours by the clock
    start, end = predict.night_window(date(2020, 10, 31), s)
    assert end - start == 14 * 3600
    assert predict.current_night(local(2020, 12, 14, 7, 59), s) == date(2020, 12, 13)
    assert predict.current_night(local(2020, 12, 14, 8, 0), s) == date(2020, 12, 14)


def test_yard_low_offset_feels_like_and_scorecard_row() -> None:
    s = settings()
    evening = date(2020, 12, 13)
    w0, w1 = predict.night_window(evening, s)
    hours = [hour(local(2020, 12, 13, 17) + k * 3600, 40 - k) for k in range(17)]  # 5 pm-9 am
    hours[-1]["temp"] = 10  # 9 am: outside the window, must not count
    sky = {str(h["start"]): 10.0 for h in hours}
    now = local(2020, 12, 13, 16)
    p = predict.predict_night(evening, hours, sky, [], s, now)
    # nothing learned yet: the area forecast low is used as it is
    assert p is not None and p["calm_clear"] and p["offset"] == 0.0
    assert p["offset_basis"] == predict.UNADJUSTED and p["low_is_area"]
    assert p["area_low"] == 40 - 14  # 7 am is the last hour inside the window
    assert p["yard_low"] == 26 and p["frost"] == "hard_freeze" and p["blanket_basis"] == 26
    assert p["coldest_feels"] == p["yard_low"]  # 2 mph: no wind chill
    cloudy = predict.predict_night(evening, hours, {}, [], s, now)
    assert cloudy is not None and cloudy["offset"] == 0.0 and cloudy["yard_low"] == 26
    # learned: 30 scored calm clear nights 4° below their area low -> 4 taken off; the miss
    # comes from area low minus measured low only, so the 0 used meanwhile does not feed back
    hist = [{"area_low": 30.0, "actual_low": 26.0, "calm_clear": 1, "offset": 0.0}] * 30
    learned = predict.predict_night(evening, hours, sky, hist, s, now)
    assert learned is not None and learned["offset"] == 4.0 and learned["yard_low"] == 22
    assert learned["offset_basis"] == "middle of 30 similar nights"
    assert not learned["low_is_area"]
    unlearned = predict.predict_night(evening, hours, {}, hist, s, now)  # no similar nights yet
    assert unlearned is not None and unlearned["offset"] == 0.0
    # nights ahead say one by one whether their low carries a learned correction: the calm
    # clear kind has learned, the cloudy kind has not
    two = [hour(local(2020, 12, 13, 17) + k * 3600, 40) for k in range(40)]
    clear = {str(h["start"]): 10.0 for h in two if h["start"] < local(2020, 12, 14, 12)}
    ahead = predict.yard_lows_ahead(evening, two, clear, hist, s, now)
    assert ahead["2020-12-13"] == {"low": 36.0, "adjusted": True}
    assert ahead["2020-12-14"] == {"low": 40.0, "adjusted": False}

    with write_conn() as conn:
        assert predict.record_prediction(conn, p, hours, now)
        assert not predict.record_prediction(conn, p, hours, now + 3600)  # written once
        for k in range(0, w1 - w0, 60):
            t = 30.0 if k != 6 * 3600 else 21.5
            conn.execute(raw_reading.insert().values(
                ts=w0 + k, payload="{}", flags="{}",
                checked=json.dumps({"out_temp": t, "feels_like": t - 1})))  # fmt: skip
        assert predict.score_nights(conn, w1 + 60, 60) == 1
        row = conn.execute(night_score.select()).mappings().one()
    assert row["area_low"] == 26 and row["yard_low"] == 26 and row["actual_low"] == 21.5
    assert row["actual_feels"] == 20.5 and row["coverage"] == 1.0 and row["calm_clear"] == 1


def scored(area: float, actual: float, **kw: Any) -> dict[str, Any]:
    return {"area_low": area, "actual_low": actual, "calm_clear": 0, **kw}


def test_a_lighter_answer_from_the_learned_low_shows_the_area_answer_too() -> None:
    s = settings()
    # 25 nights exact and 7 far too warm: the middle miss is 0, not the average of -4.4
    odd = [scored(30, 30)] * 25 + [scored(30, 50)] * 7
    assert predict.yard_offset(False, odd, s) == (0.0, "middle of 32 similar nights")
    # the yard really runs 5 warmer: 32 by the area forecast is 37 in the yard
    evening = date(2020, 12, 13)
    hours = [hour(local(2020, 12, 13, 19) + k * 3600, 32 if k == 9 else 41) for k in range(13)]
    now = local(2020, 12, 13, 16)
    p = predict.predict_night(evening, hours, {}, [scored(30, 35)] * 32, s, now)
    assert p["yard_low"] == 37.0 and p["area_low"] == 32 and p["correction_lighter"]
    assert [g["garment"] for g in p["blankets_area"]] == ["no blankets", "no blankets"]
    assert p["blankets"] == p["blankets_area_low"] and p["blankets"][0]["garment"] == "200 g"
    assert (p["frost_yard_low"], p["frost"], p["blanket_basis"]) == ("none", "likely", 32)
    warned = predict.yard_warnings(p, {}, None, None, None, {"last_ok_ts": now}, now, s)
    assert [w["text"] for w in warned] == ["Frost likely tonight, area low 32°"]
    # a yard that runs colder only makes the advice heavier: nothing more to show
    p = predict.predict_night(evening, hours, {}, [scored(30, 26)] * 32, s, now)
    assert p["yard_low"] == 28.0 and p["frost"] == "hard_freeze"
    assert p["correction_lighter"] is False and p["blankets_area_low"] is None


def test_old_forecasts_and_nights_with_gaps_are_not_learned_from(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = settings()
    now = local(2020, 12, 13, 16, 5)
    body = json.dumps({"updated": now, "periods": [hour(now // 3600 * 3600 + k * 3600, 34)
                                                   for k in range(20)]})  # fmt: skip
    forecast.save("hourly", "u", now - 13 * 3600, 200, body, True)
    forecast.update_scorecard(s, now)
    with read_conn() as conn:
        assert conn.execute(night_score.select()).first() is None  # over 12 h old: no prediction
    forecast.save("hourly", "u", now, 200, body, True)
    forecast.update_scorecard(s, now)
    with write_conn() as conn:
        row = dict(conn.execute(night_score.select()).mappings().one())
        assert row["evening"] == "2020-12-13" and row["forecast_hours"] == 13
        conn.execute(night_score.update().values(actual_low=30.0, coverage=0.99))
        for day, change in enumerate(
            [{"coverage": 0.99}, {"coverage": 0.842}, {"coverage": 0.99, "forecast_hours": 9}]
        ):  # whole; 2 hours of readings missing; 4 hours of forecast missing
            conn.execute(night_score.insert().values(
                {**row, "evening": f"2020-12-0{day + 6}", "actual_low": 30.0, **change}
            ))  # fmt: skip
        learned = [h["evening"] for h in predict.history(conn, date(2020, 12, 20))]
    assert learned == ["2020-12-06", "2020-12-13"]


def test_a_shown_number_never_contradicts_the_advice_beside_it() -> None:
    s = settings()
    low = [predict.shown(v, s) for v in (36.4, 36.04, 36.0, 28.5, 28.3, 34.9, 41.5)]
    assert low == ["36.4", "36.1", "36", "29", "28.3", "34.9", "42"]
    assert [predict.shown(v, s) for v in (19.96, 20.4, 36.4, 34.6)] == [
        "19.9",
        "20",
        "36.4",
        "34.6",
    ]
    # 25 degrees with 4 mph feels like 19.99...: the under-20 blanket, so never "20"
    evening = date(2020, 12, 13)
    hours = [hour(local(2020, 12, 13, 19) + k * 3600, 25, wind=4) for k in range(13)]
    p = predict.predict_night(evening, hours, {}, [], s, local(2020, 12, 13, 16))
    assert p["blankets"][0]["garment"] == "300 g"
    assert p["coldest_feels"] < 20 and float(p["shown"]["coldest_feels"]) < 20
    # the warning (and so the dashboard notice) says the card's number
    p = {"frost": "likely", "yard_low": 28.5, "in_progress": False}
    warned = predict.yard_warnings(p, {}, None, None, None, {"last_ok_ts": 0}, 0, s)
    assert warned[0]["text"] == "Frost likely tonight, low 29°"


def test_frost_risk_levels() -> None:
    s = settings()
    assert predict.frost_risk(37, True, s) == "none"
    assert predict.frost_risk(36, False, s) == "possible"
    assert predict.frost_risk(36, True, s) == "likely"
    assert predict.frost_risk(32, False, s) == "likely"
    assert predict.frost_risk(28, False, s) == "hard_freeze"
    assert predict.frost_risk(None, True, s) is None


def test_saved_weather_service_answers_parse_and_are_archived(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        name = {"hourly": "nws_hourly", "forecast": "nws_daily", "1,1": "nws_grid",
                "active": "nws_alerts"}[request.url.path.rsplit("/", 1)[-1]]  # fmt: skip
        return httpx.Response(200, text=(FIXTURES / f"{name}.json").read_text())

    async def run() -> list[Any]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
            base = "https://api.weather.gov/gridpoints/XXX/1,1"
            return [
                await forecast.fetch(http, "hourly", base + "/forecast/hourly", nws.parse_forecast),
                await forecast.fetch(http, "daily", base + "/forecast", nws.parse_forecast),
                await forecast.fetch(http, "grid", base, nws.parse_grid),
                await forecast.fetch(
                    http, "alerts", "https://api.weather.gov/alerts/active?point=40.00,-90.00",
                    nws.parse_alerts, dedupe=True,
                ),
            ]  # fmt: skip

    hourly, daily, grid, alerts = asyncio.run(run())
    assert all(r.headers["User-Agent"] == "Almanac weather station app" for r in seen)
    first = hourly["periods"][0]
    assert first["temp"] == 30 and first["pop"] == 40 and first["wind"] == 5.0
    assert (
        first["dewpoint"] == pytest.approx(26.3, abs=0.1) and first["short"] == "Chance Light Rain"
    )
    assert len(daily["periods"]) == 14 and daily["periods"][1]["day"] is True
    assert grid["sky"] and all(0 <= v <= 100 for v in grid["sky"].values())
    assert grid["gust"][str(local(2020, 12, 12, 18))] == pytest.approx(14.9, abs=0.1)
    assert [a["event"] for a in alerts] == ["Wind Advisory", "Frost Advisory"]
    with read_conn() as conn:
        kinds = [r.kind for r in conn.execute(forecast_fetch.select()).all()]
        assert kinds == ["hourly", "daily", "grid", "alerts"]
        stored = forecast.latest(conn, "hourly")
    assert stored is not None and stored[1] == hourly
    assert nws.wind_mph("5 to 10 mph") == 7.5 and nws.wind_mph("") is None


def test_alerts_expire_at_their_end_time() -> None:
    alerts = nws.parse_alerts(json.loads((FIXTURES / "nws_alerts.json").read_text()))
    wind, frost = alerts
    assert wind["ends"] == local(2020, 12, 13, 18)  # "ends" wins over "expires"
    assert frost["ends"] == local(2020, 12, 12, 9)  # no "ends": "expires"
    assert nws.active_alerts(alerts, local(2020, 12, 13, 10)) == [wind]
    assert nws.active_alerts(alerts, local(2020, 12, 13, 18)) == []


def test_old_and_unavailable_forecasts_are_never_shown_as_current(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = local(2020, 12, 13, 15)
    assert forecast.freshness(now - 600, None, now, 7200, 43200)["state"] == "ok"
    assert forecast.freshness(now - 3 * 3600, now - 60, now, 7200, 43200) == {
        "state": "old", "last_ok_ts": now - 3 * 3600, "age_s": 3 * 3600, "failing_since": now - 60,
    }  # fmt: skip
    assert forecast.freshness(None, None, now, 7200, 43200)["state"] == "unavailable"

    monkeypatch.setenv("ALMANAC_LATITUDE", "40.0")
    monkeypatch.setenv("ALMANAC_LONGITUDE", "-90.0")
    s = settings()
    body = json.dumps({"updated": now, "periods": [hour(now + k * 3600, 50) for k in range(30)]})
    fetched = now - 13 * 3600
    with write_conn() as conn:
        conn.execute(forecast_fetch.insert().values(
            ts=fetched, url="u", kind="hourly", status=200, body=body))  # fmt: skip
    page = page_data(s, now)
    assert page["forecast"]["state"]["state"] == "unavailable"
    assert page["forecast"]["hourly"] == [] and page["tonight"]["unknown_reason"] == "no forecast"
    assert page["ticker"]["lines"][0] == "FORECAST UNAVAILABLE SINCE 2 AM"
    later = page_data(s, now + 86400)["ticker"]["lines"][0]  # over a day: with the date
    assert later == "FORECAST UNAVAILABLE SINCE 2 AM DEC 13"


def test_a_station_silent_for_over_a_day_is_named_with_its_date() -> None:
    s, heard = settings(), local(2020, 12, 13, 19, 35)
    for now, words in ((heard + 3600, "since 7:35 PM"), (heard + 90000, "since 7:35 PM Dec 13")):
        got = predict.yard_warnings(None, {}, None, None, None, {"last_ok_ts": heard}, now, s)
        assert [w["text"] for w in got] == [f"Station not heard {words}"]


# ---- a night that is not known ----

W0 = local(2020, 12, 13, 19)  # 7 pm; the night's 13 hours follow


def store(ts: int, temps: dict[int, float], wind: float = 2.0, first: int = 0) -> None:
    """One stored hourly forecast for the night: 44 degrees but for ``temps`` (hour -> °F)."""
    periods = [
        {**hour(W0 + k * 3600, temps.get(k, 44.0), wind=wind), "wind_dir": "SW"}
        for k in range(first, 16)
    ]
    forecast.save("hourly", "u", ts, 200, json.dumps({"updated": ts, "periods": periods}), True)


def measure(start: int, end: int, temp: float) -> None:
    with write_conn() as conn:
        for t in range(start, end, 300):
            conn.execute(raw_reading.insert().values(
                ts=t, payload="{}", flags="{}",
                checked=json.dumps({"out_temp": temp, "feels_like": temp})))  # fmt: skip
        conn.execute(collector_state.delete())
        set_state(conn, "last_poll", {"ok_ts": end - 60})


def test_no_forecast_at_night_is_not_known_never_no_blankets() -> None:
    s = settings()
    now = W0 + 3600
    store(now - 13 * 3600, {9: 25.0})  # 25 degrees at 4 am, in a forecast too old to use
    measure(now - 7200, now, 46.0)
    page = page_data(s, now)
    t = page["tonight"]
    assert t["known"] is False and t["unknown_reason"] == "no forecast"
    assert all(t[k] is None for k in ("blankets", "blankets_area", "frost", "frost_word"))
    assert all(t[k] is None for k in ("yard_low", "area_low", "coldest_feels", "blanket_basis"))
    assert t["known_low"] == 46.0 and t["frost_at_least"] is None
    assert [g["garment"] for g in t["blankets_at_least"]] == [None, None]
    # the station then measures a hard freeze: said as "at least", warned of, and on the notice
    later = now + 5 * 3600
    measure(now, later, 26.0)
    page = page_data(s, later)
    t = page["tonight"]
    assert t["known"] is False and t["frost"] is None and t["blankets"] is None
    assert t["frost_at_least"] == "hard_freeze"
    assert [g["garment"] for g in t["blankets_at_least"]] == ["200 g", "sheet"]
    assert notice.notice_state(page, later, s)["text"] == "Hard freeze this night, low 26° or lower"


def test_known_only_when_every_hour_has_a_reading_or_a_whole_forecast_hour() -> None:
    s = settings()
    evening = date(2020, 12, 13)
    hours = [hour(W0 + k * 3600, 44.0) for k in range(13)]
    readings = [(t, 44.0, 44.0) for t in range(W0, W0 + 6 * 3600, 300)]

    def why(hours: list[dict[str, Any]], now: int = W0 - 3600, seen: Any = ()) -> str | None:
        p = predict.predict_night(evening, hours, {}, [], s, now, seen)
        assert p["known"] is (p["unknown_reason"] is None) is (p["blankets"] is not None)
        reason: str | None = p["unknown_reason"]
        return reason

    assert why(hours) is None
    assert why(hours[:4]) == why(hours[:5] + hours[6:]) == "forecast is missing some hours"
    assert why([{**h, "temp": None} for h in hours]) == "no forecast"
    no_wind = [*hours[:8], {**hours[8], "wind": None}, *hours[9:]]
    assert why(no_wind) == "forecast has no wind"
    assert why([{**h, "temp": 51.0, "wind": None} for h in hours]) is None  # no chill above 50
    # six hours measured, then the forecast from there on; without the readings it has a hole
    assert why(hours[6:], W0 + 6 * 3600, readings) is None
    assert why(hours[6:], W0 + 6 * 3600) == "station readings are missing"
    assert why([], W0 + 6 * 3600, readings) == "no forecast"


def test_a_cold_hour_forecast_while_the_station_was_silent_is_kept() -> None:
    s = settings()
    now = W0 + 8 * 3600 + 600  # 3:10 am; the station stopped at 11 pm, 19 degrees was for 1 am
    store(W0 - 7200, {6: 19.0})
    store(now - 300, {}, first=8)  # the newest forecast starts at 3 am
    measure(W0, W0 + 4 * 3600, 42.0)
    t = page_data(s, now)["tonight"]
    assert t["known"] and t["yard_low"] == 19.0 and t["frost"] == "hard_freeze"
    assert [g["garment"] for g in t["blankets"]] == ["300 g", "200 g"]


def test_old_gust_and_sky_data_are_ignored_while_the_hourly_forecast_is_fresh() -> None:
    s = settings()
    now = W0 - 3 * 3600
    ahead = {str(now + k * 3600): 45.0 for k in range(20)}
    periods = [{**hour(now + k * 3600, 50.0), "wind_dir": "SW"} for k in range(20)]
    forecast.save("hourly", "u", now, 200, json.dumps({"updated": now, "periods": periods}), True)
    grid = json.dumps({"sky": {k: 0.0 for k in ahead}, "gust": ahead})
    forecast.save("grid", "u", now - 13 * 3600, 200, grid, True)
    page = page_data(s, now)
    assert page["forecast"]["state"]["state"] == "ok"
    assert "wind_forecast" not in [w["key"] for w in page["yard_warnings"]]
    assert page["forecast"]["hourly"][0]["gust"] is None and page["tonight"]["sky"] is None
    forecast.update_scorecard(s, now)
    with read_conn() as conn:
        assert conn.execute(night_score.select()).mappings().one()["evening_sky"] is None
    forecast.save("grid", "u", now - 11 * 3600, 200, grid, True)
    page = page_data(s, now)
    assert "wind_forecast" in [w["key"] for w in page["yard_warnings"]]


def test_moon_phase_on_two_known_dates() -> None:
    full = moon.phase(datetime(2024, 4, 23, 23, 49, tzinfo=ZoneInfo("UTC")).timestamp())
    new = moon.phase(datetime(2024, 4, 8, 18, 21, tzinfo=ZoneInfo("UTC")).timestamp())
    assert full["name"] == "full moon" and full["illumination"] > 0.99
    assert new["name"] == "new moon" and new["illumination"] < 0.01
    quarter = moon.phase(datetime(2024, 4, 15, 19, 13, tzinfo=ZoneInfo("UTC")).timestamp())
    assert quarter["name"] == "first quarter" and quarter["waxing"] is True


def test_ticker_lines() -> None:
    s = settings()
    t = local(2020, 12, 13, 13)
    calm = [hour(t + k * 3600, 50, pop=10) for k in range(12)]
    peak = [hour(t + k * 3600, 50, pop=p) for k, p in enumerate([10, 30, 25])]
    wet = [hour(t + k * 3600, 50, pop=p) for k, p in enumerate([10, 60, 80])]
    assert predict.rain_line(calm, s) == "NO RAIN EXPECTED NEXT 12 HOURS"
    assert predict.rain_line(peak, s) == "RAIN CHANCE PEAKS 30% AT 2 PM"
    assert predict.rain_line(wet, s) == "RAIN LIKELY AT 2 PM — 60%"
    frost = [
        {
            "key": "frost",
            "level": "warning",
            "icon": "snowflake",
            "text": "Frost likely tonight, low 29°",
        }
    ]
    ok = {"state": "ok"}
    normal = predict.ticker_lines([], frost, calm, ok, s)
    assert normal == {"storm": False, "ends": [], "lines": [
        "NO RAIN EXPECTED NEXT 12 HOURS", "YOUR YARD: FROST LIKELY TONIGHT, LOW 29°"]}  # fmt: skip
    # an area figure (no yard correction learned): worded as the area forecast, box and ticker
    night = {"frost": "hard_freeze", "yard_low": 21.0, "in_progress": False}
    st = {"last_ok_ts": t}
    area = predict.yard_warnings({**night, "low_is_area": True}, {}, None, None, None, st, t, s)
    assert area[0]["text"] == "Hard freeze tonight, area low 21°"
    assert predict.ticker_lines([], area, calm, ok, s)["lines"][1] == (
        "AREA FORECAST: HARD FREEZE TONIGHT, LOW 21°"
    )
    yard = predict.yard_warnings({**night, "low_is_area": False}, {}, None, None, None, st, t, s)
    assert yard[0]["text"] == "Hard freeze tonight, low 21°" and "ticker" not in yard[0]
    alert = {"event": "Wind Advisory", "ends": local(2020, 12, 13, 18), "headline": "Gusts to 45"}
    storm = predict.ticker_lines([alert], [], calm, ok, s)
    assert storm == {"storm": True, "ends": [alert["ends"]], "lines": [
        "⚠ WIND ADVISORY UNTIL SUN 6:00 PM — GUSTS TO 45"]}  # fmt: skip


def test_page_with_the_saved_forecast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALMANAC_LATITUDE", "40.0")
    monkeypatch.setenv("ALMANAC_LONGITUDE", "-90.0")
    s = settings()
    fetched = local(2020, 12, 13, 1, 40)
    for kind, name, parse in [
        ("hourly", "nws_hourly", nws.parse_forecast),
        ("daily", "nws_daily", nws.parse_forecast),
        ("grid", "nws_grid", nws.parse_grid),
        ("alerts", "nws_alerts", nws.parse_alerts),
    ]:
        body = json.dumps(parse(json.loads((FIXTURES / f"{name}.json").read_text())))
        forecast.save(kind, "u", fetched, 200, body, True)
    now = local(2020, 12, 13, 2, 0)
    page = page_data(s, now)
    hourly = page["forecast"]["hourly"]
    assert len(hourly) == 12 and hourly[0]["label"] == "Now" and hourly[1]["label"] == "3 AM"
    assert page["forecast"]["current_area"]["short"] == "Chance Light Rain"
    daily = page["forecast"]["daily"]
    assert daily[0]["label"] == "Today" and (daily[0]["high"], daily[0]["low"]) == (45, 28)
    # Sunday night: the hourly low inside 7 pm-8 am is 27; nothing learned yet, nothing off
    assert daily[0]["yard_low"] == 27 and daily[0]["yard_adjusted"] is False
    assert [a["event"] for a in page["alerts"]["active"]] == ["Wind Advisory"]
    assert page["ticker"]["storm"] is True
    assert page["tonight"]["evening"] == "2020-12-12" and page["tonight"]["in_progress"]
    assert page["moon"]["name"] and page["pollen"]["today"] is None

    body = json.dumps(nws.parse_forecast(json.loads((FIXTURES / "nws_hourly.json").read_text())))
    forecast.save("hourly", "u", local(2020, 12, 13, 16, 0), 200, body, True)
    forecast.update_scorecard(s, local(2020, 12, 13, 16, 30))
    with read_conn() as conn:
        row = conn.execute(night_score.select()).mappings().one()
    assert row["evening"] == "2020-12-13" and row["area_low"] == 27 and row["yard_low"] == 27


def test_an_answer_that_does_not_parse_keeps_the_last_good_forecast(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ALMANAC_LATITUDE", "40.0")
    monkeypatch.setenv("ALMANAC_LONGITUDE", "-90.0")
    s = settings()
    good = True

    def answer(request: httpx.Request) -> httpx.Response:
        if not good:  # loads (HTTP 200) but is not the expected answer
            if request.url.path.endswith("hourly"):
                return httpx.Response(200, text='{"properties": {"periods": []}}')
            return httpx.Response(200, text="<html>upstream hiccup</html>")
        name = {"hourly": "nws_hourly", "forecast": "nws_daily", "1,1": "nws_grid",
                "active": "nws_alerts"}[request.url.path.rsplit("/", 1)[-1]]  # fmt: skip
        return httpx.Response(200, text=(FIXTURES / f"{name}.json").read_text())

    async def cycle() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
            base = "https://api.weather.gov/gridpoints/XXX/1,1"
            await forecast.fetch(http, "hourly", base + "/forecast/hourly", nws.parse_forecast)
            await forecast.fetch(http, "daily", base + "/forecast", nws.parse_forecast)
            await forecast.fetch(http, "grid", base, nws.parse_grid)
            await forecast.fetch(http, "alerts", "https://api.weather.gov/alerts/active?point=40.00,-90.00",
                                 nws.parse_alerts, dedupe=True)  # fmt: skip

    fetched = local(2020, 12, 13, 1, 40)
    monkeypatch.setattr(forecast.time, "time", lambda: fetched)
    asyncio.run(cycle())
    good = False
    monkeypatch.setattr(forecast.time, "time", lambda: fetched + 1800)
    asyncio.run(cycle())
    with read_conn() as conn:
        bad = conn.execute(
            forecast_fetch.select().where(forecast_fetch.c.ts == fetched + 1800)
        ).all()
        assert len(bad) == 4 and all(r.status == 0 for r in bad)
        assert all(r.body.startswith("HTTP 200, not parsed") for r in bad)
        assert forecast.latest(conn, "hourly")[0] == fetched  # type: ignore[index]

    page = page_data(s, local(2020, 12, 13, 4, 0))  # past "old", before "unavailable"
    st = page["forecast"]["state"]
    assert st["state"] == "old" and st["last_ok_ts"] == fetched
    assert st["failing_since"] == fetched + 1800
    assert len(page["forecast"]["hourly"]) == 12 and page["forecast"]["daily"]
    assert page["tonight"] is not None and page["tonight"]["forecast_hours"] > 0
    assert [a["event"] for a in page["alerts"]["active"]] == ["Wind Advisory"]

    page = page_data(s, fetched + s.forecast_unavailable_after + 60)  # past the staleness limit
    assert page["forecast"]["state"]["state"] == "unavailable"
    assert page["forecast"]["state"]["last_ok_ts"] == fetched
    assert page["forecast"]["hourly"] == [] and page["forecast"]["daily"] == []
