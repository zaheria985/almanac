"""Pollen from the Kleenex pollen forecast.

The same upstream page Home Assistant's Kleenex Pollen Radar integration reads for the United
States (github.com/MarcoGos/kleenex_pollenradar, api.py, ``GetPollenContentNACity``): an HTML
fragment with one slide per day (today and four more), each holding the overall pollen level and
the tree, grass and weed level and count. No account or key; only ALMANAC_POLLEN_PLACE (a town
or ZIP code, as the Home Assistant Kleenex integration uses) and a generic User-Agent are sent.

Fetched every ALMANAC_POLLEN_INTERVAL (sooner again after a failure) and stored in
forecast_fetch as kind "pollen" in parsed form, without the place or the position the page also
carries. A page whose layout no longer parses is stored as a failed fetch, so the card can say
"pollen unavailable since ..." while the rest of the app carries on.
"""

import asyncio
import json
import logging
import re
import time
from datetime import date, datetime
from typing import Any

import httpx

from .config import Settings
from .forecast import USER_AGENT, freshness, save, save_failure

log = logging.getLogger("almanac.pollen")

URL = "https://www.kleenex.com/api/sitecore/Pollen/GetPollenContentNACity"
RETRY_AFTER = 1800  # seconds before trying again after a failed fetch

KINDS = (("tree", "Trees"), ("grass", "Grass"), ("weed", "Weeds"))
LEVELS = {"low": "Low", "moderate": "Moderate", "high": "High", "very-high": "Very high"}
# Kleenex's own count limits between its levels (the integration's determine_level_by_count),
# used only to size the bars: each level is a quarter of the bar.
LIMITS = {"tree": (95, 207, 703), "grass": (29, 60, 341), "weed": (20, 77, 266)}

_DAY = re.compile(r'<p class="date-heading">([^<]*)</p>')
_OVERALL = re.compile(r'class="circle-chart-level">\s*([^<]*?)\s*<')
_MONTHS = {m: i for i, m in enumerate(
    ("january", "february", "march", "april", "may", "june", "july", "august", "september",
     "october", "november", "december"), start=1)}  # fmt: skip


def level_key(word: str | None) -> str | None:
    """The source's level ("low", "Very High", "very-high") as a key of LEVELS, or None."""
    if not word:
        return None
    key = "-".join(word.strip().lower().replace("_", " ").replace("-", " ").split())
    return key if key in LEVELS else None


def level_word(key: str | None) -> str | None:
    return LEVELS.get(key or "")


def bar_pct(kind: str, ppm: int | None) -> float:
    """Bar width in percent: a quarter per Kleenex level, linear within it."""
    if not ppm or ppm <= 0:
        return 0.0
    lo = 0
    for i, hi in enumerate(LIMITS[kind]):
        if ppm <= hi:
            return round(25.0 * i + 25.0 * (ppm - lo) / (hi - lo), 1)
        lo = hi
    return 100.0


def _day_date(heading: str, today: date) -> date:
    """'<place> | Sunday December 13' -> the date, in the year that keeps it near today."""
    words = heading.split("|")[-1].split()
    month, day = _MONTHS[words[-2].lower()], int(words[-1])
    best = None
    for year in (today.year - 1, today.year, today.year + 1):
        try:
            d = date(year, month, day)
        except ValueError:
            continue
        if best is None or abs((d - today).days) < abs((best - today).days):
            best = d
    if best is None:
        raise ValueError(f"no such day: {heading!r}")
    return best


def parse(html: str, today: date) -> dict[str, Any]:
    """The days in a Kleenex pollen page. Raises ValueError when the layout is not the expected
    one, so a changed page is recorded as a failure and never as made-up numbers."""
    if "pollen-tracker" not in html:
        raise ValueError("layout changed: no pollen-tracker block")
    marks = list(_DAY.finditer(html))
    if not marks:
        raise ValueError("layout changed: no day headings")
    days = []
    for i, m in enumerate(marks):
        block = html[m.end() : marks[i + 1].start() if i + 1 < len(marks) else len(html)]
        overall = _OVERALL.search(block)
        entry: dict[str, Any] = {
            "date": _day_date(m.group(1), today).isoformat(),
            "overall": level_key(overall.group(1)) if overall else None,
        }
        for kind, risk in KINDS:
            lv = re.search(rf'data-id="{risk}RiskData"[^>]*value="([^"]*)"', block)
            ppm = re.search(rf'class="ppm-level {kind}-ppm">\s*(\d+)\s*PPM', block, re.I)
            entry[kind] = {
                "level": level_key(lv.group(1)) if lv else None,
                "ppm": int(ppm.group(1)) if ppm else None,
            }
        if entry["overall"] is None and all(entry[k]["level"] is None for k, _ in KINDS):
            raise ValueError(f"layout changed: no levels for {entry['date']}")
        days.append(entry)
    return {"days": days}


async def fetch(client: httpx.AsyncClient, settings: Settings, now: int | None = None) -> bool:
    """Fetch, parse and store one pollen forecast. Never raises; True when it worked."""
    ts = int(time.time()) if now is None else now
    status = 0
    try:
        response = await client.get(
            URL, params={"city": settings.pollen_place}, headers={"User-Agent": USER_AGENT}
        )
        status = response.status_code
        if status != 200:
            raise ValueError(f"HTTP {status}")
        parsed = parse(response.text, datetime.fromtimestamp(ts, settings.zone).date())
    except Exception as exc:  # any failure is recorded; the app keeps running
        msg = f"{type(exc).__name__}: {exc}"
        if status == 200:  # answered, but not parsed: never stored as a good (200) row
            msg, status = f"HTTP 200, not parsed: {msg}", 0
        await save_failure("pollen", URL, ts, status, msg)
        log.warning("pollen fetch failed: %s", msg[:200])
        return False
    body = json.dumps(parsed, separators=(",", ":"))
    try:
        await asyncio.to_thread(save, "pollen", URL, ts, 200, body, True)
    except Exception as exc:  # a full disk or a locked database: try again later
        log.warning("the pollen forecast could not be saved: %s", exc)
        return False
    return True


def _view(day: dict[str, Any] | None) -> dict[str, Any] | None:
    if day is None:
        return None
    out: dict[str, Any] = {"date": day["date"], "overall": level_word(day.get("overall"))}
    out["overall_key"] = day.get("overall")
    for kind, _ in KINDS:
        k = day.get(kind) or {}
        out[kind] = {
            "level": level_word(k.get("level")),
            "key": k.get("level"),
            "ppm": k.get("ppm"),
            "bar": bar_pct(kind, k.get("ppm")),
        }
    return out


def page_part(
    rows: list[tuple[int, Any]], status: dict[str, Any], now: int, settings: Settings
) -> dict[str, Any]:
    """The pollen card from the recent good fetches (newest first), with the newest one's
    freshness. Past the unavailable limit, or with no fetch at all, no levels are sent.

    Kleenex rolls its page over to the next day in the (US Central) evening, hours before local
    midnight, so the newest fetch may have no slide for today: today's level then comes from the
    newest fetch that has one (it is still today's forecast). With no fetch holding today, the
    first coming day the source does have is sent as ``ahead``, labelled, instead of nothing."""
    st = status.get("pollen", {})
    ok_ts = rows[0][0] if rows else None
    state = freshness(
        ok_ts, st.get("error_ts"), now, settings.pollen_old_after, settings.pollen_unavailable_after
    )
    out: dict[str, Any] = {"state": state, "configured": bool(settings.pollen_place)}
    out["today"] = out["tomorrow"] = out["ahead"] = None
    if not rows or state["state"] == "unavailable":
        return out
    today = datetime.fromtimestamp(now, settings.zone).date()
    tomorrow = date.fromordinal(today.toordinal() + 1)

    def newest(day: date) -> dict[str, Any] | None:
        for _, body in rows:
            for d in body.get("days", []):
                if d.get("date") == day.isoformat():
                    found: dict[str, Any] = d
                    return found
        return None

    out["today"] = _view(newest(today))
    out["tomorrow"] = _view(newest(tomorrow))
    if out["today"] is None:
        coming = sorted(
            (d for d in rows[0][1].get("days", []) if d.get("date", "") > today.isoformat()),
            key=lambda d: d["date"],
        )
        if coming:
            ahead = _view(coming[0])
            assert ahead is not None
            when = date.fromisoformat(ahead["date"])
            ahead["label"] = "tomorrow" if when == tomorrow else when.strftime("%A")
            out["ahead"] = ahead
    return out


def ticker_line(part: dict[str, Any]) -> str | None:
    """'POLLEN TREE — HIGH' when today's level is high or very high (overall or by kind)."""
    t = part.get("today")
    if not t or part["state"]["state"] == "unavailable":
        return None
    high = ("high", "very-high")
    kinds = [k.upper() for k, _ in KINDS if t[k]["key"] in high]
    keys = [t[k]["key"] for k, _ in KINDS] + [t["overall_key"]]
    if not kinds and t["overall_key"] not in high:
        return None
    worst = "very-high" if "very-high" in keys else "high"
    return "POLLEN " + (", ".join(kinds) + " " if kinds else "") + "— " + LEVELS[worst].upper()


async def run_forever(settings: Settings) -> None:  # pragma: no cover - the endless loop
    async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
        while True:
            ok = await fetch(client, settings)
            await asyncio.sleep(settings.pollen_interval if ok else RETRY_AFTER)
