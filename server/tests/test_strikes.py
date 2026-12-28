import asyncio
import time
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from almanac import config, strikes
from almanac.app import create_app

HOME = (40.0, -90.0)  # a made-up home, not the real one
NOW = 1_800_000_000.0


def _state(
    eid: str, lat: float, lon: float, ts: float, source: str = "blitzortung"
) -> dict[str, Any]:
    when = datetime.fromtimestamp(ts, UTC).isoformat()
    return {
        "entity_id": eid,
        "state": "12.3",
        "attributes": {
            "source": source,
            "latitude": lat,
            "longitude": lon,
            "publication_date": when,
            "unit_of_measurement": "mi",
        },
        "last_changed": when,
    }


@pytest.fixture(autouse=True)
def _settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALMANAC_LATITUDE", "40.004")  # rounded to 40.00 by the app
    monkeypatch.setenv("ALMANAC_LONGITUDE", "-90.0")
    monkeypatch.setenv("ALMANAC_HA_URL", "http://ha.test:8123")
    monkeypatch.setenv("ALMANAC_HA_TOKEN", "not-a-real-token")
    monkeypatch.setenv("ALMANAC_TOWNS", '[{"name": "Northtown", "lat": 40.5, "lon": -90.0}]')
    config.get_settings.cache_clear()
    strikes.STORE.clear()


def test_offsets_and_distance() -> None:
    east, north = strikes.offset_mi(HOME, 40.5, -90.0)
    assert east == 0 and north == pytest.approx(34.5, abs=0.1)
    east, north = strikes.offset_mi(HOME, 40.0, -89.5)
    assert north == 0 and east == pytest.approx(26.4, abs=0.2)  # 0.5 deg * 69.05 * cos(40)
    s = strikes.to_strike(HOME, 40.123456, -90.123456, NOW)
    assert (s.east, s.north) == (round(s.east, 1), round(s.north, 1))  # 0.1 mi, no coordinates
    assert s.distance == pytest.approx(10.7, abs=0.1)


def test_parse_states_keeps_only_blitzortung_strikes() -> None:
    states = [
        _state("geo_location.lightning_strike_1", 40.1, -90.0, NOW - 60),
        _state("geo_location.quake_1", 40.1, -90.0, NOW - 60, source="usgs"),
        {"entity_id": "sensor.x", "attributes": {"source": "blitzortung"}},
        {"entity_id": "geo_location.bad", "attributes": {"source": "blitzortung"}},
    ]
    found = strikes.parse_states(states, HOME)
    assert list(found) == ["geo_location.lightning_strike_1"]
    assert found["geo_location.lightning_strike_1"].ts == pytest.approx(NOW - 60)
    assert strikes.parse_states({"not": "a list"}, HOME) == {}


def test_window_and_40_mile_trigger() -> None:
    settings = config.get_settings()
    far = strikes.to_strike(HOME, 40.0 + 50 / 69.05, -90.0, NOW - 120)  # 50 mi north
    old = strikes.to_strike(HOME, 40.1, -90.0, NOW - 3700)  # past the hour
    strikes.STORE.merge({"far": far, "old": old}, NOW)
    d = strikes.strikes_data(settings, now=NOW)
    assert d["available"] and not d["show_map"]  # only a 50-mile strike: hint, no map
    assert [s["distance_mi"] for s in d["strikes"]] == [50.0]
    near = strikes.to_strike(HOME, 40.0 + 39 / 69.05, -90.0, NOW - 30)
    strikes.STORE.merge({"near": near}, NOW)
    d = strikes.strikes_data(settings, now=NOW)
    assert d["show_map"] and d["near_count"] == 1
    assert d["strikes"][-1] == {"east_mi": 0.0, "north_mi": 39.0, "distance_mi": 39.0, "age_s": 30}
    # the poll goes quiet: the feed counts as unavailable, so no map and no hint
    assert not strikes.strikes_data(settings, now=NOW + 600)["available"]


def test_poll_once_and_endpoint() -> None:
    settings = config.get_settings()
    now = time.time()
    seen: list[str] = []

    def ha(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["Authorization"][:7] + request.url.path)
        return httpx.Response(200, json=[_state("geo_location.s1", 40.05, -90.05, now - 400)])

    async def poll() -> bool:
        async with httpx.AsyncClient(transport=httpx.MockTransport(ha)) as client:
            return await strikes.poll_once(client, settings, now=now)

    assert asyncio.run(poll())
    assert seen == ["Bearer /api/states"]
    assert strikes.strikes_enabled(settings)

    client = TestClient(create_app())
    body = client.get("/api/v1/strikes").json()
    assert body["available"] and len(body["strikes"]) == 1  # age is counted from now
    assert [t["name"] for t in body["towns"]] == ["Northtown"]  # ALMANAC_TOWNS
    assert body["towns"][0]["north_mi"] == round(0.5 * 69.05, 1)
    text = client.get("/api/v1/strikes").text
    assert "40.05" not in text and "latitude" not in text  # offsets only

    test = client.get("/api/v1/strikes?test=1").json()
    assert test["test"] and test["show_map"] and len(test["strikes"]) == 40

    def broken(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    async def poll_fail() -> bool:
        async with httpx.AsyncClient(transport=httpx.MockTransport(broken)) as c:
            return await strikes.poll_once(c, settings, now=now)

    assert not asyncio.run(poll_fail())


def test_off_without_home_assistant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALMANAC_HA_TOKEN", "")
    config.get_settings.cache_clear()
    settings = config.get_settings()
    assert not strikes.strikes_enabled(settings)
    d = strikes.strikes_data(settings, now=NOW)
    assert not d["available"] and not d["show_map"] and d["strikes"] == []


def _push_client(monkeypatch: pytest.MonkeyPatch, mode: str = "push") -> TestClient:
    monkeypatch.setenv("ALMANAC_STRIKES", mode)
    monkeypatch.setenv("ALMANAC_HA_TOKEN", "")  # push needs no token
    config.get_settings.cache_clear()
    return TestClient(create_app())


def test_push_ingest_and_heartbeat(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _push_client(monkeypatch)
    assert not strikes.strikes_enabled(config.get_settings())  # no poller in push mode
    assert not client.get("/api/v1/strikes").json()["available"]  # nothing pushed yet
    assert client.post("/api/v1/strikes/ingest", json={"strikes": []}).json() == {"accepted": 0}
    assert client.get("/api/v1/strikes").json()["available"]  # empty heartbeat counts

    now = time.time()
    iso = datetime.fromtimestamp(now - 120, UTC).isoformat()
    body = {
        "strikes": [
            {"lat": 40.2, "lon": -90.1, "t": iso},
            {"lat": 40.2, "lon": -90.1, "t": now - 120},  # the same strike as epoch seconds
            {"lat": 40.3, "lon": -90.0, "t": now - 4000},  # older than the hour
            {"lat": 40.3, "lon": -90.0, "t": now + 600},  # in the future
            {"lat": "x", "lon": -90.0, "t": now},  # bad item: skipped
        ]
    }
    r = client.post("/api/v1/strikes/ingest", json=body)
    assert r.status_code == 200 and r.json() == {"accepted": 1}
    text = client.get("/api/v1/strikes").text
    assert "40.2" not in text and "90.1" not in text  # offsets only
    d = client.get("/api/v1/strikes").json()
    assert d["show_map"] and len(d["strikes"]) == 1 and d["strikes"][0]["distance_mi"] < 20


def test_push_dedupe_retention_and_freshness(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALMANAC_STRIKES", "push")
    config.get_settings.cache_clear()
    settings = config.get_settings()
    one = {"lat": 40.1, "lon": -90.0, "t": NOW - 60}
    assert strikes.ingest(settings, {"strikes": [one]}, now=NOW) == 1
    assert strikes.ingest(settings, {"strikes": [one]}, now=NOW + 10) == 1
    assert strikes.ingest(settings, {"strikes": []}, now=NOW + 20) == 0  # HA dropped it
    d = strikes.strikes_data(settings, now=NOW + 30)
    assert len(d["strikes"]) == 1  # kept, not duplicated
    assert len(strikes.strikes_data(settings, now=NOW + 3700)["strikes"]) == 0  # past the hour
    assert strikes.strikes_data(settings, now=NOW + 20 + 359)["available"]
    assert not strikes.strikes_data(settings, now=NOW + 20 + 361)["available"]  # 6 min silent


def test_push_rejected_when_off_and_bad_body(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _push_client(monkeypatch, mode="off")
    r = client.post("/api/v1/strikes/ingest", json={"strikes": []})
    assert r.status_code == 404 and strikes.STORE.last_ok is None
    client = _push_client(monkeypatch)
    for bad in ({"strikes": "no"}, [1, 2]):
        assert client.post("/api/v1/strikes/ingest", json=bad).status_code == 400
    r = client.post("/api/v1/strikes/ingest", content=b"{not json")
    assert r.status_code == 400 and "not json" not in r.text
    assert strikes.STORE.last_ok is None


def test_push_token_accepted_or_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALMANAC_INGEST_TOKEN", "made-up-token")
    client = _push_client(monkeypatch)
    url, body = "/api/v1/strikes/ingest", {"strikes": []}
    assert client.post(url, json=body).status_code == 401
    assert client.post(url, json=body, headers={"X-Almanac-Token": "wrong"}).status_code == 401
    assert strikes.STORE.last_ok is None  # a refused push is no heartbeat
    ok = client.post(url, json=body, headers={"X-Almanac-Token": "made-up-token"})
    assert ok.json() == {"accepted": 0}
    bearer = client.post(url, json=body, headers={"Authorization": "Bearer made-up-token"})
    assert bearer.status_code == 200
