"""The special (storm) display: which alerts switch the page, when it ends, the test mode, and
"back to the normal page" holding until a new alert (static/special-rules.js, under node)."""

import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from almanac import nws, special
from almanac.app import create_app
from almanac.forecast import save

RULES_JS = Path(__file__).parents[1] / "src" / "almanac" / "static" / "special-rules.js"


def alert(event: str, severity: str = "Severe", ends: int | None = None, **kw: object) -> dict:
    return {"id": event, "event": event, "severity": severity, "ends": ends, **kw}


def test_warnings_and_extreme_alerts_switch_the_page_watches_and_advisories_do_not() -> None:
    assert special.triggers(alert("Tornado Warning", "Extreme"))
    assert special.triggers(alert("Severe Thunderstorm Warning"))
    assert special.triggers(alert("Flash Flood Emergency"))
    assert special.triggers(alert("Some Statement", "Extreme"))
    assert not special.triggers(alert("Tornado Watch"))
    assert not special.triggers(alert("Wind Advisory", "Moderate"))
    assert not special.triggers(alert("Tornado Warning", status="Test"))
    part = special.special_part([alert("Wind Advisory"), alert("Flood Warning"),
                                 alert("Tornado Warning", "Extreme")], 0, None)  # fmt: skip
    assert [a["event"] for a in part["alerts"]] == ["Tornado Warning", "Flood Warning"]


def test_it_ends_when_the_warning_ends() -> None:
    now = 1_000_000
    alerts = [alert("Tornado Warning", "Extreme", ends=now + 600)]
    assert special.special_part(nws.active_alerts(alerts, now), now, None)["active"]
    later = now + 601
    assert not special.special_part(nws.active_alerts(alerts, later), later, None)["active"]


def test_test_alert_only_with_the_parameter_and_labelled() -> None:
    now = int(time.time())
    # a real advisory in force: not a warning, so no switch
    save("alerts", "u", now, 200, json.dumps([alert("Wind Advisory", ends=now + 3600)]), True)
    client = TestClient(create_app())
    plain = client.get("/api/v1/page").json()
    assert plain["special"] == {"active": False, "test": False, "alerts": []}
    test = client.get("/api/v1/page?storm=test").json()
    a = test["special"]["alerts"][0]
    assert test["special"]["active"] and a["test"] and special.TEST_LABEL in a["headline"]
    assert special.TEST_LABEL in a["line"]
    # the sample never reaches the real alerts or the normal ticker
    assert [x["event"] for x in test["alerts"]["active"]] == ["Wind Advisory"]
    assert not any("TEST" in line for line in test["ticker"]["lines"])
    html = client.get("/").text
    assert 'id="special"' in html and "special-rules.js" in html
    assert client.get("/static/special-rules.js").status_code == 200


HARNESS = """
const R = require(%s);
const a = {id: 'A', keys: ['A']}, a2 = {id: 'A2', keys: ['A2', 'A']}, b = {id: 'B', keys: ['B']};
let d = R.dismiss([a]);
const out = {};
out.same = R.decide([a], d).show;             // still the same warning: stays on the normal page
out.update = R.decide([a2], d).show;          // an update of it (new id, refers to A): stays
d = R.decide([a2], d).dismissed;
out.fresh = R.decide([a2, b], d).show;        // a NEW warning: switches again
out.none = R.decide([], d);                   // all ended: nothing remembered
out.first = R.decide([a], []).show;
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_back_to_normal_holds_until_a_new_alert() -> None:
    script = HARNESS % json.dumps(str(RULES_JS))
    out = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True,
                                    check=True).stdout)  # fmt: skip
    assert out == {"same": False, "update": False, "fresh": True,
                   "none": {"show": False, "dismissed": []}, "first": True}  # fmt: skip
