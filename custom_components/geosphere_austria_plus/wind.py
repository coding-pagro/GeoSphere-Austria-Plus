"""Windbetrag und -richtung aus den Komponenten u (nach Osten) und v (nach Norden).

Reine Funktionen ohne Home-Assistant-Abhängigkeit. Windstille und fehlende
Komponenten behandelt der Aufrufer; jede Stelle hat dafür ihre eigene Regel.
"""
from __future__ import annotations

import math


def wind_speed_from_uv(u: float, v: float) -> float:
    """Windgeschwindigkeit in der Einheit der Komponenten."""
    return math.sqrt(u**2 + v**2)


def wind_direction_from_uv(u: float, v: float) -> float:
    """Richtung in Grad, aus der der Wind weht (0 = Nord, 90 = Ost).

    Bei Windstille ohne Aussage (180).
    """
    return (math.degrees(math.atan2(u, v)) + 180) % 360
