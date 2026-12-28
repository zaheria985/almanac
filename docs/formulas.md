# Formulas

Each derived value, its source, and where it is in the code. Implemented from the published
references; WeeWX (GPLv3) was read only to choose them, its code is not copied. Inputs in °F, mph
and percent. A missing input gives a blank value, never a guess.

| Value | Formula and source | Valid range / behaviour | Code |
| --- | --- | --- | --- |
| Dew point | Magnus formula, a = 17.27, b = 237.7 °C: γ = ln(RH/100) + aT/(b+T), Td = bγ/(a−γ). Tetens 1930 / Murray 1967 constants; Lawrence 2005, BAMS 86, 225-233 | Blank at 0 % humidity | `formulas.dewpoint_f` |
| Wind chill | US Weather Service 2001: 35.74 + 0.6215 T − 35.75 V^0.16 + 0.4275 T V^0.16. NWS Wind Chill Chart; Osczevski and Bluestein 2005, BAMS 86, 1453-1458 | Air temperature returned when T > 50 °F or V ≤ 3 mph | `formulas.wind_chill_f` |
| Heat index | US Weather Service: Steadman's simple form 0.5(T + 61 + 1.2(T − 68) + 0.094 RH); if that averaged with T is 80 °F or more, the Rothfusz regression with the low-humidity (RH < 13 %, 80-112 °F) and high-humidity (RH > 85 %, 80-87 °F) adjustments. NWS WPC "The Heat Index Equation"; Rothfusz 1990, NWS SR 90-23 | | `formulas.heat_index_f` |
| Feels like | US Weather Service convention: wind chill when T ≤ 50 °F and V > 3 mph; heat index when T ≥ 80 °F; otherwise T | Blank if cold with no wind reading, or hot with no humidity reading | `formulas.feels_like_f` |
| Rain amount | Difference of successive readings of the gateway's lifetime piezo counter; a backwards step is a reset (no rain) | Rise above 1 in/min rejected | `store._rain_amount` |
| Time-weighted average | Each reading weighted by the seconds until the next reading, capped at 2.5 poll intervals | Missing values left out | `archive.time_weights`, `archive.weighted_mean` |
| Average wind direction | Vector mean: atan2(Σ w s sin θ, Σ w s cos θ), weighted by speed s and time w | Blank when calm or when the vectors cancel | `archive.vector_mean` |

Checked against: the published Magnus dew point (77 °F at 60 % → 62.1 °F), the NWS wind chill
chart (0 °F at 15 mph → −19 °F) and heat index table (90 °F at 60 % → 100 °F)
(`server/tests/test_formulas.py`).

Phase 2 adds the rest of the spec's Calculations section (sea-level pressure, pressure trend,
rain rate from the counter, wind run, Beaufort, clear-sky solar maximum, sunshine hours,
evapotranspiration, degree days, chill hours, frost days, streaks, records).
