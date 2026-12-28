"""How the past-weather page loads (static/past-load.js), run under node when the machine has it
(the CI runner does; skipped elsewhere)."""

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

LOAD_JS = Path(__file__).parents[1] / "src" / "almanac" / "static" / "past-load.js"

HARNESS = """
const P = require(%s);
let now = 0, day = 'a', up = true, asked = [], drawn = [], said = null;
const wait = {};
const page = P.make({
  url: t => t === 'day' ? 'day ' + day : t,
  get: u => {
    asked.push(u);
    if (!up) return Promise.reject(new Error('503'));
    return new Promise(ok => { wait[u] = ok; if (u !== 'day a') ok(u); });
  },
  draw: (t, d) => drawn.push(d), say: (at, e) => { said = [at, e && e.message]; }, now: () => now,
});
(async () => {
  const out = {};
  const slow = page.show('day');              // the first pick answers late
  day = 'b'; await page.show('day');
  wait['day a']('day a'); await slow;
  out.late = drawn.slice();
  await page.show('trends'); asked = [];
  now = 300; await page.tick(); out.early = asked.slice();
  now = 700; await page.tick(); out.hour = [asked.slice(), said];
  up = false; now = 1400;
  for (let i = 0; i < 5; i++) { await page.tick(); now += 60; }
  out.down = [asked.length, said];
  up = true; await page.tick(); out.back = said;
  console.log(JSON.stringify(out));
})();
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_late_answers_quiet_refresh_and_one_error() -> None:
    done = subprocess.run(
        ["node", "-e", HARNESS % json.dumps(str(LOAD_JS))], capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr
    out: dict[str, Any] = json.loads(done.stdout)
    assert out["late"] == ["day b"]
    assert out["early"] == [] and out["hour"] == [["trends"], [700, None]]
    assert out["down"] == [6, [700, "503"]]  # tried each minute, still dated by the old figures
    assert out["back"] == [1700, None]


def test_the_page_has_one_place_for_the_error() -> None:
    page = (LOAD_JS.parent / "past.html").read_text(encoding="utf-8")
    script = (LOAD_JS.parent / "past.js").read_text(encoding="utf-8")
    assert page.count('id="load-err"') == 1 and page.count('id="h-asof"') == 1
    assert page.index("past-load.js") < page.index("past.js")
    assert "insertAdjacentHTML" not in script


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_hourly_table_leaves_no_rain_out() -> None:
    """Every second hour, and the odd hours that had rain."""
    code = f"""
const {{ tableRows }} = require({json.dumps(str(LOAD_JS))});
const rows = [0, 0, null, 0.12, 0, 0.004, 0.3].map((rain, h) => ({{ h, rain }}));
console.log(JSON.stringify(tableRows(rows, r => r.h).map(r => r.h)));
"""
    done = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == [0, 2, 3, 4, 6]
    script = (LOAD_JS.parent / "past.js").read_text(encoding="utf-8")
    assert "PastLoad.tableRows(" in script
