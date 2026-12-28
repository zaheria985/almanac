import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from almanac import config, db
from almanac.migrate import upgrade_to_head

FIXTURES = Path(__file__).parent / "fixtures"

# A made-up home for the tests: the app's own defaults are neutral (no horses, no area
# stations, UTC), so the tests set what they exercise. Station ids and all weather are invented.
PRIMARY, CROSSCHECK = "USC00999991", "USC00999992"
TEST_ENV = {
    "ALMANAC_TZ": "America/Chicago",
    "ALMANAC_STATION_START": "2020-12-04",
    "ALMANAC_BLANKETS": json.dumps(
        [
            {"horses": "Pony A, Pony B", "below": [[20, "300 g"], [35, "200 g"]]},
            {"horses": "Pony C", "below": [[20, "200 g"], [35, "sheet"]]},
        ]
    ),
    "ALMANAC_AREA_PRIMARY": PRIMARY,
    "ALMANAC_AREA_PRIMARY_NAME": "Example Primary Station",
    "ALMANAC_AREA_CROSSCHECK": CROSSCHECK,
    "ALMANAC_AREA_CROSSCHECK_NAME": "Example Second Station",
}


@pytest.fixture(autouse=True)
def fresh_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Every test gets its own migrated database in a temporary folder."""
    monkeypatch.setenv("ALMANAC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ALMANAC_COLLECTOR", "off")
    for name, value in TEST_ENV.items():
        monkeypatch.setenv(name, value)
    config.get_settings.cache_clear()
    db.set_engine(None)
    upgrade_to_head()
    yield
    db.get_engine().dispose()
    db.set_engine(None)
    config.get_settings.cache_clear()


def gateway_fixture() -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / "gw2000b_livedata.json").read_text())
    return data


def payload(
    temp: float = 50.0,
    humidity: float = 60,
    wind: float = 0.0,
    gust: float = 0.0,
    direction: float = 0,
    counter: float = 0.0,
    pressure: float = 29.80,
) -> dict[str, Any]:
    """A small get_livedata_info answer in the gateway's own shape."""
    return {
        "common_list": [
            {"id": "0x02", "val": f"{temp}", "unit": "F"},
            {"id": "0x07", "val": f"{humidity}%"},
            {"id": "0x0B", "val": f"{wind} mph"},
            {"id": "0x0C", "val": f"{gust} mph"},
            {"id": "0x0A", "val": f"{direction}"},
        ],
        "piezoRain": [
            {"id": "0x0E", "val": "0.00 in/Hr"},
            {"id": "0x14", "val": f"{counter} in"},
        ],
        "wh25": [{"intemp": "68.0", "unit": "F", "inhumi": "45%", "abs": f"{pressure} inHg"}],
    }
