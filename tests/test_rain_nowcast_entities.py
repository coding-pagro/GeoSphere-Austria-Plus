"""Entitäten und Diagnose des Regen-Nowcasts (#131)."""
from __future__ import annotations

import sys
import types
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator as _BaseCoordinator

from custom_components.geosphere_austria_plus.api import GeoSphereApiError
from custom_components.geosphere_austria_plus.binary_sensor import RainExpectedBinarySensor
from custom_components.geosphere_austria_plus.const import (
    DATA_RAIN_NOWCAST,
    RAIN_NOWCAST_MAX_CACHE_AGE,
)
from custom_components.geosphere_austria_plus.coordinator import GeoSphereRainNowcastCoordinator
from custom_components.geosphere_austria_plus.rain_nowcast import RainStep
from custom_components.geosphere_austria_plus.sensor import RAIN_NOWCAST_SENSORS, RainNowcastSensor
from custom_components.geosphere_austria_plus.runtime import GeoSphereRuntimeData

ENTRY_ID = "e1"
RUN = datetime(2026, 12, 28, 14, 0, tzinfo=timezone.utc)


def after(minutes):
    return RUN + timedelta(minutes=minutes)


async def _coordinator(*values, now):
    """Coordinator nach einem Abruf zur Zeit `now`; Fehler, wenn keine Werte kommen."""
    coord = GeoSphereRainNowcastCoordinator.__new__(GeoSphereRainNowcastCoordinator)
    _BaseCoordinator.__init__(coord, hass=MagicMock())
    coord._last_good_data = None
    coord._retry_init(RAIN_NOWCAST_MAX_CACHE_AGE)
    coord._api = MagicMock()
    coord.lat, coord.lon = 47.8, 13.0
    steps = [RainStep(after(15 * i), rr) for i, rr in enumerate(values, start=1)]
    coord._api.get_rain_nowcast = AsyncMock(
        **({"return_value": {"reference_time": RUN, "steps": steps}} if values
           else {"side_effect": GeoSphereApiError("down")})
    )
    with patch("homeassistant.util.dt.utcnow", return_value=now):
        await coord.async_refresh()
    return coord


def _states(coord, now):
    """Zustand aller vier Entitäten zur Zeit `now`, „unavailable“ wie in HA."""
    entities = {
        d.key: RainNowcastSensor(coord, d, ENTRY_ID, "Salzburg") for d in RAIN_NOWCAST_SENSORS
    }
    entities["rain_expected"] = RainExpectedBinarySensor(coord, ENTRY_ID, "Salzburg")
    with patch("homeassistant.util.dt.utcnow", return_value=now):
        return {
            key: (e.is_on if key == "rain_expected" else e.native_value)
            if e.available else "unavailable"
            for key, e in entities.items()
        }


UNAVAILABLE = dict.fromkeys(
    ("rain_start", "rain_end", "precipitation_next_hour", "rain_expected"), "unavailable"
)


async def test_values_and_recalculation_without_a_fetch():
    """Derselbe Lauf: Regen in 14:45–15:15, betrachtet um 14:20, 14:45 und 15:15."""
    coord = await _coordinator(0.0, 0.0, 0.0, 0.4, 0.3, *[0.0] * 7, now=after(20))
    assert _states(coord, after(20)) == {
        "rain_start": after(45), "rain_end": after(75),
        "precipitation_next_hour": 0.7, "rain_expected": True,
    }
    assert _states(coord, after(45)) == {
        "rain_start": None, "rain_end": after(75),
        "precipitation_next_hour": 0.7, "rain_expected": True,
    }
    assert _states(coord, after(75)) == {
        "rain_start": None, "rain_end": None,
        "precipitation_next_hour": 0.0, "rain_expected": False,
    }
    coord._api.get_rain_nowcast.assert_awaited_once()


async def test_run_expires_between_two_fetches():
    coord = await _coordinator(*[0.0] * 12, now=after(80))
    assert _states(coord, after(89))["rain_expected"] is False
    assert _states(coord, after(90)) == UNAVAILABLE


async def test_failed_first_fetch():
    assert _states(await _coordinator(now=after(20)), after(20)) == UNAVAILABLE


async def test_stale_run():
    assert _states(await _coordinator(*[0.0] * 12, now=after(90)), after(90)) == UNAVAILABLE


async def test_outside_the_domain():
    coord = await _coordinator(*[0.0] * 12, now=after(20))
    coord._out_of_domain = True
    assert _states(coord, after(20)) == UNAVAILABLE


async def test_missing_value_is_unknown_not_unavailable():
    coord = await _coordinator(0.0, None, *[0.0] * 10, now=after(5))
    assert set(_states(coord, after(5)).values()) == {None}


async def test_classes_and_ids():
    coord = await _coordinator(*[0.0] * 12, now=after(5))
    described = {d.key: d for d in RAIN_NOWCAST_SENSORS}
    assert {k: d.device_class for k, d in described.items()} == {
        "rain_start": "timestamp", "rain_end": "timestamp",
        "precipitation_next_hour": "precipitation",
    }
    assert described["precipitation_next_hour"].native_unit_of_measurement == "mm"
    # Prognose, keine Messung: keine Langzeitstatistik
    assert [d.state_class for d in RAIN_NOWCAST_SENSORS] == [None] * 3
    binary = RainExpectedBinarySensor(coord, ENTRY_ID, "Salzburg")
    assert binary.unique_id == "geosphere_plus_e1_rain_expected"
    assert not hasattr(binary, "_attr_device_class")


@pytest.mark.parametrize("fetched", [True, False])
async def test_diagnostics(fetched, monkeypatch):
    stub = types.ModuleType("homeassistant.components.diagnostics")
    stub.async_redact_data = lambda data, keys: data
    monkeypatch.setitem(sys.modules, stub.__name__, stub)
    from custom_components.geosphere_austria_plus.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    coord = await _coordinator(*([0.0] * 12 if fetched else []), now=after(20))
    hass = MagicMock()
    entry = MagicMock(entry_id=ENTRY_ID, data={}, options={})
    entry.runtime_data = GeoSphereRuntimeData(rain_nowcast=coord)
    with patch("homeassistant.util.dt.utcnow", return_value=after(25)):
        result = await async_get_config_entry_diagnostics(hass, entry)
    snapshot = result["coordinators"][DATA_RAIN_NOWCAST]
    assert snapshot["reference_time"] == (RUN.isoformat() if fetched else None)
    assert snapshot["reference_age_seconds"] == (1500 if fetched else None)
    # Alter seit dem Abruf, nicht seit dem Lauf
    assert snapshot["data_age_seconds"] == (0 if fetched else None)
    assert snapshot.get("data_entries") == (12 if fetched else None)
    assert "analysis_time" not in snapshot
