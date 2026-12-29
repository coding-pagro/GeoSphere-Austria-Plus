"""Tageswerte aus den Stunden einer GeoSphere-Vorhersage (#156).

Bewusst ohne Home-Assistant-Abhängigkeit. Ein Tag ist der ganze Kalendertag in
Ortszeit. Alle Werte beschreiben denselben Tag, auch das Symbol und der
Niederschlag von heute.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from math import fsum
from typing import Any

from .conditions import THUNDER_SY, coerce_sy, nwp_to_condition
from .daily_window import day_start, in_daily_window, local_day
from .forecast_alignment import parse_time
from .wind import wind_speed_from_uv

# NWP- und Ensemble-Einträge beschreiben die Stunde ab ihrem Zeitstempel.
_STEP = timedelta(hours=1)

# Einträge eines Tages nach Zeitpunkt in UTC
_Hours = dict[datetime, dict[str, Any]]

# Ab dieser Tagessumme (mm, Regen und Schnee zusammen) bestimmt der Niederschlag
# das Tagessymbol. 1 mm ist in der Klimastatistik die übliche Grenze für einen
# Niederschlagstag.
WET_DAY_MM = 1.0
_POURING_DAY_MM = 10.0
_FIRST_PRECIPITATION_SY = 8


@dataclass(frozen=True)
class DaySummary:
    """Tageswerte in den Einheiten der Einträge; None, wenn das Modell nichts liefert."""

    day: date
    condition: str | None
    temperature_max: float | None
    temperature_min: float | None
    precipitation: float
    humidity: float | None
    wind_speed: float | None
    wind_gust_speed: float | None
    pressure: float | None
    cloud_cover: float | None
    snow_altitude: float | None
    cape: float | None


def summarize_days(
    entries: list[dict[str, Any]], now: datetime, lon: float, *, symbols: bool
) -> list[DaySummary]:
    """Tage ab heute, aufsteigend; künftige nur mit allen Stunden bis Mitternacht.

    symbols: Das Modell liefert den Wettersymbolcode sy (nur NWP).
    """
    # Je Zeitpunkt ein Eintrag: Eine doppelte Stunde zählte sonst zweimal.
    days: dict[date, _Hours] = defaultdict(dict)
    for entry in entries:
        dt = parse_time(entry.get("datetime"))
        if dt is not None:
            days[local_day(dt)][dt.astimezone(timezone.utc)] = entry
    today = local_day(now)
    return [
        _summarize(day, hours, lon, symbols=symbols)
        for day, hours in sorted(days.items())
        if day == today or (day > today and _is_complete(day, hours))
    ]


def _is_complete(day: date, hours: _Hours) -> bool:
    """True, wenn jede Stunde des Tages vorliegt (23, 24 oder 25)."""
    start = day_start(day)
    present = [dt for dt in hours if (dt - start) % _STEP == timedelta(0)]
    return len(present) == (day_start(day + timedelta(days=1)) - start) // _STEP


def _values(entries: list[dict[str, Any]], key: str) -> list[float]:
    return [entry[key] for entry in entries if entry.get(key) is not None]


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _summarize(
    day: date,
    hours: _Hours,
    lon: float,
    *,
    symbols: bool,
) -> DaySummary:
    entries = list(hours.values())
    # Das Tagesfenster zeigt die Stunden, in denen Menschen wach sind: Klare
    # Nächte sollen einen trüben Tag nicht aufhellen.
    daytime = [entry for dt, entry in hours.items() if in_daily_window(dt, lon)]
    temperatures = _values(entries, "t2m")
    # rain_acc/snow_acc sind bei allen Modellen Werte je Zeitschritt (mm).
    # Gerundet nur gegen Fließkommareste: 10 × 0,1 mm sind 1 mm, 0,996 mm nicht.
    rain = round(fsum(max(0.0, value) for value in _values(entries, "rain_acc")), 6)
    snow = round(fsum(max(0.0, value) for value in _values(entries, "snow_acc")), 6)
    winds = [
        wind_speed_from_uv(entry.get("u10m") or 0.0, entry.get("v10m") or 0.0)
        for entry in entries
        if entry.get("u10m") is not None or entry.get("v10m") is not None
    ]
    wind_max = max(winds, default=None)
    cloud_cover = _mean(_values(daytime, "tcc") or _values(entries, "tcc"))
    pressure = _mean(_values(entries, "pressure"))
    return DaySummary(
        day=day,
        condition=day_condition(
            all_sy=_symbols(entries) if symbols else [],
            daytime_sy=_symbols(daytime) if symbols else [],
            rain=rain,
            snow=snow,
            cloud_cover=cloud_cover,
            wind_max=wind_max or 0.0,
        ),
        temperature_max=max(temperatures, default=None),
        temperature_min=min(temperatures, default=None),
        precipitation=rain + snow,
        humidity=_mean(_values(entries, "rh2m")),
        wind_speed=wind_max,
        wind_gust_speed=max(_values(entries, "wind_gust_speed"), default=None),
        pressure=None if pressure is None else round(pressure, 1),
        cloud_cover=cloud_cover,
        snow_altitude=min(_values(entries, "snowlmt"), default=None),
        cape=max(_values(entries, "cape"), default=None),
    )


def _symbols(entries: list[dict[str, Any]]) -> list[int]:
    return [sy for entry in entries if (sy := coerce_sy(entry.get("sy"))) is not None]


def day_condition(
    *,
    all_sy: list[int],
    daytime_sy: list[int],
    rain: float,
    snow: float,
    cloud_cover: float | None,
    wind_max: float,
) -> str | None:
    """Tagessymbol: Gewitter, dann Tagessumme, dann Symbol oder Bewölkung am Tag.

    Gilt auch für die Open-Meteo-Tage. Einheiten: mm, Bewölkung 0–1, Wind m/s.
    """
    # Ein Gewitter zählt zu jeder Stunde des Tages, auch in der Nacht.
    if any(sy in THUNDER_SY for sy in all_sy):
        return "lightning-rainy"

    total = round(rain + snow, 6)
    if total >= WET_DAY_MM:
        # Gemischt ab je 1 mm, an Tagen mit wenig Niederschlag ab einem Drittel.
        if min(rain, snow) >= min(WET_DAY_MM, round(total / 3, 6)):
            return "snowy-rainy"
        if rain > _POURING_DAY_MM:
            return "pouring"
        return "rainy" if rain > snow else "snowy"

    # Ein Niederschlagscode am Tag zählt auch unter 1 mm: Er ist die Aussage des
    # Modells und kein Rechenwert, etwa bei Sprühregen. Reine Wolken- und
    # Nebelcodes nicht: Ein paar trübe Stunden machen einen sonnigen Tag nicht
    # trüb, dafür steht die mittlere Bewölkung. Nur ohne sie gilt der Code (#155).
    worst = max(daytime_sy, default=None)
    if worst is not None and worst < _FIRST_PRECIPITATION_SY and cloud_cover is not None:
        worst = None
    return nwp_to_condition(cloud_cover, 0.0, 0.0, wind_max, True, worst)
