"""Pollen (Kleenex): parsing a saved page, level words and the ticker, stale state, and a page
whose layout changed."""

import asyncio
from datetime import date, datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from almanac import config, pollen
from almanac.forecast import save
from almanac.page import page_data

from .conftest import FIXTURES

CHICAGO = ZoneInfo("America/Chicago")
NOW = int(datetime(2020, 12, 13, 9, 0, tzinfo=CHICAGO).timestamp())


def html() -> str:
    return (FIXTURES / "kleenex_pollen_us.html").read_text(encoding="utf-8")


def settings(monkeypatch: pytest.MonkeyPatch) -> config.Settings:
    monkeypatch.setenv("ALMANAC_POLLEN_PLACE", "00000")
    config.get_settings.cache_clear()
    return config.get_settings()


def test_parses_the_saved_page() -> None:
    days = pollen.parse(html(), date(2020, 12, 13))["days"]
    assert [d["date"] for d in days] == [f"2020-12-{n}" for n in range(13, 18)]
    assert days[0] == {
        "date": "2020-12-13",
        "overall": "low",
        "tree": {"level": "low", "ppm": 10},
        "grass": {"level": "low", "ppm": 0},
        "weed": {"level": "low", "ppm": 0},
    }
    assert days[1]["tree"]["ppm"] == 20
    # a December page read in the new year keeps its year
    assert pollen.parse(html(), date(2021, 1, 2))["days"][0]["date"] == "2020-12-13"


def test_levels_to_words_bars_and_ticker() -> None:
    assert pollen.level_key("Very High") == "very-high" and pollen.level_key("bogus") is None
    assert pollen.level_word("moderate") == "Moderate" and pollen.level_word(None) is None
    assert pollen.bar_pct("tree", 0) == 0 and pollen.bar_pct("tree", 95) == 25
    assert pollen.bar_pct("weed", 5000) == 100
    day = {
        "date": "2020-12-13",
        "overall": "high",
        "tree": {"level": "high", "ppm": 400},
        "grass": {"level": "low", "ppm": 3},
        "weed": {"level": "very-high", "ppm": 300},
    }
    ok = {"state": "ok"}
    part = {"state": ok, "today": pollen._view(day)}
    assert pollen.ticker_line(part) == "POLLEN TREE, WEED — VERY HIGH"
    low = {**day, "overall": "low", "tree": {"level": "low", "ppm": 1}, "weed": {"level": "low"}}
    assert pollen.ticker_line({"state": ok, "today": pollen._view(low)}) is None


def test_stale_and_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    s = settings(monkeypatch)
    assert page_data(s, now=NOW)["pollen"]["today"] is None  # nothing fetched: a dash
    body = pollen.json.dumps(pollen.parse(html(), date(2020, 12, 13)))
    save("pollen", pollen.URL, NOW - 10 * 3600, 200, body, True)
    p = page_data(s, now=NOW)["pollen"]
    assert p["state"]["state"] == "old" and p["today"]["tree"]["ppm"] == 10
    assert p["tomorrow"]["overall"] == "Low"
    gone = page_data(s, now=NOW + 2 * 86400)["pollen"]
    assert gone["state"]["state"] == "unavailable" and gone["today"] is None


def test_evening_rollover_keeps_today(monkeypatch: pytest.MonkeyPatch) -> None:
    # Kleenex drops today's slide in the US Central evening, before local midnight
    s = settings(monkeypatch)
    evening = int(datetime(2020, 12, 13, 20, 0, tzinfo=CHICAGO).timestamp())
    parsed = pollen.parse(html(), date(2020, 12, 13))
    rolled = {"days": parsed["days"][1:]}
    save("pollen", pollen.URL, evening - 600, 200, pollen.json.dumps(rolled), True)
    p = page_data(s, now=evening)["pollen"]  # no fetch holds today: tomorrow, labelled
    assert p["today"] is None and p["ahead"]["date"] == "2020-12-14"
    assert p["ahead"]["label"] == "tomorrow" and p["ahead"]["tree"]["ppm"] == 20
    save("pollen", pollen.URL, NOW, 200, pollen.json.dumps(parsed), True)  # the morning fetch
    p = page_data(s, now=evening)["pollen"]
    assert p["today"]["tree"]["ppm"] == 10 and p["ahead"] is None
    assert p["state"]["state"] == "ok" and p["state"]["last_ok_ts"] == evening - 600


def test_a_changed_page_is_recorded_not_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    s = settings(monkeypatch)
    body = pollen.json.dumps(pollen.parse(html(), date(2020, 12, 13)))
    save("pollen", pollen.URL, NOW - 3600, 200, body, True)
    seen = {}

    def answer(request: httpx.Request) -> httpx.Response:
        seen["ua"], seen["q"] = request.headers["user-agent"], dict(request.url.params)
        return httpx.Response(200, text="<html><div class='new-design'>Pollen</div></html>")

    async def go() -> bool:
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await pollen.fetch(client, s, now=NOW)

    assert asyncio.run(go()) is False
    assert seen == {"ua": "Almanac weather station app", "q": {"city": "00000"}}
    p = page_data(s, now=NOW + 60)["pollen"]
    assert p["state"]["failing_since"] == NOW and p["state"]["last_ok_ts"] == NOW - 3600
