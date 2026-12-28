"""The temperature chart's label placement (static/chart-labels.js), run under node when the
machine has it (the CI runner does; skipped elsewhere)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

LABELS_JS = Path(__file__).parents[1] / "src" / "almanac" / "static" / "chart-labels.js"

# A morning case: the low is the first point of the window, at the left edge, right on
# the freezing line, so the default spots of "low" and "32 freezing" are the same place.
HARNESS = """
const C = require(%s);
const L = 34, R = 404, Tp = 24, B = 310, y32 = 262;
const low = [40, 265], high = [398, 30];
const items = [
  {text: 'low 31° 9a', cands: C.aroundPoint(low[0], low[1], 'below')},
  {text: 'high 58° 2p', cands: C.aroundPoint(high[0], high[1], 'above')},
  {text: '32 freezing', cands: C.alongLine(y32, L, R)},
];
const obstacles = [low, high].map(p => ({x1: p[0] - 5, x2: p[0] + 5, y1: p[1] - 5, y2: p[1] + 5}));
const bounds = {x1: L + 2, x2: R - 2, y1: Tp - 12, y2: B - 2};
console.log(JSON.stringify({placed: C.placeLabels(items, bounds, obstacles), obstacles, bounds}));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_high_low_and_freezing_labels_never_overlap() -> None:
    script = HARNESS % json.dumps(str(LABELS_JS))
    out = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True,
                                    check=True).stdout)  # fmt: skip
    boxes = [p["box"] for p in out["placed"]]
    assert all(p is not None for p in out["placed"])

    def overlap(a: dict[str, float], b: dict[str, float]) -> bool:
        return min(a["x2"], b["x2"]) > max(a["x1"], b["x1"]) and min(a["y2"], b["y2"]) > max(
            a["y1"], b["y1"]
        )

    for i, a in enumerate(boxes):
        b = out["bounds"]  # inside the plot, so clear of the axis labels outside it
        assert (
            b["x1"] <= a["x1"] and a["x2"] <= b["x2"] and b["y1"] <= a["y1"] and a["y2"] <= b["y2"]
        )
        assert not any(overlap(a, o) for o in out["obstacles"])  # clear of both markers
        assert not any(overlap(a, c) for c in boxes[i + 1 :])
