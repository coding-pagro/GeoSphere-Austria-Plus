"""Tests für die reinen Wind-Funktionen (Betrag und Richtung aus u/v)."""
import math

import pytest

from custom_components.geosphere_austria_plus.wind import (
    wind_direction_from_uv,
    wind_speed_from_uv,
)


@pytest.mark.parametrize(
    ("u", "v", "direction"),
    [
        (0.0, -5.0, 0.0),    # weht nach Süden, kommt aus Norden
        (-5.0, 0.0, 90.0),   # aus Osten
        (0.0, 5.0, 180.0),   # aus Süden
        (5.0, 0.0, 270.0),   # aus Westen
        (3.0, 3.0, 225.0),
        (-3.0, -3.0, 45.0),
    ],
)
def test_direction_is_where_the_wind_blows_from(u, v, direction):
    assert wind_direction_from_uv(u, v) == pytest.approx(direction)


def test_speed():
    assert wind_speed_from_uv(3.0, -4.0) == 5.0


def test_speed_matches_previous_weather_formula_exactly():
    for u, v in ((0.23, 2.64), (-1.7, 0.3), (12.4, -8.9)):
        assert wind_speed_from_uv(u, v) == math.sqrt(u**2 + v**2)


def test_calm_is_left_to_the_caller():
    assert wind_speed_from_uv(0.0, 0.0) == 0.0
    assert wind_direction_from_uv(0.0, 0.0) == 180.0
