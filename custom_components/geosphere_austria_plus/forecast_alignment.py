"""Angleichung der Temperaturvorhersage an eine aktuelle Messung (experimentell, #92).

Reine Funktionen ohne Home-Assistant-Abhängigkeit.

Versatz = Messung − Modell-t2m zum Messzeitpunkt. Er wird auf jede Vorhersage-
stunde addiert und klingt mit dem Abstand zur Messung ab: Gewicht exp(−Abstand / tau). Das
Forecast-Log (tools/forecast_log) zeigt bis 6 h Vorlauf die besten Werte für
tau zwischen 12 und 24 h; ein konstanter Versatz wäre bei langem Vorlauf zu
stark (Fall 05./06.12.2026: +7,6 °C am Morgen, nachts 2 °C zu warm).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any


@dataclass(frozen=True)
class Alignment:
    """Ein bestimmter Versatz samt Herkunft."""

    offset: float              # °C, bereits auf die Obergrenze beschränkt
    measured: float            # °C
    model: float               # °C, Modell am Bezugspunkt zum Messzeitpunkt
    reference_time: datetime   # Zeitpunkt der Messung (aware)
    source: str                # "sensor" oder "tawes"


def parse_time(ts: Any) -> datetime | None:
    """ISO-Zeitstempel (auch mit Z) in ein aware datetime umwandeln."""
    if isinstance(ts, datetime):
        return ts if ts.tzinfo is not None else None
    if not isinstance(ts, str):
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else None


def temperature_series(entries: list[dict[str, Any]] | None) -> list[tuple[datetime, float]]:
    """(Zeit, t2m)-Paare einer normalisierten Vorhersage, zeitlich sortiert."""
    series: list[tuple[datetime, float]] = []
    for entry in entries or []:
        dt = parse_time(entry.get("datetime"))
        t2m = entry.get("t2m")
        if dt is None or not isinstance(t2m, (int, float)):
            continue
        series.append((dt, float(t2m)))
    series.sort(key=lambda item: item[0])
    return series


def hours_from(entries: list[dict[str, Any]], first: datetime | None) -> list[dict[str, Any]]:
    """Einträge ab first; ohne first alle.

    Der Versatz wird nur mit der Reihe ab der Stunde gerechnet, die beim Abruf
    lief. Die Stunden davor braucht nur die Tagesvorhersage (#156).
    """
    if first is None:
        return entries
    return [
        entry
        for entry in entries
        if (dt := parse_time(entry.get("datetime"))) is not None and dt >= first
    ]


def interpolate(
    series: list[tuple[datetime, float]],
    when: datetime,
    edge_tolerance: timedelta = timedelta(0),
) -> float | None:
    """Linear zwischen zwei Stützstellen; außerhalb der Reihe None.

    Liegt der Zeitpunkt exakt auf einer Stützstelle, gilt deren Wert. Bis zu
    ``edge_tolerance`` vor dem ersten oder nach dem letzten Schritt gilt der
    Randwert: Die API liefert die Vorhersage erst ab der laufenden Stunde (bzw.
    beim Nowcast ab dem nächsten Schritt), eine Messung ist meist etwas älter.
    """
    if not series:
        return None
    if when < series[0][0]:
        return series[0][1] if series[0][0] - when <= edge_tolerance else None
    if when > series[-1][0]:
        return series[-1][1] if when - series[-1][0] <= edge_tolerance else None
    for (t0, v0), (t1, v1) in zip(series, series[1:]):
        if t0 <= when <= t1:
            span = (t1 - t0).total_seconds()
            if span <= 0:
                return v0
            return v0 + (v1 - v0) * (when - t0).total_seconds() / span
    return series[0][1] if when == series[0][0] else None


def compute_alignment(
    measured: float,
    reference_time: datetime,
    model_series: list[tuple[datetime, float]],
    source: str,
    max_offset: float,
    edge_tolerance: timedelta = timedelta(0),
) -> Alignment | None:
    """Versatz aus Messung und Modellreihe; None, wenn das Modell den Zeitpunkt nicht abdeckt."""
    model = interpolate(model_series, reference_time, edge_tolerance)
    if model is None:
        return None
    offset = max(-max_offset, min(max_offset, measured - model))
    return Alignment(
        offset=offset,
        measured=measured,
        model=model,
        reference_time=reference_time,
        source=source,
    )


def decay_weight(lead: timedelta, tau_hours: float) -> float:
    """Gewicht des Versatzes: 1 in der Stunde der Messung, davor und danach exp(−Abstand/tau).

    lead ist der Abstand des Stundenbeginns von der Messung. Beendete Stunden
    zählen nur in der Tagesvorhersage (#156): Ein Versatz vom Abend sagt über den
    Mittag so wenig aus wie über den nächsten Morgen.
    """
    hours = lead.total_seconds() / 3600
    hours = hours if hours >= 0 else max(0.0, -hours - 1.0)
    if tau_hours <= 0:
        return 0.0
    return math.exp(-hours / tau_hours)


def apply_alignment(
    entries: list[dict[str, Any]],
    alignment: Alignment | None,
    tau_hours: float,
) -> list[dict[str, Any]]:
    """Kopie der Einträge mit angeglichenem t2m; ohne Angleichung die Liste selbst."""
    if alignment is None or alignment.offset == 0:
        return entries
    result: list[dict[str, Any]] = []
    for entry in entries:
        t2m = entry.get("t2m")
        dt = parse_time(entry.get("datetime"))
        if not isinstance(t2m, (int, float)) or dt is None:
            result.append(entry)
            continue
        weight = decay_weight(dt - alignment.reference_time, tau_hours)
        new = dict(entry)
        new["t2m"] = round(t2m + alignment.offset * weight, 1)
        result.append(new)
    return result
