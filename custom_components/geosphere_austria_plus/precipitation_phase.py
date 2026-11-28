"""Niederschlagsart (Regen, Schneeregen, Schnee) aus der Feuchttemperatur.

Fallender Niederschlag kühlt durch Verdunstung auf die Feuchttemperatur Tw ab,
nicht auf die Lufttemperatur. In trockener Luft fällt daher Schnee auch über
0 °C. Tw trennt die Phasen besser als die Lufttemperatur und braucht keine
Höhenkorrektur.

Die Schwellen stammen aus SYNOP-Beobachtungen (`synop-v1-1h`, Code `ww`) an
146 österreichischen Stationen in drei Wintern, angepasst an 2023/24 und
2024/25 und geprüft an 2025/26. Herleitung: `tools/precipitation_phase/`.
"""

from __future__ import annotations

import math

# Tw ≤ 0,5 °C → Schnee; bis 1,0 °C → Schneeregen; darüber Regen.
SNOW_MAX_WET_BULB_C = 0.5
SLEET_MAX_WET_BULB_C = 1.0

_STANDARD_PRESSURE_HPA = 1013.25
_BISECTION_STEPS = 40


def _saturation_vapour_pressure(t: float) -> float:
    """Sättigungsdampfdruck über Wasser in hPa (Magnus-Formel, Sonntag 1990)."""
    return 6.112 * math.exp(17.62 * t / (243.12 + t))


def wet_bulb_temperature(
    t: float | None,
    dew_point: float | None = None,
    humidity: float | None = None,
    pressure: float | None = None,
) -> float | None:
    """Psychrometrische Feuchttemperatur in °C.

    Löst e_s(Tw) − γ·p·(T − Tw) = e per Bisektion, mit dem Psychrometer-
    koeffizienten γ = 6,6·10⁻⁴·(1 + 0,00115·Tw) K⁻¹ eines belüfteten
    Psychrometers. Der Dampfdruck e kommt aus dem Taupunkt, sonst aus der
    relativen Feuchte (%). Ohne Luftdruck (hPa) gilt der Normaldruck; der
    Fehler bleibt auch im Hochgebirge unter einigen Zehntel Grad.

    None, wenn T fehlt oder weder Taupunkt noch Feuchte vorliegt.
    """
    if t is None:
        return None
    if dew_point is not None:
        vapour = _saturation_vapour_pressure(min(dew_point, t))
    elif humidity is not None and humidity > 0:
        vapour = min(humidity, 100.0) / 100.0 * _saturation_vapour_pressure(t)
    else:
        return None
    p = pressure if pressure is not None and pressure > 0 else _STANDARD_PRESSURE_HPA

    low, high = t - 60.0, t
    for _ in range(_BISECTION_STEPS):
        tw = (low + high) / 2
        residual = (
            _saturation_vapour_pressure(tw)
            - 6.6e-4 * (1 + 0.00115 * tw) * p * (t - tw)
            - vapour
        )
        if residual > 0:
            high = tw
        else:
            low = tw
    return (low + high) / 2


def phase_from_wet_bulb(wet_bulb: float | None) -> str | None:
    """'snow', 'sleet' oder 'rain' für eine Feuchttemperatur, None ohne Wert."""
    if wet_bulb is None:
        return None
    if wet_bulb <= SNOW_MAX_WET_BULB_C:
        return "snow"
    if wet_bulb <= SLEET_MAX_WET_BULB_C:
        return "sleet"
    return "rain"
