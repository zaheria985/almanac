"""Moon phase, computed locally (no outside service).

Phase angle from Meeus, Astronomical Algorithms (2nd ed.), chapter 48, low-precision terms:
good to about one percent of illumination, plenty for "13% waxing crescent".
"""

import math

SYNODIC_DAYS = 29.530588853


def _phase_angle(ts: float) -> tuple[float, float]:
    """(phase angle i in degrees, mean elongation D in degrees 0-360)."""
    jd = ts / 86400.0 + 2440587.5
    t = (jd - 2451545.0) / 36525.0
    d = (297.8501921 + 445267.1114034 * t) % 360.0
    m = (357.5291092 + 35999.0502909 * t) % 360.0
    mp = (134.9633964 + 477198.8675055 * t) % 360.0
    r = math.radians
    i = (
        180.0
        - d
        - 6.289 * math.sin(r(mp))
        + 2.100 * math.sin(r(m))
        - 1.274 * math.sin(r(2 * d - mp))
        - 0.658 * math.sin(r(2 * d))
        - 0.214 * math.sin(r(2 * mp))
        - 0.110 * math.sin(r(d))
    )
    return i, d


def phase(ts: float) -> dict[str, object]:
    """Illumination (0-1), waxing or waning, a phase name and the matching icon."""
    i, d = _phase_angle(ts)
    lit = (1.0 + math.cos(math.radians(i))) / 2.0
    waxing = d < 180.0
    if lit < 0.03:
        name, ic = "new moon", "moon-new"
    elif lit > 0.97:
        name, ic = "full moon", "moon-full"
    elif 0.45 <= lit <= 0.55:
        name, ic = (
            ("first quarter", "moon-first-quarter")
            if waxing
            else ("last quarter", "moon-last-quarter")
        )
    elif lit < 0.5:
        name = "waxing crescent" if waxing else "waning crescent"
        ic = "moon-waxing-crescent" if waxing else "moon-waning-crescent"
    else:
        name = "waxing gibbous" if waxing else "waning gibbous"
        ic = "moon-waxing-gibbous" if waxing else "moon-waning-gibbous"
    return {"illumination": round(lit, 3), "waxing": waxing, "name": name, "icon": ic}
