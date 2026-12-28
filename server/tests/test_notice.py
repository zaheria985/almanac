"""The kitchen notice (/api/v1/notice): what raises it, red over blue, and that it clears."""

import json
import time

from fastapi.testclient import TestClient

from almanac import config
from almanac.app import create_app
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
    assert notice_state({"alerts": {"active": []}, "yard_warnings": []}, now, settings) == {
        "state": "none", "text": "", "count": 0, "items": [], "ts": now,
    }  # fmt: skip
