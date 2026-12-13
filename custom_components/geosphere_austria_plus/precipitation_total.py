"""Fortlaufender Niederschlagszähler aus den Tagessummen (#116).

Jeder Abruf liefert die Summen des Vortags und des laufenden Tages. Der Zähler
merkt sich je Tag, wie viel davon schon gebucht ist, und addiert nur Zuwächse.
Ein spät veröffentlichtes Intervall wird so nachgebucht, solange sein Tag im
Abruf liegt, und eine wiederholte Antwort zählt nicht doppelt.

HA-frei, damit sich das Buchen ohne Home Assistant testen lässt.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any

# Gestern und heute: weiter reicht kein Abruf zurück
_KEPT_DAYS = 2


def _amount(value: Any) -> float:
    """Eine gespeicherte Menge in mm prüfen; ValueError, wenn sie keine ist."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"not a number: {value!r}")
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"not a finite non-negative number: {value!r}")
    return float(value)


@dataclass
class PrecipitationTotal:
    """Zählerstand und die je Tag bereits gebuchten Mengen.

    `booked` ordnet einem lokalen Datum (ISO) die gebuchten mm zu. None heißt:
    Der Ausgangsstand dieses Tages steht noch aus, sein erster Wert wird
    übernommen, ohne ihn zu zählen.
    """

    total: float = 0.0
    source_key: str = ""
    booked: dict[str, float | None] = field(default_factory=dict)

    def update(self, source_key: str, day_sums: Mapping[str, float | None]) -> None:
        """Die Tagessummen eines Abrufs buchen.

        `source_key` benennt Quelle und Zeitzone. Ohne bisherige Buchungen oder
        bei anderem Schlüssel wird nur der Ausgangsstand gesetzt: Was vorher
        gefallen ist, zählt nicht, der Zählerstand bleibt.
        """
        if not self.booked or source_key != self.source_key:
            if any(value is not None for value in day_sums.values()):
                self.source_key = source_key
                self.booked = dict(day_sums)
            return

        oldest = min(self.booked)
        for day in sorted(day_sums):
            if day < oldest:
                continue  # schon aus der Buchführung gefallen
            value = day_sums[day]
            booked = self.booked.setdefault(day, 0.0)
            if value is None:
                continue
            if booked is None:
                self.booked[day] = value
            elif value > booked:
                # Abwärtskorrekturen bleiben unberücksichtigt: Ein Rückgang
                # sähe für die Statistik wie ein Zurücksetzen aus.
                self.total = round(self.total + value - booked, 2)
                self.booked[day] = value
        for day in sorted(self.booked)[:-_KEPT_DAYS]:
            del self.booked[day]

    def as_dict(self) -> dict[str, Any]:
        """Zustand zum Speichern."""
        return {
            "total": self.total,
            "source_key": self.source_key,
            "booked": dict(self.booked),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PrecipitationTotal:
        """Gespeicherten Zustand lesen; ValueError, wenn er nicht brauchbar ist."""
        try:
            total = data["total"]
            source_key = data["source_key"]
            booked = data["booked"]
        except KeyError as err:
            raise ValueError(f"missing key: {err}") from err
        if not isinstance(source_key, str) or not isinstance(booked, dict):
            raise ValueError("unexpected type of source_key or booked")
        checked: dict[str, float | None] = {}
        for day, value in booked.items():
            if not isinstance(day, str):
                raise ValueError(f"not a date: {day!r}")
            date.fromisoformat(day)
            checked[day] = None if value is None else _amount(value)
        return cls(total=_amount(total), source_key=source_key, booked=checked)
