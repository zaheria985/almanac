"""The neutral defaults a new install starts from, and the settings that replaced home values."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from almanac import config
from almanac.app import create_app
from almanac.importer import load_map

from .conftest import TEST_ENV


def _neutral(monkeypatch: pytest.MonkeyPatch) -> config.Settings:
    for name in TEST_ENV:
        monkeypatch.delenv(name, raising=False)
    config.get_settings.cache_clear()
    return config.get_settings()


def test_defaults_carry_nothing_home_specific(monkeypatch: pytest.MonkeyPatch) -> None:
    _neutral(monkeypatch)
    for name in ("BLANKETS", "STREAMS", "TOWNS", "CALIBRATION", "STATION_START", "LATITUDE"):
        monkeypatch.setenv(f"ALMANAC_{name}", "")  # blank lines as in .env.example: defaults
    config.get_settings.cache_clear()
    s = config.get_settings()
    assert s.tz == "UTC" and s.cors_origins == [] and s.frame_ancestors == []
    assert s.blankets == [] and s.towns == [] and s.streams == []
    assert s.area_primary == "" and s.area_crosscheck == "" and s.station_start is None
    assert s.extra_temp1_label == "" and s.contact == ""
    assert not s.ingest_token.get_secret_value()


def test_zero_config_pages_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    _neutral(monkeypatch)
    client = TestClient(create_app())
    page = client.get("/api/v1/page").json()
    assert page["tz"] == "UTC" and page["streams"] == []  # the browser takes the zone from here
    assert page["night_window"]["limits"] == []  # no horses: no blanket thresholds
    assert page["past"]["normal"] is None  # no area station
    assert client.get("/api/v1/strikes").json()["towns"] == []
    past = (
        "header",
        "context",
        "records",
        "trends",
        "calendar",
        "rain-years",
        "normals",
        "station",
    )
    paths = ["/", "/past", "/api/v1/healthz", "/api/v1/notice", "/api/v1/page/chart"]
    for path in [*paths, *(f"/api/v1/past/{p}" for p in past)]:
        assert client.get(path).status_code < 500, path


def test_tz_reaches_the_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALMANAC_TZ", "America/Denver")
    config.get_settings.cache_clear()
    client = TestClient(create_app())
    assert client.get("/api/v1/page").json()["tz"] == "America/Denver"
    assert client.get("/api/v1/past/header").json()["tz"] == "America/Denver"


def test_towns_and_streams_are_parsed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALMANAC_TOWNS", '[{"name": "Springfield", "lat": "39.8", "lon": -89.65}]')
    monkeypatch.setenv(
        "ALMANAC_STREAMS",
        '[{"label": "Storm channel", "url": "https://example.com/live", "always": true}]',
    )
    config.get_settings.cache_clear()
    s = config.get_settings()
    assert s.towns == [{"name": "Springfield", "lat": 39.8, "lon": -89.65}]
    assert s.streams == [
        {"name": "Storm channel", "url": "https://example.com/live", "always": True}
    ]
    with pytest.raises(ValidationError):
        config.Settings(towns=[{"name": "Nowhere", "lat": 99, "lon": 0}])
    with pytest.raises(ValidationError):
        config.Settings(streams=[{"name": "x", "url": "javascript:alert(1)"}])


def test_import_map_file(tmp_path: Path) -> None:
    good = tmp_path / "map.json"
    good.write_text(json.dumps({"sensor.my_temp": ["out_temp", "°F"]}), encoding="utf-8")
    assert load_map(good) == {"sensor.my_temp": ("out_temp", "°F")}
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"sensor.x": ["not_a_value", ""]}), encoding="utf-8")
    with pytest.raises(ValueError):
        load_map(bad)
