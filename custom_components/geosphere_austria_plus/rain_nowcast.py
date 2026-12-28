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
# Ab dieser Menge je Schritt zählt er als nass; filtert Spuren wie 0,02 mm
WET_THRESHOLD_MM = 0.1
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
    grid = _grid(steps, first)
    window = [grid[i] if i < len(grid) else None for i in range(WINDOW_STEPS)]
    known = [rr for rr in window if rr is not None]
    complete = len(known) == WINDOW_STEPS

    expected: bool | None = any(_is_wet(rr) for rr in known)
    if not expected and not complete:
        expected = None
    start, end = _first_rain(grid, first)
    return RainOutlook(
        start=start,
        end=end,
        amount=round(sum(known), 2) if complete else None,
        expected=expected,
    )


def _is_wet(rr: float) -> bool:
    return rr >= WET_THRESHOLD_MM


def _grid(steps: Iterable[RainStep], first: datetime) -> list[float | None]:
    """Werte lückenlos im Viertelstundenraster ab `first`.

    Das Raster endet beim spätesten gelieferten Schritt. Eine Lücke bleibt eine
    Lücke, spätere Schritte rücken nicht nach.
    """
    values: dict[datetime, float | None] = {}
    for timestamp, rr in steps:
        if timestamp < first or floor_to_step(timestamp) != timestamp:
            continue
        # Widersprüchliche Werte für denselben Schritt gelten als fehlend
        values[timestamp] = rr if values.get(timestamp, rr) == rr else None
    if not values:
        return []
    count = (max(values) - first) // STEP + 1
    return [values.get(first + i * STEP) for i in range(count)]


def _first_rain(
    grid: list[float | None], first: datetime
) -> tuple[datetime | None, datetime | None]:
    """Beginn und Ende der ersten Regenphase.

    Regnet es schon, ist der Beginn unbekannt. Beide Zeitpunkte sind der Anfang
    des jeweiligen Schritts, also sein Zeitstempel minus 15 Minuten.
    """
    start: datetime | None = None
    raining = False
    for index, rr in enumerate(grid):
        if rr is None:
            return start, None
        begins = first + (index - 1) * STEP
        if _is_wet(rr):
            if not raining and index > 0:
                start = begins
            raining = True
        elif raining:
            return start, begins
    return start, None
