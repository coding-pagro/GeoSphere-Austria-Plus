"""Tests für Tagesgrenzen und Tagesfenster der Tageszusammenfassung."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from custom_components.geosphere_austria_plus.daily_window import (
    day_start,
    in_daily_window,
    local_day,
)


@pytest.mark.parametrize(
    ("utc_hour", "expected"),
    [
        (4, False),   # 05:05 Ortssonnenzeit
        (5, True),    # 06:05
        (19, True),   # 20:05
        (20, False),  # 21:05
    ],
)
def test_window_boundaries_in_vienna(utc_hour, expected):
    """lon 16.37 → Ortssonnenzeit = UTC + 1 h 5 min."""
    dt = datetime(2026, 11, 15, utc_hour, tzinfo=timezone.utc)
    assert in_daily_window(dt, 16.37) is expected


def test_naive_utc_timestamps_are_accepted():
    """Open-Meteo liefert Stundenzeitstempel ohne Zeitzone (UTC)."""
    assert in_daily_window(datetime(2026, 11, 15, 12), 16.37) is True


@pytest.mark.parametrize(("day", "start", "hours"), [
    (date(2026, 7, 15), "2026-07-14T22:00", 24),
    (date(2027, 1, 15), "2027-01-14T23:00", 24),
    (date(2027, 3, 28), "2027-03-27T23:00", 23),
    (date(2026, 10, 25), "2026-10-24T22:00", 25),
])
def test_local_day_boundaries(day, start, hours):
    first = datetime.fromisoformat(start).replace(tzinfo=timezone.utc)
    end = day_start(day + timedelta(days=1))
    assert day_start(day) == first
    assert end - first == timedelta(hours=hours)
    second = timedelta(seconds=1)
    assert [local_day(dt) - day for dt in (first - second, first, end - second, end)] == [
        timedelta(-1), timedelta(0), timedelta(0), timedelta(1)
    ]
