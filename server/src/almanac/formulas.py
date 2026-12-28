"""Derived values, each a small pure function with its published source named.

Units are °F, mph and percent. A missing input gives None: a value Almanac cannot stand behind
is left blank, never guessed (the design notes, Scope, rule 2). Formulas are implemented from the
published references below; WeeWX (GPLv3) was read only to choose them, its code is not copied.
"""

import math


def f_to_c(t: float) -> float:
    return (t - 32.0) * 5.0 / 9.0


def c_to_f(t: float) -> float:
    return t * 9.0 / 5.0 + 32.0


def dewpoint_f(t_f: float | None, rh: float | None) -> float | None:
    """Dew point by the Magnus formula with constants a = 17.27, b = 237.7 °C
    (Tetens 1930 / Murray 1967 form; see Lawrence 2005, "The relationship between relative
    humidity and the dewpoint temperature in moist air", BAMS 86, 225-233, eq. 6).
    Relative humidity of 0 has no dew point."""
    if t_f is None or rh is None or rh <= 0 or rh > 100:
        return None
    a, b = 17.27, 237.7
    t_c = f_to_c(t_f)
    gamma = math.log(rh / 100.0) + a * t_c / (b + t_c)
    return c_to_f(b * gamma / (a - gamma))


def wind_chill_f(t_f: float | None, v_mph: float | None) -> float | None:
    """US Weather Service wind chill (2001, JAG/TI): 35.74 + 0.6215 T - 35.75 V^0.16
    + 0.4275 T V^0.16 (°F, mph). Source: NWS "Wind Chill Chart" / Osczevski and Bluestein 2005,
    BAMS 86, 1453-1458. Valid for T <= 50 °F and V > 3 mph; outside that it returns the air
    temperature."""
    if t_f is None or v_mph is None:
        return None
    if t_f > 50.0 or v_mph <= 3.0:
        return t_f
    v16: float = math.pow(v_mph, 0.16)
    return 35.74 + 0.6215 * t_f - 35.75 * v16 + 0.4275 * t_f * v16


def heat_index_f(t_f: float | None, rh: float | None) -> float | None:
    """US Weather Service heat index: Steadman's simple form, and the Rothfusz regression with
    the low- and high-humidity adjustments when the simple result averaged with T is 80 °F or
    more. Source: NWS Weather Prediction Center, "The Heat Index Equation"
    (wpc.ncep.noaa.gov/html/heatindex_equation.shtml); Rothfusz 1990, NWS SR 90-23."""
    if t_f is None or rh is None:
        return None
    t = t_f
    simple = 0.5 * (t + 61.0 + (t - 68.0) * 1.2 + rh * 0.094)
    if (simple + t) / 2.0 < 80.0:
        return simple
    hi = (
        -42.379
        + 2.04901523 * t
        + 10.14333127 * rh
        - 0.22475541 * t * rh
        - 0.00683783 * t * t
        - 0.05481717 * rh * rh
        + 0.00122874 * t * t * rh
        + 0.00085282 * t * rh * rh
        - 0.00000199 * t * t * rh * rh
    )
    if rh < 13.0 and 80.0 <= t <= 112.0:
        hi -= ((13.0 - rh) / 4.0) * math.sqrt((17.0 - abs(t - 95.0)) / 17.0)
    elif rh > 85.0 and 80.0 <= t <= 87.0:
        hi += ((rh - 85.0) / 10.0) * ((87.0 - t) / 5.0)
    return hi


def feels_like_f(t_f: float | None, rh: float | None, v_mph: float | None) -> float | None:
    """Feels like by the US Weather Service convention (the design notes, Calculations, Comfort):
    wind chill when the air is at or below 50 °F and the wind is above 3 mph; heat index when the
    air is at or above 80 °F; otherwise the air temperature. Blank when the input that decides
    the branch is missing (wind when cold, humidity when hot)."""
    if t_f is None:
        return None
    if t_f <= 50.0:
        if v_mph is None:
            return None
        return wind_chill_f(t_f, v_mph) if v_mph > 3.0 else t_f
    if t_f >= 80.0:
        return heat_index_f(t_f, rh)
    return t_f
