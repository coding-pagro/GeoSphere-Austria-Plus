"""Regenbeginn, Regenende und Menge aus dem Nowcast (#131), ohne Home Assistant.

Ein Schritt mit Zeitstempel ``t`` gilt für das Intervall ``(t - 15 min, t]``.
Fehlende Werte gelten nie als trocken: Lässt sich ein Ergebnis wegen einer
Lücke nicht bestimmen, ist es None (unbekannt).
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

STEP = timedelta(minutes=15)
# Ab dieser Menge je Schritt zählt er als nass. Der Nowcast kündigt Regen oft
# nur mit Spuren an: Aus trockener Lage erkennt 0,02 mm 58 % des Regens der
# nächsten Stunde, 0,1 mm nur 26 % (Forecast-Log, 25.10.–27.12.2026; Tabelle in
# docs/architecture/coordinators_and_resilience.md)
WET_THRESHOLD_MM = 0.02
# Eine Regenphase endet mit dem ersten Schritt unter dieser Menge. Mit 0,02 mm
# würde der Nowcast nur 18 % der gemessenen Regenenden erkennen, so sind es 61 %.
END_THRESHOLD_MM = 0.1
# Menge und „Regen erwartet“: der laufende Schritt und die drei folgenden
WINDOW_STEPS = 4


class RainStep(NamedTuple):
    """Niederschlag eines Nowcast-Schritts; None, wenn der Wert fehlt."""

    timestamp: datetime
    rr: float | None


@dataclass(frozen=True)
class RainOutlook:
    """Ergebnisse für die Entitäten; None bedeutet unbekannt."""

    start: datetime | None
    end: datetime | None
    amount: float | None
    expected: bool | None


def floor_to_step(moment: datetime) -> datetime:
    """Auf die volle UTC-Viertelstunde abrunden."""
    utc = moment.astimezone(timezone.utc)
    return utc.replace(minute=utc.minute - utc.minute % 15, second=0, microsecond=0)


def rain_outlook(steps: Iterable[RainStep], now: datetime) -> RainOutlook:
    """Schritte ab dem laufenden auswerten."""
    first = floor_to_step(now) + STEP
    values = _values_by_step(steps)
    window = [values.get(first + i * STEP) for i in range(WINDOW_STEPS)]
    known = [rr for rr in window if rr is not None]
    complete = len(known) == WINDOW_STEPS

    expected: bool | None = any(_is_wet(rr) for rr in known)
    if not expected and not complete:
        expected = None
    start, end = _first_rain(values, first)
    return RainOutlook(
        start=start,
        end=end,
        amount=round(sum(known), 2) if complete else None,
        expected=expected,
    )


def _is_wet(rr: float) -> bool:
    return rr >= WET_THRESHOLD_MM


def _values_by_step(steps: Iterable[RainStep]) -> dict[datetime, float | None]:
    """Werte je Schritt des Viertelstundenrasters.

    Ein fehlender Schritt fehlt auch hier, spätere rücken nicht nach. Bewusst
    keine lückenlose Liste: Ein einzelner falscher Zeitstempel weit in der
    Zukunft würde sie beliebig lang machen.
    """
    values: dict[datetime, float | None] = {}
    for timestamp, rr in steps:
        if floor_to_step(timestamp) != timestamp:
            continue
        # Widersprüchliche Werte für denselben Schritt gelten als fehlend
        values[timestamp] = rr if values.get(timestamp, rr) == rr else None
    return values


def _first_rain(
    values: dict[datetime, float | None], first: datetime
) -> tuple[datetime | None, datetime | None]:
    """Beginn und Ende der ersten Regenphase, gesucht bis zur ersten Lücke.

    Regnet es schon, ist der Beginn unbekannt. Beide Zeitpunkte sind der Anfang
    des jeweiligen Schritts, also sein Zeitstempel minus 15 Minuten.
    Die Phase beginnt ab WET_THRESHOLD_MM und endet unter END_THRESHOLD_MM.
    """
    start: datetime | None = None
    raining = False
    timestamp = first
    while (rr := values.get(timestamp)) is not None:
        if raining:
            if rr < END_THRESHOLD_MM:
                return start, timestamp - STEP
        elif _is_wet(rr):
            raining = True
            if timestamp > first:
                start = timestamp - STEP
        timestamp += STEP
    return start, None
