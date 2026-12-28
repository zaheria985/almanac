import json
import time
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from almanac import config, weather
from almanac import page as page_module
from almanac.app import create_app
from almanac.db import set_state, write_conn
from almanac.models import archive, daily_summary, raw_reading
from almanac.page import page_data
from almanac.store import store_reading

from .conftest import payload

CHICAGO = ZoneInfo("America/Chicago")


def local(*args: int) -> int:
    return int(datetime(*args, tzinfo=CHICAGO).timestamp())  # type: ignore[misc]


def test_per_hour_change_uses_the_reading_an_hour_back() -> None:
    now = local(2020, 12, 11, 10, 0)
    points = [(now - 3600 - 120, 40.0), (now - 3600 + 30, 41.0), (now - 600, 43.0), (now, 44.0)]
    # 41.0 is the reading closest to an hour before the latest one: 3 degrees in 3570 s
    assert weather.per_hour_change(points, now) == pytest.approx(3.0, abs=0.05)
    assert weather.per_hour_change([(now, 44.0)], now) is None  # nothing an hour back
    assert weather.per_hour_change(points, now + 3600) is None  # latest reading too old


def test_today_low_and_high_start_at_local_midnight(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALMANAC_LATITUDE", "40.0")
    monkeypatch.setenv("ALMANAC_LONGITUDE", "-90.0")
    config.get_settings.cache_clear()
    settings = config.get_settings()
    with write_conn() as conn:
        for ts, temp in [
            (local(2020, 12, 10, 23, 50), 20.0),  # yesterday: must not count
            (local(2020, 12, 11, 0, 10), 40.0),
            (local(2020, 12, 11, 0, 30), 42.0),
            (local(2020, 12, 11, 1, 0), 38.0),
        ]:
            store_reading(conn, payload(temp=temp, wind=4.0, direction=90), ts, settings)
    page = page_data(settings, now=local(2020, 12, 11, 1, 2))
    cur = page["current"]
    assert (cur["today_low"], cur["today_high"]) == (38.0, 42.0)
    assert cur["today_high_ts"] == local(2020, 12, 11, 0, 30)
    assert cur["wind_dir_name"] == "E" and cur["raining"] is False


def test_a_cold_night_counts_once_on_both_sides_of_midnight() -> None:
    lows = [local(2020, 12, 10, 23), local(2020, 12, 11, 4), local(2020, 12, 12, 5)]
    with write_conn() as conn:
        for t in lows:
            conn.execute(archive.insert().values(
                ts=t, interval_s=300, source="station", readings=5, coverage_s=300.0,
                out_temp=35.0))  # fmt: skip
            conn.execute(daily_summary.insert().values(
                day=datetime.fromtimestamp(t, CHICAGO).date().isoformat(), obs="out_temp",
                source="station", min=35.0, min_ts=t, count=5))  # fmt: skip
    past = page_data(config.get_settings(), local(2020, 12, 13, 12))["past"]["month"]
    assert past["frost_nights"] == 2  # 10 to 11 December, and 11 to 12 December
    assert past["frost_f"] == 36.0


def test_pressure_trend_words() -> None:
    now = local(2020, 12, 11, 12, 0)
    assert weather.pressure_trend([(now - 3 * 3600, 30.00), (now, 30.01)], now) == {
        "change": 0.01,
        "word": "steady",
        "arrow": "flat",
    }
    assert weather.pressure_trend([(now - 3 * 3600, 30.00), (now, 30.04)], now)["word"] == "rising"
    falling = weather.pressure_trend([(now - 3 * 3600, 30.10), (now, 30.00)], now)
    assert falling is not None and falling["word"] == "falling fast" and falling["arrow"] == "down"


def test_sunrise_and_sunset_within_two_minutes() -> None:
    # London, 21 June 2020: sunrise 04:43, sunset 21:21 (BST)
    rise, set_ = weather.sun_times(date(2020, 6, 21), 51.5074, -0.1278)
    assert rise is not None and set_ is not None
    london = ZoneInfo("Europe/London")
    expected_rise = int(datetime(2020, 6, 21, 4, 43, 30, tzinfo=london).timestamp())
    expected_set = int(datetime(2020, 6, 21, 21, 21, 30, tzinfo=london).timestamp())
    assert abs(rise - expected_rise) <= 120 and abs(set_ - expected_set) <= 120
    # sunshine: an hour of full sun at noon counts, the same radiation at sunrise does not
    noon = int(datetime(2020, 6, 21, 13, 0, tzinfo=london).timestamp())
    sunny = [(noon + 60 * i, 900.0) for i in range(61)]
    assert weather.sunshine_hours(sunny, 51.5074, -0.1278) == 1.0
    dull = [(noon + 60 * i, 200.0) for i in range(61)]
    assert weather.sunshine_hours(dull, 51.5074, -0.1278) == 0.0


def test_wind_rose_bins_by_direction_and_speed() -> None:
    rose = weather.wind_rose([(3.0, 0.0), (7.0, 10.0), (12.0, 350.0), (25.0, 90.0), (0.0, 45.0)])
    sectors = rose["sectors"]
    assert isinstance(sectors, list) and rose["samples"] == 5 and rose["calm_pct"] == 20.0
    assert sectors[0] == [20.0, 20.0, 20.0, 0.0]  # N: one each of 0-5, 5-10, 10-20
    assert sectors[4] == [0.0, 0.0, 0.0, 20.0]  # E: one 20+
    assert weather.compass_name(22.5) == "NNE" and weather.compass_name(None) is None


def test_fourteen_day_rain_marks_days_before_the_station_as_no_data() -> None:
    bars = weather.daily_rain_bars(
        date(2020, 12, 13), 14, {"2020-12-10": 0.035, "2020-12-13": 0.0}, date(2020, 12, 6)
    )
    assert len(bars) == 14 and bars[0]["day"] == "2020-11-30" and bars[-1]["day"] == "2020-12-13"
    rain = {b["day"]: b["rain"] for b in bars}
    assert rain["2020-12-04"] is None  # before the station started: no data, not zero
    assert rain["2020-12-07"] is None  # no record that day: no data, not zero
    assert rain["2020-12-10"] == 0.035 and rain["2020-12-13"] == 0.0


def test_stale_state_after_five_minutes() -> None:
    assert weather.stale_state(1000, 1000 + 300, 300)["stale"] is False
    assert weather.stale_state(1000, 1000 + 301, 300)["stale"] is True
    assert weather.stale_state(None, 1000, 300)["stale"] is True


def test_page_route_and_its_endpoints_answer() -> None:
    settings = config.get_settings()
    with write_conn() as conn:
        set_state(conn, "last_poll", {"ok_ts": 0})
        now = int(time.time()) - 60
        for i in range(12):
            store_reading(
                conn, payload(temp=50.0 + i * 0.1, counter=0.1), now - 600 + i * 60, settings
            )
    client = TestClient(create_app())
    for path in ("/", "/weather"):
        r = client.get(path)
        assert r.status_code == 200 and "WIND" in r.text
        assert "frame-ancestors" in r.headers["content-security-policy"]
    assert client.get("/static/weather.js").status_code == 200
    page = client.get("/api/v1/page").json()
    assert page["stale"]["stale"] is True and page["radar_url"] is None
    for rng in ("24h", "7d", "30d", "1y"):
        assert client.get(f"/api/v1/page/chart?range={rng}").status_code == 200
    assert client.get("/api/v1/page/chart?range=2w").status_code == 422


def test_the_top_of_the_page_has_a_way_to_the_past_pages() -> None:
    text = TestClient(create_app()).get("/").text
    top = text[text.index('id="h-temp"') : text.index('id="tbar"')]
    assert 'href="/past"' in top and "Past weather" in top


def test_chart_line_starts_at_the_window_and_extremes_sit_on_it() -> None:
    from almanac.archive import upsert_archive
    from almanac.page import chart_data

    now = local(2020, 12, 13, 8, 35)
    start = now - 86400  # 8:35 yesterday: the 8:00 imported hour covers the left edge
    hour_row = {"interval_s": 3600, "readings": 1, "coverage_s": 3600, "source": "ha_hourly"}
    station_row = {"interval_s": 300, "readings": 5, "coverage_s": 300, "source": "station"}
    with write_conn() as conn:
        for k in range(16):  # imported hours 8:00 .. 23:00, the coldest the one cut by the edge
            ts = local(2020, 12, 12, 8) + k * 3600
            upsert_archive(conn, {"ts": ts, **hour_row, "out_temp": 30.0 + k, "out_humidity": 70})
        for k in range(12):  # then station intervals
            ts = local(2020, 12, 13, 7) + k * 300
            upsert_archive(conn, {"ts": ts, **station_row, "out_temp": 40.0, "out_humidity": 60})
    ch = chart_data(config.get_settings(), "24h", now)
    first = ch["points"][0]
    assert first[0] <= start  # the line enters at the left edge, not inside the window
    plotted = {p[0]: p[1] for p in ch["points"] if start <= p[0] <= now}
    assert plotted[ch["low"]["ts"]] == ch["low"]["value"] == 31.0  # on the line, inside
    assert plotted[ch["high"]["ts"]] == ch["high"]["value"] == 45.0


def test_frame_ancestors_header_carries_the_configured_origins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ALMANAC_FRAME_ANCESTORS", "https://ha.example.com, http://127.0.0.1:8123")
    config.get_settings.cache_clear()
    csp = TestClient(create_app()).get("/weather").headers["content-security-policy"]
    assert csp == "frame-ancestors 'self' https://ha.example.com http://127.0.0.1:8123"


def test_a_part_day_says_which_part_of_the_day_it_has() -> None:
    settings = config.get_settings()
    start, end = local(2020, 12, 10), local(2020, 12, 11)
    seven = local(2020, 12, 10, 7)

    def words(*spans: tuple[int, int]) -> str | None:
        return page_module.part_day(spans, start, end, settings)

    assert words((start, end)) is None and words() is None
    assert words((seven, end)) == "from 7 AM only"
    assert words((start, seven)) == "until 7 AM only"
    assert words((start, seven), (seven + 1800, end)) is None  # half an hour: still a whole day
    assert words((start, seven), (seven + 9000, end)) == "no readings 7 AM to 9:30 AM"
    assert words((seven, seven + 7200)) == "7 AM to 9 AM only"


def test_yesterday_names_a_part_day_and_rain_from_a_gap() -> None:
    settings = config.get_settings()
    seven, end = local(2020, 12, 10, 7), local(2020, 12, 11)
    with write_conn() as conn:
        for ts in range(seven, end, 300):
            row = {"ts": ts, "interval_s": 300, "out_temp": 40.0, "coverage_s": 300}
            conn.execute(archive.insert().values(source="station", readings=5, **row))
        for obs, total in (("rain", 1.5), ("rain_catchup", 1.2)):
            conn.execute(
                daily_summary.insert().values(
                    day="2020-12-10", obs=obs, count=1, sum=total, source="station"
                )
            )
        reading = {"out_temp": 40.0, "rain": 0.3, "rain_catchup": 0.3}
        conn.execute(
            raw_reading.insert().values(
                ts=end + 300, payload="{}", checked=json.dumps(reading), flags="{}"
            )
        )
    page = page_data(settings, now=end + 600)
    yesterday = page["past"]["yesterday"]
    assert yesterday["part"] == "from 7 AM only"
    assert (yesterday["rain"], yesterday["rain_catchup"]) == (1.5, 1.2)
    assert page["rain"]["hour_catchup"] == 0.3


def test_the_storm_radar_marks_home(monkeypatch: pytest.MonkeyPatch) -> None:
    """Windy draws its marker at detailLat/detailLon, not at the map's middle."""
    monkeypatch.setenv("ALMANAC_LATITUDE", "39.8")
    monkeypatch.setenv("ALMANAC_LONGITUDE", "-89.65")
    config.get_settings.cache_clear()
    data = page_data(config.get_settings(), int(time.time()))
    assert data["radar_marker_url"].startswith(data["radar_url"])
    assert data["radar_marker_url"].endswith("&marker=true&detailLat=39.80&detailLon=-89.65")
    assert "marker" not in data["radar_url"]
    script = (Path(page_module.__file__).parent / "static" / "weather.js").read_text(
        encoding="utf-8"
    )
    assert "f.src = P.radar_marker_url" in script
