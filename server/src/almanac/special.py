"""The special (storm) display on the weather page (the design notes, The special weather display;
mockup almanac-special-display-v2-desktop.png). Pure functions; page.py adds the result to
/api/v1/page as ``special``.

Which alerts switch the page (builder's choice; the spec says "a Weather Service
warning" without a list): an active Weather Service alert for the home point whose event is a
Warning or an Emergency (Tornado Warning, Severe Thunderstorm Warning, Flash Flood Warning,
Winter Storm Warning, ...), or any alert the Weather Service rates Extreme. Watches, advisories
and statements do not. It ends when no such alert is in force any more: the Weather Service
stops listing it (checked every 5 minutes) or its end time passes. Yard warnings never switch
it; they stay in their own labelled box.

Test mode: only ``?storm=test`` on the page (sent on to the API as ``storm=test``) adds one
sample alert, labelled "TEST - not a real alert" everywhere it shows. Nothing is sent anywhere:
the display is silent.
"""

import re
from typing import Any

TEST_LABEL = "TEST - not a real alert"
TEST_ID = "almanac-test-alert"
_SEVERITY = {"Extreme": 0, "Severe": 1, "Moderate": 2, "Minor": 3}
# the order the banner prefers when several warnings are in force at once
_FIRST = ("tornado", "extreme wind", "severe thunderstorm", "flash flood", "hurricane")
ICONS = (  # banner icon by event words (Material Design Icons in the bundled font)
    ("tornado", "weather-tornado"),
    ("hurricane", "weather-hurricane"),
    ("tropical", "weather-hurricane"),
    ("thunder", "weather-lightning"),
    ("flood", "home-flood"),
    ("wind", "weather-windy"),
    ("winter", "weather-snowy-heavy"),
    ("blizzard", "weather-snowy-heavy"),
    ("ice", "weather-snowy-rainy"),
    ("freeze", "snowflake-alert"),
    ("chill", "snowflake-alert"),
    ("heat", "sun-thermometer"),
    ("fire", "fire-alert"),
)


def triggers(alert: dict[str, Any]) -> bool:
    """True for an alert that switches the weather page to the special display."""
    if (alert.get("status") or "Actual") != "Actual":  # tests and exercises never do
        return False
    event = str(alert.get("event") or "").strip().lower()
    return (
        event.endswith(" warning")
        or event.endswith(" emergency")
        or alert.get("severity") == "Extreme"
    )


def _rank(alert: dict[str, Any]) -> tuple[int, int, int]:
    event = str(alert.get("event") or "").lower()
    first = next((i for i, w in enumerate(_FIRST) if w in event), len(_FIRST))
    return (_SEVERITY.get(str(alert.get("severity")), 4), first, alert.get("ends") or 2**40)


def instruction_line(alert: dict[str, Any]) -> str | None:
    """The first sentence of the Weather Service's instruction text (the banner's one line)."""
    text = " ".join(str(alert.get("instruction") or "").split())
    if not text:
        return None
    m = re.match(r"(.+?[.!])(\s|$)", text)
    line = m.group(1) if m else text
    return line if len(line) <= 160 else line[:157].rstrip() + "..."


def icon(event: str) -> str:
    e = event.lower()
    return next((ic for word, ic in ICONS if word in e), "alert")


def test_alert(now: int, place: str | None) -> dict[str, Any]:
    """The labelled sample alert for ?storm=test. Its times are real; nothing else is."""
    return {
        "id": TEST_ID,
        "event": "Tornado Warning",
        "severity": "Extreme",
        "status": "Actual",
        "headline": f"{TEST_LABEL}. This is how a warning will look on this page.",
        "description": f"{TEST_LABEL}.\n\nThis sample shows where the Weather Service's full "
        "text will appear during a real warning. The station readings, the forecast and the "
        "radar on this page are real.",
        "instruction": f"{TEST_LABEL}. During a real warning, the Weather Service's "
        "instruction appears here.",
        "area": place or "Home",
        "onset": now - 10 * 60,
        "ends": now + 45 * 60,
        "test": True,
    }


def special_part(
    active: list[dict[str, Any]], now: int, place: str | None, test: bool = False
) -> dict[str, Any]:
    """The alerts that switch the page, best first, each with its banner icon and one line.
    Each alert's ``keys`` are its id and the ids of the earlier versions it updates: the page
    remembers them when someone goes back to the normal page, and switches again only for an
    alert none of whose keys it remembers (a NEW alert, not an update of one already seen)."""
    alerts = sorted((a for a in active if triggers(a)), key=_rank)
    if test:
        alerts = [test_alert(now, place), *alerts]
    shown = [
        {
            **a,
            "icon": icon(str(a.get("event") or "")),
            "line": instruction_line(a),
            "keys": [a["id"], *(a.get("references") or [])],
        }
        for a in alerts
    ]
    return {"active": bool(shown), "test": test, "alerts": shown}


def last_hour(points: list[tuple[int, dict[str, Any]]], now: int, step: int = 300) -> list[Any]:
    """The last 60 minutes in 5-minute steps: the highest gust and rain rate the station measured
    in each step (None for a step with no reading). Oldest first, the step ending now last."""
    out = []
    for k in range(12):
        end = now - (11 - k) * step
        vals = [v for t, v in points if end - step < t <= end]
        g = [v["wind_gust"] for v in vals if v.get("wind_gust") is not None]
        r = [v["rain_rate"] for v in vals if v.get("rain_rate") is not None]
        out.append({"ts": end, "gust": max(g) if g else None, "rain_rate": max(r) if r else None})
    return out
