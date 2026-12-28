"""Yard wind ratio and the two coldest feels-like figures."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from typing import Any

import pytest

from almanac import db, predict
from almanac.db import write_conn
from almanac.models import archive, forecast_fetch, night_score
from almanac.page import page_data

from .test_forecast import hour, local, settings


def pairs(nights: int, per_night: int, station: float, fc: float) -> list[tuple[str, float, float]]:
    return [(f"2020-11-{n + 1:02d}", station, fc) for n in range(nights) for _ in range(per_night)]


def test_ratio_is_the_clamped_median() -> None:
    s = settings()
    mixed = [
        ("2020-12-01", 2.0, 10.0),
        ("2020-12-01", 3.0, 10.0),
        ("2020-12-01", 9.0, 10.0),
        ("2020-12-01", 5.0, 0.5),
    ]  # fmt: skip  (0.5 mph forecast: skipped)
    r = predict.wind_ratio(mixed, s)
    assert r["ratio"] == 0.3 and r["paired_hours"] == 3  # median, one gust hour ignored
    assert predict.wind_ratio(pairs(1, 4, 0.0, 10.0), s)["ratio"] == 0.2  # clamped low
    assert predict.wind_ratio(pairs(1, 4, 15.0, 10.0), s)["ratio"] == 1.0  # clamped high
    assert predict.wind_ratio([], s)["ratio"] is None


def test_not_known_before_14_nights() -> None:
    s = settings()
    r = predict.wind_ratio(pairs(13, 6, 2.0, 10.0) + pairs(1, 3, 2.0, 10.0)[:3], s)
    assert r["nights"] == 13 and not r["known"]  # a night with 3 paired hours does not count
    r = predict.wind_ratio(pairs(14, 4, 2.0, 10.0), s)
    assert r["nights"] == 14 and r["known"] and r["ratio"] == 0.2


def _night(wind: float) -> tuple[date, list[dict], int]:
    hours = [hour(local(2020, 12, 13, 19) + k * 3600, 38.0, wind=wind) for k in range(13)]
    return date(2020, 12, 13), hours, local(2020, 12, 13, 16)


def test_both_numbers_until_known() -> None:
    s = settings()
    evening, hours, now = _night(10.0)
    yw = {"ratio": None, "known": False, "nights": 0, "paired_hours": 0, "measured_wind": 2.0}
    p = predict.predict_night(evening, hours, {}, [], s, now, yard_wind=yw)
    assert p is not None and p["yard_low"] == 38.0
    assert p["feels_yard"] == 38.0 and p["feels_area"] < 35  # 2 mph: no chill; 10 mph: chill
    assert p["yard_wind"]["source"] == "station" and not p["yard_wind"]["known"]
    assert [g["garment"] for g in p["blankets_yard"]] == ["no blankets", "no blankets"]
    assert [g["garment"] for g in p["blankets_area"]] == ["200 g", "sheet"]
    assert p["blankets"] == p["blankets_area"] and p["coldest_feels"] == p["feels_area"]
    so_far = predict.predict_night(evening, hours, {}, [], s, now, yard_wind={"ratio": 0.3})
    assert so_far is not None and so_far["yard_wind"]["source"] == "ratio_so_far"
    assert so_far["yard_wind"]["wind"] == 3.0


def test_known_ratio_still_shows_both_answers_and_gives_the_heavier() -> None:
    """A known ratio never decides alone: calm nights learn a low ratio."""
    s = settings()
    evening, hours, now = _night(10.0)
    yw = {"ratio": 0.2, "known": True, "nights": 14, "paired_hours": 80}
    p = predict.predict_night(evening, hours, {}, [], s, now, yard_wind=yw)
    assert p is not None and p["feels_yard"] == 38.0 and p["feels_area"] < 35
    assert [g["garment"] for g in p["blankets_yard"]] == ["no blankets", "no blankets"]
    assert [g["garment"] for g in p["blankets_area"]] == ["200 g", "sheet"]
    assert p["blankets"] == p["blankets_area"] and p["blankets_differ"]
    assert p["coldest_feels"] == p["feels_area"] and p["blanket_basis"] < 35
    # the yard wind measured stronger than the forecast: then its answer is the heavier one
    calm = [{**h, "wind": 2.0} for h in hours]
    gusty = predict.predict_night(evening, calm, {}, [], s, now, yard_wind={"measured_wind": 12.0})
    assert gusty is not None and gusty["blankets"] == gusty["blankets_yard"]
    assert gusty["blankets"] != gusty["blankets_area"]
    assert gusty["coldest_feels"] == gusty["feels_yard"] < 35
    with write_conn() as conn:
        predict.record_prediction(conn, p, hours, now)
        row = conn.execute(night_score.select()).mappings().one()
    assert row["wind_ratio"] == 0.2 and row["feels_yard"] == 38.0
    assert row["feels_area"] == p["feels_area"] and row["feels_pred"] == p["feels_area"]


def test_first_request_after_midnight_stores_the_ratio(monkeypatch: pytest.MonkeyPatch) -> None:
    s = settings()
    worked: list[int] = []

    def slow_pairs(conn: Any, now: int, s: Any) -> list[tuple[str, float, float]]:
        worked.append(now)
        time.sleep(0.2)
        return pairs(14, 4, 3.0, 10.0)

    monkeypatch.setattr(predict, "wind_pairs", slow_pairs)
    now = local(2020, 12, 14, 0, 1)
    with ThreadPoolExecutor(5) as pool:  # five pages at the same moment
        pages = list(pool.map(lambda _: page_data(s, now), range(5)))
    assert len(worked) == 1
    assert {p["tonight"]["yard_wind"]["ratio"] for p in pages} == {0.3}
    page_data(s, now + 60)
    assert len(worked) == 1
    page_data(s, now + 86400)  # worked out anew the next day
    assert len(worked) == 2


def test_pairs_come_from_the_forecast_and_station_archives() -> None:
    s = settings()
    h = local(2020, 12, 13, 22)  # inside the night window
    day = local(2020, 12, 13, 12)  # outside it: never paired
    with write_conn() as conn:
        body = {"periods": [hour(h, 40, wind=10.0), hour(day, 50, wind=10.0)]}
        conn.execute(forecast_fetch.insert().values(
            ts=local(2020, 12, 13, 9), url="x", kind="hourly", status=200,
            body=json.dumps(body)))  # fmt: skip
        for start in (h, day):
            for k in range(12):
                conn.execute(archive.insert().values(
                    ts=start + k * 300, interval_s=300, source="station", readings=5,
                    coverage_s=300.0, wind_speed=2.0 + (k % 2)))  # fmt: skip
        got = predict.wind_pairs(conn, local(2020, 12, 14, 9), s)
    assert got == [("2020-12-13", 2.5, 10.0)]


def test_first_requests_together_share_one_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[Any] = []
    make = db.make_engine

    def slow_make() -> Any:
        time.sleep(0.1)
        made.append(make())
        return made[-1]

    monkeypatch.setattr(db, "make_engine", slow_make)
    db.set_engine(None)
    with ThreadPoolExecutor(5) as pool:
        got = list(pool.map(lambda _: db.get_engine(), range(5)))
    assert len(made) == 1 and all(e is made[0] for e in got)
