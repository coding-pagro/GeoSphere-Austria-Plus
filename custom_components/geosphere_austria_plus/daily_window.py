"""Tagesgrenzen und Tagesfenster für die Tageszusammenfassung der Vorhersage.

GeoSphere- und Open-Meteo-Tage gelten für dieselben Kalendertage und werden über
dieselben Stunden gemittelt, damit ihre Werte an der Grenze zwischen beiden
Quellen vergleichbar bleiben.
"""
from __future__ import annotations

from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

# Fest und nicht die Zeitzone von Home Assistant: Die Vorhersage gilt für einen
# Ort in Österreich, ein Tag soll nicht von der Einstellung der Instanz abhängen.
LOCAL_TIME_ZONE = "Europe/Vienna"
_LOCAL_TZ = ZoneInfo(LOCAL_TIME_ZONE)

_WINDOW_START_HOUR = 6.0
_WINDOW_END_HOUR = 21.0


def local_day(dt: datetime) -> date:
    """Kalendertag eines Zeitpunkts (mit Zeitzone) in österreichischer Ortszeit."""
    return dt.astimezone(_LOCAL_TZ).date()


def day_start(day: date) -> datetime:
    """Mitternacht Ortszeit, mit der der Tag beginnt, in UTC.

    Das Ende eines Tages ist der Beginn des nächsten Datums, nie Beginn + 24 h:
    Bei einer Zeitumstellung hat der Tag 23 oder 25 Stunden.
    """
    return datetime.combine(day, time(), tzinfo=_LOCAL_TZ).astimezone(timezone.utc)


def in_daily_window(dt_utc: datetime, lon: float) -> bool:
    """True, wenn dt (UTC) in Ortssonnenzeit zwischen 6 und 21 Uhr liegt."""
    local_hour = (dt_utc.hour + lon / 15.0) % 24
    return _WINDOW_START_HOUR <= local_hour < _WINDOW_END_HOUR
