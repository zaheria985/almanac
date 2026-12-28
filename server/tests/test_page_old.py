"""What the weather page itself says when something is old or missing: static/weather.js run under
node with a pretend browser, clock and server (page_dom.js)."""

import json
import re
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from almanac import collector, config, page
from almanac.db import set_state, write_conn
from almanac.forecast import save
from almanac.store import store_reading

from .conftest import payload

DOM_JS = Path(__file__).with_name("page_dom.js")
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def run_page(now: int, script: str) -> Any:
    """Open the page on the app's own answer for ``now``; ``script`` fills ``out``."""
    settings = config.get_settings()
    data = {"page": page.page_data(settings, now), "chart": page.chart_data(settings, "24h", now)}
    code = f"""
const fs = require('fs'), {{ start }} = require({json.dumps(str(DOM_JS))});
const d = JSON.parse(fs.readFileSync(0, 'utf8')), out = {{}};
(async () => {{
  const T = start(d.page, d.chart); await T.settle();
  {script}
  console.log(JSON.stringify(out));
}})().catch(e => {{ console.error(e); process.exit(1); }});
"""
    done = subprocess.run(["node", "-e", code], input=json.dumps(data), capture_output=True,
                          text=True, encoding="utf-8", timeout=60)  # fmt: skip
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def alert(event: str, now: int, ends: int | None, **kw: object) -> dict:
    return {"id": event, "event": event, "severity": "Extreme", "status": "Actual",
            "ends": ends, **kw}  # fmt: skip


def heard(now: int, alerts: list[dict] | None = None, drop: int = 0) -> None:
    """The station and the Weather Service's alerts both answered just now. ``drop``: for so many
    minutes the gateway's answer came without the outdoor sensors (the rain gauge still in it)."""
    settings = config.get_settings()
    with write_conn() as conn:
        for k in range(drop + 1, -1, -1):
            body = payload(temp=41 + k % 2)
            if k < drop:
                body["common_list"] = []
            store_reading(conn, body, now - 5 - 60 * k, settings)
        set_state(conn, "last_poll", {"ok_ts": now - 5})
        set_state(conn, "fetch_status", {"alerts": {"ok_ts": now}})
    save("alerts", "u", now, 200, json.dumps(alerts or []), True)


NOW = int(datetime(2020, 12, 24, 18, tzinfo=UTC).timestamp())  # Thursday noon in Chicago


@needs_node
def test_no_answer_greys_the_page_and_names_almanac_not_the_station() -> None:
    heard(NOW)
    out = run_page(NOW, """
  const see = k => { out[k] = { upd: T.text('h-upd'), old: T.body.classList.contains('old') }; };
  see('fresh');
  T.chartMode = '500'; await T.tick(61000); see('chart');
  out.chart.note = T.text('c-note');
  T.chartMode = 'ok'; T.mode = 'hang'; await T.tick(85000); see('hang');
  T.mode = 'ok'; await T.tick(61000); see('back');
  T.mode = '401'; await T.tick(61000); see('signin');
  T.mode = 'ok'; await T.tick(61000); T.sleep(8 * 3600e3); await T.tick(5000); see('woke');
  T.fire('visibilitychange'); await T.settle(); see('awake');
""")  # fmt: skip
    assert out["fresh"] == {"upd": "updated 5 s ago", "old": False}
    assert not out["chart"]["old"] and out["chart"]["note"].startswith("chart from Thu ")
    assert out["hang"]["old"] and out["hang"]["upd"].startswith("Almanac not answering since Thu ")
    assert not out["back"]["old"]
    assert out["signin"]["old"] and out["signin"]["upd"].endswith("Sign in again")
    assert out["woke"]["old"] and out["woke"]["upd"].startswith("last update Thu ")
    assert not out["awake"]["old"]


@needs_node
def test_a_warning_goes_at_its_end_time_even_when_almanac_does_not_answer() -> None:
    heard(NOW, [alert("Tornado Warning", NOW, NOW + 600)])
    out = run_page(NOW, """
  const see = k => { out[k] = { storm: T.body.classList.contains('sp-on'), area: T.text('w-area'),
    ticker: T.text('ticker-track'), line: T.text('sp-old'), banner: T.text('sp-banner') }; };
  see('before');
  T.mode = 'gone'; await T.tick(300000); see('during');
  await T.tick(320000); see('ended');
""")  # fmt: skip
    assert out["before"]["storm"] and out["before"]["line"] is None
    assert out["during"]["storm"] and "Almanac not answering since Thu" in out["during"]["line"]
    assert "TORNADO WARNING" in out["during"]["banner"]
    ended = out["ended"]
    assert not ended["storm"] and "TORNADO" not in ended["ticker"].upper()
    assert "Tornado" not in ended["area"] and "No active alerts" not in ended["area"]
    assert "Alerts unavailable since" in ended["area"]


@needs_node
def test_silent_outdoor_sensors_are_named_though_the_gateway_answers() -> None:
    heard(NOW, drop=20)
    data = page.page_data(config.get_settings(), NOW)
    assert data["stale"]["stale"] and data["stale"]["why"] == "outdoor"
    assert data["stale"]["last_ok_ts"] == NOW - 5 - 20 * 60
    assert data["yard_warnings"][0]["text"].startswith("Outdoor sensors not heard since ")
    assert any("OUTDOOR SENSORS NOT HEARD" in s for s in data["ticker"]["lines"])
    out = run_page(NOW, "out.upd = T.text('h-upd'); out.rain = T.text('r-now');")
    assert out["upd"].startswith("outdoor sensors not heard since ") and out["rain"] == "—"


def test_readings_that_cannot_be_saved_are_not_blamed_on_the_station(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    heard(NOW - 3600)
    saving = SimpleNamespace(failing_since=NOW - 3540)
    monkeypatch.setattr(collector, "saving", saving, raising=False)
    data = page.page_data(config.get_settings(), NOW)
    assert data["stale"]["stale"] and data["stale"]["why"] == "saving"
    assert data["stale"]["since"] == NOW - 3540 and data["current"]["raining"] is None
    assert data["yard_warnings"][0]["text"].startswith("Almanac cannot save readings since ")


@needs_node
def test_the_area_box_and_storm_display_say_when_a_later_warning_starts() -> None:
    heard(NOW, [alert("Winter Storm Warning", NOW, NOW + 40 * 3600, onset=NOW + 20 * 3600)])
    out = run_page(
        NOW, "['w-area', 'sp-banner', 'sp-track'].forEach(i => { out[i] = T.text(i); });"
    )
    assert all(re.search(r"(?i)winter storm warning from fri \d+:00 am until sat", s)
               for s in out.values()), out  # fmt: skip


@needs_node
def test_the_storm_display_has_the_tonight_cards_own_lines_and_the_way_back() -> None:
    heard(NOW, [alert("Freeze Warning", NOW, NOW + 20 * 3600)])
    hours = [{"start": NOW + k * 3600, "end": NOW + (k + 1) * 3600, "temp": 22, "wind": 8, "rh": 70,
              "pop": 0, "short": "Clear", "day": False, "dewpoint": 15, "wind_dir": "N"}
             for k in range(30)]  # fmt: skip
    save("hourly", "u", NOW, 200, json.dumps({"updated": NOW, "periods": hours}), True)
    out = run_page(NOW, """
  out.storm = T.body.classList.contains('sp-on'); out.card = T.lines('tonight');
  out.sp = T.lines('sp-tonight'); out.banner = T.text('sp-banner');
""")  # fmt: skip
    assert out["storm"] and "back to normal page" in out["banner"]
    assert out["sp"] == out["card"] and len(out["sp"]) == 3  # frost risk and two groups of horses
    assert out["sp"][0].startswith("Frost risk") and "200 g" in out["sp"][1]


@needs_node
def test_rain_bar_labels_are_short_enough_for_neighbours() -> None:
    """Two rainy days in a row ran together as "0.0040.03" at a large text size."""
    heard(NOW)
    out = run_page(NOW, """
  const four = T.page.rain.bars.slice(-4);
  four.forEach((x, i) => { x.rain = [0.004, 0.03, 1.25, 0][i]; });
  await T.tick(61000);
  const found = T.el('rbars').innerHTML.matchAll(/font-weight="700">([^<]*)</g);
  out.labels = [...found].map(m => m[1]);
""")  # fmt: skip
    assert out["labels"][-3:] == [".004", ".03", "1.25"]
