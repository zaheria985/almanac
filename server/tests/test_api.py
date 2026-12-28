import asyncio
import time

import httpx
import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from fastapi.testclient import TestClient

from almanac import config
from almanac.app import create_app
from almanac.collector import poll_once
from almanac.db import get_engine
from almanac.models import metadata

from .conftest import gateway_fixture


def test_migrations_match_the_tables() -> None:
    with get_engine().connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), metadata) == []


def test_healthz_current_archive_and_daily(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALMANAC_GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("ALMANAC_COLLECTOR", "on")
    config.get_settings.cache_clear()
    settings = config.get_settings()
    client = TestClient(create_app())  # no "with": the polling loop is not started

    assert client.get("/api/v1/healthz").json()["status"] == "waiting"
    assert client.get("/api/v1/current").status_code == 404

    seen: list[str] = []

    def gateway(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.method} {request.url.path}")
        return httpx.Response(200, json=gateway_fixture())

    async def polls() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(gateway)) as http:
            now = time.time() - 900
            for i in range(10):  # ten polls a minute apart, ending five minutes ago
                await poll_once(http, settings, now=now + 60 * i)

    asyncio.run(polls())
    assert set(seen) == {"GET /get_livedata_info"}  # read-only

    health = client.get("/api/v1/healthz").json()
    assert health["database"] == "ok" and health["status"] in {"ok", "stale"}
    assert health["last_poll_age_s"] is not None

    current = client.get("/api/v1/current").json()
    assert current["values"]["out_temp"] == 61.0
    assert current["values"]["wind_dir"] == 200
    assert current["units"]["pressure_rel"] == "inHg"
    assert current["kinds"]["feels_like"] == "calculated"

    records = client.get("/api/v1/archive").json()["records"]
    assert records and records[0]["source"] == "station" and records[0]["interval_s"] == 300
    assert records[0]["out_temp"] == pytest.approx(61.0)

    days = client.get("/api/v1/daily").json()["days"]
    obs = days[-1]["obs"]
    assert obs["out_temp"]["max"] == 61.0 and obs["out_temp"]["avg"] == pytest.approx(61.0)
    assert obs["wind_speed"]["avg_dir"] == pytest.approx(200, abs=0.1)
    assert obs["wind_gust"]["max_dir"] == 200

    assert client.get("/api/v1/archive?from=2020-12-01&to=2020-11-01").status_code == 400
    assert client.get("/api/v1/daily?from=nonsense").status_code == 400
