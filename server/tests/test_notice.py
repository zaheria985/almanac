"""The dashboard notice (/api/v1/notice): what raises it, red over blue, and that it clears."""

import json
import time
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from almanac import config, predict
from almanac.app import create_app
from almanac.db import set_state, write_conn
from almanac.forecast import save
from almanac.notice import notice_state


def alert(event: str, severity: str = "Severe", ends: int | None = None) -> dict:
    return {"id": event, "event": event, "severity": severity, "status": "Actual", "ends": ends}


def test_endpoint_none_then_warning_and_watches_do_not_count() -> None:
    now = int(time.time())
    client = TestClient(create_app())
    # no station heard yet (a station problem) and no alerts: nothing to show
    assert client.get("/api/v1/notice").json()["state"] == "none"
    alerts = [alert("Tornado Watch", ends=now + 7200), alert("Wind Advisory", "Moderate"),
              alert("Tornado Warning", "Extreme", ends=now + 1800)]  # fmt: skip
    save("alerts", "u", now, 200, json.dumps(alerts), True)
    got = client.get("/api/v1/notice").json()
    assert got["state"] == "area" and got["count"] == 1
    item = got["items"][0]
    assert item["severity"] == "Extreme" and item["until"]
    assert got["text"] == f"Tornado Warning until {item['until']}"


def test_yard_warnings_blue_area_wins_and_it_clears() -> None:
    settings = config.get_settings()
    now = 1_765_000_000
    frost = {"key": "frost", "level": "warning", "icon": "snowflake", "text": "Frost likely"}
    station = {"key": "station", "level": "warning", "icon": "x", "text": "Station not heard"}
    page = {"alerts": {"active": []}, "yard_warnings": [station, frost]}
    yard = notice_state(page, now, settings)
    assert yard["state"] == "yard" and yard["text"] == "Frost likely" and yard["count"] == 1
    page["alerts"]["active"] = [alert("Flood Warning", ends=now + 3600)]
    both = notice_state(page, now, settings)
    assert both["state"] == "area" and [i["kind"] for i in both["items"]] == ["area", "yard"]
    clear = notice_state({"alerts": {"active": []}, "yard_warnings": []}, now, settings)
    assert {k: clear[k] for k in ("state", "text", "count", "items", "ts")} == {
        "state": "none", "text": "", "count": 0, "items": [], "ts": now,
    }  # fmt: skip


def test_a_calm_day_and_a_dead_feed_give_different_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    client = TestClient(create_app())
    assert client.get("/api/v1/notice").json()["alerts"]["state"] == "off"  # no position set
    monkeypatch.setenv("ALMANAC_LATITUDE", "40.0")
    monkeypatch.setenv("ALMANAC_LONGITUDE", "-90.0")
    config.get_settings.cache_clear()
    client = TestClient(create_app())
    now = int(time.time())

    def answer(heard: int) -> dict:
        with write_conn() as conn:
            kinds = {k: {"ok_ts": heard} for k in ("alerts", "hourly")}
            set_state(conn, "fetch_status", kinds)
        got: dict = client.get("/api/v1/notice").json()
        assert got["state"] == "none" and got["count"] == 0  # a dead feed raises no notice
        return got

    save("alerts", "u", now, 200, "[]", True)
    assert answer(now)["alerts"] == {"state": "ok", "last_ok_ts": now}
    dead = answer(now - 2 * 86400)
    assert dead["alerts"] == {"state": "unavailable", "last_ok_ts": now - 2 * 86400}
    assert dead["forecast"]["state"] == "unavailable"


def test_a_warning_that_starts_later_says_from_when() -> None:
    settings = config.get_settings()
    now = int(datetime(2020, 12, 24, 12, 0, tzinfo=settings.zone).timestamp())
    later = {**alert("Winter Storm Warning", ends=now + 40 * 3600), "onset": now + 20 * 3600}
    begun = {**alert("Flood Warning", ends=now + 3600), "onset": now - 60}
    page = {"alerts": {"active": [later, begun]}, "yard_warnings": []}
    texts = {i["text"]: i["starts"] for i in notice_state(page, now, settings)["items"]}
    assert texts == {
        "Flood Warning until 1:00 PM": None,
        "Winter Storm Warning from Fri 8:00 AM until Sat 4:00 AM": later["onset"],
    }
    ticker = predict.ticker_lines([later, begun], [], None, {}, settings, now)["lines"]
    assert ticker[0] == "⚠ WINTER STORM WARNING FROM FRI 8:00 AM UNTIL SAT 4:00 AM"
    assert ticker[1] == "⚠ FLOOD WARNING UNTIL THU 1:00 PM"
