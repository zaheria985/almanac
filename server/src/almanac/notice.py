"""The kitchen notice (the design notes, Approved kitchen notice; mockup
almanac-kitchen-notice-v1.png): GET /api/v1/notice, a small read-only answer Home Assistant
polls about once a minute to show or hide the strip above its bottom bar.

What raises it (the spec's notice rule, DESIGN.md decision 4): a Weather Service warning for
the home point (the same alerts that switch the weather page to the special display:
warnings, emergencies, anything rated Extreme; watches, advisories and statements do not), or
any yard warning the page's YOUR YARD box shows, except "station not heard" (a station
problem, not weather). A Weather Service alert wins over a yard warning (red over blue).
It clears by itself when the page's lists clear. Nothing is sent anywhere: Home Assistant
asks, the app answers.
"""

from datetime import datetime
from typing import Any

from . import special
from .config import Settings

NOT_WEATHER = {"station"}  # yard warning keys that never raise the kitchen notice


def _until(ts: int | None, now: int, settings: Settings) -> str | None:
    """'4:15 PM', or 'Sun 4:15 PM' when it ends on another day."""
    if ts is None:
        return None
    d = datetime.fromtimestamp(ts, settings.zone)
    clock = d.strftime("%I:%M %p").lstrip("0")
    if d.date() != datetime.fromtimestamp(now, settings.zone).date():
        clock = d.strftime("%a ") + clock
    return clock


def notice_state(page: dict[str, Any], now: int, settings: Settings) -> dict[str, Any]:
    """The notice from a /api/v1/page answer: state none / yard / area, best item first."""
    items: list[dict[str, Any]] = []
    active = (page.get("alerts") or {}).get("active") or []
    for a in sorted((a for a in active if special.triggers(a)), key=special._rank):
        event = str(a.get("event") or "Weather Service alert")
        until = _until(a.get("ends"), now, settings)
        items.append(
            {
                "kind": "area",
                "text": f"{event} until {until}" if until else event,
                "severity": a.get("severity") or "Unknown",
                "until": until,
                "ends": a.get("ends"),
            }
        )
    order = {"severe": 0, "warning": 1, "notice": 2}
    yard = [w for w in page.get("yard_warnings") or [] if w.get("key") not in NOT_WEATHER]
    for w in sorted(yard, key=lambda w: order.get(str(w.get("level")), 3)):
        items.append(
            {"kind": "yard", "text": w["text"], "severity": w["level"], "until": None, "ends": None}
        )
    state = items[0]["kind"] if items else "none"
    return {
        "state": state,
        "text": items[0]["text"] if items else "",
        "count": len(items),
        "items": items,
        "ts": now,
    }
