"""The dashboard notice: GET /api/v1/notice, a small read-only answer Home Assistant can poll
about once a minute to show or hide a strip on a dashboard.

What raises it: a Weather Service warning for
the home point (the same alerts that switch the weather page to the special display:
warnings, emergencies, anything rated Extreme; watches, advisories and statements do not), or
any yard warning the page's YOUR YARD box shows, except "station not heard" (a station
problem, not weather). A Weather Service alert wins over a yard warning (red over blue).
It clears by itself when the page's lists clear. Nothing is sent anywhere: Home Assistant
asks, the app answers.

``alerts`` and ``forecast`` say whether the app could look at all: with either down, "none" means
"nothing known", not "nothing there". They never raise the notice.
"""

from datetime import datetime
from typing import Any

from . import special
from .config import Settings

NOT_WEATHER = {"station"}  # yard warning keys that never raise the dashboard notice


def _when(ts: int | None, now: int, settings: Settings) -> str | None:
    """'4:15 PM', or 'Sun 4:15 PM' on another day."""
    if ts is None:
        return None
    d = datetime.fromtimestamp(ts, settings.zone)
    clock = d.strftime("%I:%M %p").lstrip("0")
    if d.date() != datetime.fromtimestamp(now, settings.zone).date():
        clock = d.strftime("%a ") + clock
    return clock


def _source(state: dict[str, Any] | None, on: bool) -> dict[str, Any]:
    """How fresh a Weather Service answer is: ok, old, unavailable, or off (not set up)."""
    s = state or {}
    word = s.get("state") or "unavailable"
    return {"state": word if on else "off", "last_ok_ts": s.get("last_ok_ts")}


def notice_state(page: dict[str, Any], now: int, settings: Settings) -> dict[str, Any]:
    """The notice from a /api/v1/page answer: state none / yard / area, best item first."""
    items: list[dict[str, Any]] = []
    active = (page.get("alerts") or {}).get("active") or []
    for a in sorted((a for a in active if special.triggers(a)), key=special._rank):
        event = str(a.get("event") or "Weather Service alert")
        until = _when(a.get("ends"), now, settings)
        onset = a.get("onset")
        later = onset if onset and onset > now else None  # it is out, but not in force yet
        start = datetime.fromtimestamp(later, settings.zone) if later else None
        text = event
        if start:  # always with the day
            text += start.strftime(" from %a ") + start.strftime("%I:%M %p").lstrip("0")
        if until:
            text += f" until {until}"
        items.append(
            {
                "kind": "area",
                "text": text,
                "severity": a.get("severity") or "Unknown",
                "until": until,
                "ends": a.get("ends"),
                "starts": later,
            }
        )
    order = {"severe": 0, "warning": 1, "notice": 2}
    yard = [w for w in page.get("yard_warnings") or [] if w.get("key") not in NOT_WEATHER]
    for w in sorted(yard, key=lambda w: order.get(str(w.get("level")), 3)):
        yard_item = {"kind": "yard", "text": w["text"], "severity": w["level"]}
        items.append({**yard_item, "until": None, "ends": None, "starts": None})
    state = items[0]["kind"] if items else "none"
    return {
        "state": state,
        "text": items[0]["text"] if items else "",
        "count": len(items),
        "items": items,
        "alerts": _source((page.get("alerts") or {}).get("state"), settings.forecast_enabled),
        "forecast": _source((page.get("forecast") or {}).get("state"), settings.forecast_enabled),
        "ts": now,
    }
