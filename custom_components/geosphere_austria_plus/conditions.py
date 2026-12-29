"""Wetterbedingung aus Symbolcode, Bewölkung, Niederschlag und Wind.

Bewusst ohne Home-Assistant-Abhängigkeit: Die Tagesvorhersage (daily_forecast.py)
und die Wetterentität leiten ihre Bedingung aus denselben Regeln ab.
"""
from __future__ import annotations

from typing import Any

THUNDER_SY = range(26, 33)    # sy 26–32: Gewitter
WIND_STRONG_MS = 10.0         # FF > 10 m/s → windig

# Mapping from GeoSphere symbol codes (sy, 1–32) to HA weather conditions.
# Source: https://github.com/Geosphere-Austria/dataset-api-docs/issues/30#issuecomment-2042539848
_SY_CONDITION_MAP: dict[int, str] = {
    # Codes 1–2: Cloudless / Fair
    1: "sunny",
    2: "sunny",
    # Codes 3–5: Cloudy variations
    3: "partlycloudy",
    4: "cloudy",
    5: "cloudy",
    # Codes 6–7: Fog types
    6: "fog",
    7: "fog",
    # Codes 8–10: Rain (increasing intensity)
    8: "rainy",
    9: "rainy",
    10: "pouring",
    # Codes 11–13: Rain-snow mix (continuous)
    11: "snowy-rainy",
    12: "snowy-rainy",
    13: "snowy-rainy",
    # Codes 14–16: Snow (increasing intensity)
    14: "snowy",
    15: "snowy",
    16: "snowy",
    # Codes 17–19: Showers (rain)
    17: "rainy",
    18: "rainy",
    19: "pouring",
    # Codes 20–22: Snow-rain showers
    20: "snowy-rainy",
    21: "snowy-rainy",
    22: "snowy-rainy",
    # Codes 23–25: Snow showers
    23: "snowy",
    24: "snowy",
    25: "snowy",
    # Codes 26–32: Thunderstorms (all variants)
    26: "lightning-rainy",
    27: "lightning-rainy",
    28: "lightning-rainy",
    29: "lightning-rainy",
    30: "lightning-rainy",
    31: "lightning-rainy",
    32: "lightning-rainy",
}


def coerce_sy(sy: Any) -> int | None:
    """Coerce a raw sy value to int. Returns None for invalid or missing values."""
    if sy is None:
        return None
    try:
        return int(round(float(sy)))
    except (TypeError, ValueError):
        return None


def _base_condition_from_sy(sy: int | float | None) -> str | None:
    """Derive base HA condition from GeoSphere symbol code — no wind or night logic."""
    code = coerce_sy(sy)
    if code is None:
        return None
    return _SY_CONDITION_MAP.get(code)


def _base_condition_from_tcc(
    tcc: float | None, rain_mm: float, snow_mm: float
) -> str | None:
    """Derive base HA condition from cloud cover and precipitation — no wind or night logic.

    None when it is dry and the cloud cover is unknown: that is not a clear sky (#155).
    """
    if snow_mm > 0.1 and rain_mm > 0.1:
        return "snowy-rainy"
    if snow_mm > 0.1:
        return "snowy"
    if rain_mm > 5.0:
        return "pouring"
    if rain_mm > 0.1:
        return "rainy"
    if tcc is None:
        return None
    if tcc <= 0.5:
        return "sunny"
    if tcc <= 0.875:
        return "partlycloudy"
    return "cloudy"


def nwp_to_condition(
    tcc: float | None,
    rain_mm: float,
    snow_mm: float,
    wind_ms: float,
    is_day: bool,
    sy: int | float | None = None,
) -> str | None:
    """Derive HA weather condition from NWP parameters.

    Strong wind is known without the cloud cover, so it still gives "windy".
    """
    base = _base_condition_from_sy(sy) if sy is not None else None
    if base is None:
        base = _base_condition_from_tcc(tcc, rain_mm, snow_mm)

    if wind_ms > WIND_STRONG_MS:
        if base is None or base == "sunny":
            return "windy"
        if base in ("partlycloudy", "cloudy"):
            return "windy-variant"

    if base == "sunny" and not is_day:
        return "clear-night"

    return base
