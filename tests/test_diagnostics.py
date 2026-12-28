"""Tests für async_get_config_entry_diagnostics."""
from __future__ import annotations

import sys
import types
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest

# diagnostics.py importiert `homeassistant.components.diagnostics.async_redact_data`.
# Im conftest wird der Helpers-Block gestubbt; den Diagnostics-Submodul-Stub
# erzeugen wir hier in-place, damit die Tests ohne echte HA-Installation laufen.
_diagnostics_mod = types.ModuleType("homeassistant.components.diagnostics")
def _async_redact_data(data: dict, redact_keys: set) -> dict:
    return {k: ("**REDACTED**" if k in redact_keys else v) for k, v in data.items()}
_diagnostics_mod.async_redact_data = _async_redact_data
sys.modules["homeassistant.components.diagnostics"] = _diagnostics_mod

from custom_components.geosphere_austria_plus.const import (  # noqa: E402
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_STATION_ID,
    DATA_AIR_QUALITY,
    DATA_CURRENT,
    DATA_FORECASTS,
    DATA_LOCATION_CURRENT,
    DATA_OPEN_METEO_DAILY,
    DATA_PRECIPITATION_LOCATION,
    DATA_PRECIPITATION_TODAY,
    DATA_RAIN_NOWCAST,
    DATA_WARNINGS,
    DOMAIN,
)
from custom_components.geosphere_austria_plus.diagnostics import (  # noqa: E402
    async_get_config_entry_diagnostics,
)


def _make_coordinator_stub(name: str, data, last_success: bool = True, retry_step: int = 0):
    coord = MagicMock()
    coord.name = name
    coord.data = data
    coord.last_update_success = last_success
    interval = MagicMock()
    interval.total_seconds.return_value = 600.0
    coord.update_interval = interval
    coord._retry_step = retry_step
    coord._last_good_data = data
    return coord


def _make_entry(data=None, options=None):
    entry = MagicMock()
    entry.entry_id = "test_entry_id"
    entry.title = "Wien Test"
    entry.version = 2
    entry.data = data or {}
    entry.options = options or {}
    return entry


def _make_hass(coordinators: dict) -> MagicMock:
    hass = MagicMock()
    hass.data = {DOMAIN: {"test_entry_id": coordinators}}
    return hass


class TestDiagnosticsRedaction:
    @pytest.mark.asyncio
    async def test_lat_lon_rounded_to_2_decimals_in_data(self):
        """Lat/Lon werden auf 2 Dezimalen gerundet (~1 km Auflösung, Privacy)."""
        entry = _make_entry(data={
            CONF_LATITUDE: 48.21345,
            CONF_LONGITUDE: 16.37891,
            CONF_STATION_ID: "11035",
        })
        hass = _make_hass({})

        result = await async_get_config_entry_diagnostics(hass, entry)

        assert result["config_entry"]["data"][CONF_LATITUDE] == 48.21
        assert result["config_entry"]["data"][CONF_LONGITUDE] == 16.38

    @pytest.mark.asyncio
    async def test_station_id_is_redacted(self):
        """station_id ist in TO_REDACT → vollredaktion."""
        entry = _make_entry(data={
            CONF_LATITUDE: 48.21,
            CONF_LONGITUDE: 16.37,
            CONF_STATION_ID: "11035",
        })
        hass = _make_hass({})

        result = await async_get_config_entry_diagnostics(hass, entry)

        assert result["config_entry"]["data"][CONF_STATION_ID] == "**REDACTED**"

    @pytest.mark.asyncio
    async def test_lat_lon_also_redacted_in_options(self):
        entry = _make_entry(
            data={},
            options={CONF_LATITUDE: 48.99999, CONF_LONGITUDE: 16.99999},
        )
        hass = _make_hass({})

        result = await async_get_config_entry_diagnostics(hass, entry)

        assert result["config_entry"]["options"][CONF_LATITUDE] == 49.0
        assert result["config_entry"]["options"][CONF_LONGITUDE] == 17.0


class TestDiagnosticsCoordinatorSnapshot:
    @pytest.mark.asyncio
    async def test_current_coordinator_snapshot(self):
        entry = _make_entry(data={CONF_LATITUDE: 48.21, CONF_LONGITUDE: 16.37})
        coord = _make_coordinator_stub("current", {"TL": 20.0, "RF": 50})
        hass = _make_hass({DATA_CURRENT: coord})

        result = await async_get_config_entry_diagnostics(hass, entry)

        snap = result["coordinators"][DATA_CURRENT]
        assert snap["last_update_success"] is True
        assert snap["update_interval_seconds"] == 600.0
        assert snap["retry_step"] == 0
        assert snap["has_cached_data"] is True
        assert snap["data_present"] is True
        # Sortierte Keys, aber keine Werte
        assert snap["data_keys"] == ["RF", "TL"]

    @pytest.mark.asyncio
    async def test_forecast_coordinators_keyed_by_model(self):
        entry = _make_entry(data={CONF_LATITUDE: 48.21, CONF_LONGITUDE: 16.37})
        coords = {
            DATA_FORECASTS: {
                "nwp-v2-1h-1km": _make_coordinator_stub("nwp", [{"t2m": 15}]),
                "nowcast-v1-15min-1km": _make_coordinator_stub("nc", [{"t2m": 14}]),
            },
        }
        hass = _make_hass(coords)

        result = await async_get_config_entry_diagnostics(hass, entry)

        forecasts = result["coordinators"][DATA_FORECASTS]
        assert set(forecasts.keys()) == {"nwp-v2-1h-1km", "nowcast-v1-15min-1km"}
        for snap in forecasts.values():
            assert snap["data_entries"] == 1

    @pytest.mark.asyncio
    async def test_no_raw_data_values_in_output(self):
        """Hot Path: Roh-Forecast-Werte dürfen nicht in den Diagnostics landen
        (enthalten u.U. präzise Stationskoordinaten). Key-Namen sind ok."""
        entry = _make_entry(data={CONF_LATITUDE: 48.21, CONF_LONGITUDE: 16.37})
        sensitive = {"_lat": 48.21345, "_lon": 16.37891, "TL": 20.0}
        coord = _make_coordinator_stub("current", sensitive)
        hass = _make_hass({DATA_CURRENT: coord})

        result = await async_get_config_entry_diagnostics(hass, entry)

        # Werte (48.21345, 16.37891, 20.0) dürfen nirgendwo auftauchen
        flat = str(result)
        assert "48.21345" not in flat
        assert "16.37891" not in flat
        # Aber: die Key-Liste IST exportiert (Diagnose-Wert)
        snap = result["coordinators"][DATA_CURRENT]
        assert "TL" in snap["data_keys"]

    @pytest.mark.asyncio
    async def test_missing_coordinators_not_in_output(self):
        """Optionale Coordinatoren erscheinen nur, wenn sie konfiguriert sind."""
        entry = _make_entry(data={CONF_LATITUDE: 48.21, CONF_LONGITUDE: 16.37})
        hass = _make_hass({})  # nichts konfiguriert

        result = await async_get_config_entry_diagnostics(hass, entry)

        assert DATA_CURRENT not in result["coordinators"]
        assert DATA_PRECIPITATION_TODAY not in result["coordinators"]
        assert DATA_WARNINGS not in result["coordinators"]
        assert DATA_AIR_QUALITY not in result["coordinators"]

    @pytest.mark.asyncio
    async def test_precipitation_today_coordinator_snapshot(self):
        entry = _make_entry(data={CONF_LATITUDE: 48.21, CONF_LONGITUDE: 16.37})
        coord = _make_coordinator_stub(
            "precipitation_today",
            {"value": 4.2, "day_start": "2026-12-07T00:00:00+01:00", "available": True, "last_valid_ts": None},
        )
        hass = _make_hass({DATA_PRECIPITATION_TODAY: coord})

        result = await async_get_config_entry_diagnostics(hass, entry)

        snap = result["coordinators"][DATA_PRECIPITATION_TODAY]
        assert snap["data_present"] is True
        assert snap["data_keys"] == ["available", "day_start", "last_valid_ts", "value"]
        assert "4.2" not in str(result)

    @pytest.mark.asyncio
    async def test_precipitation_location_coordinator_snapshot(self):
        entry = _make_entry(data={CONF_LATITUDE: 48.21, CONF_LONGITUDE: 16.37})
        coord = _make_coordinator_stub(
            "precipitation_location",
            {"value": 4.2, "day_start": "2026-12-07T00:00:00+01:00", "available": True, "last_valid_ts": None},
        )
        hass = _make_hass({"precipitation_today_location": coord})

        result = await async_get_config_entry_diagnostics(hass, entry)

        snap = result["coordinators"]["precipitation_today_location"]
        assert snap["data_present"] is True
        assert snap["data_keys"] == ["available", "day_start", "last_valid_ts", "value"]

    @pytest.mark.asyncio
    async def test_data_age_and_cache_state(self):
        """Datenalter, Höchstalter und Cache-Auslieferung je Coordinator (#74)."""
        entry = _make_entry(data={CONF_LATITUDE: 48.21, CONF_LONGITUDE: 16.37})
        coord = _make_coordinator_stub("current", {"TL": 20.0})
        coord.data_age = timedelta(minutes=25, seconds=3)
        coord._max_cache_age = timedelta(minutes=60)
        coord._serving_cache = True
        hass = _make_hass({DATA_CURRENT: coord})

        result = await async_get_config_entry_diagnostics(hass, entry)

        snap = result["coordinators"][DATA_CURRENT]
        assert snap["data_age_seconds"] == 1503
        assert snap["max_cache_age_seconds"] == 3600
        assert snap["serving_cached_data"] is True

    @pytest.mark.asyncio
    async def test_data_age_none_before_first_success(self):
        entry = _make_entry(data={CONF_LATITUDE: 48.21, CONF_LONGITUDE: 16.37})
        coord = _make_coordinator_stub("current", None)
        coord.data_age = None
        coord._serving_cache = False
        hass = _make_hass({DATA_CURRENT: coord})

        result = await async_get_config_entry_diagnostics(hass, entry)

        snap = result["coordinators"][DATA_CURRENT]
        assert snap["data_age_seconds"] is None
        assert snap["serving_cached_data"] is False



class TestCoordinatorNames:
    """Der Name eines Koordinators enthält Koordinaten oder Stations-ID – die Diagnose nicht."""

    LAT, LON, STATION = 48.248613, 16.356421, "11035"

    async def test_names_carry_no_exact_location(self):
        from custom_components.geosphere_austria_plus import coordinator as c

        hass = MagicMock()
        point = (hass, self.LAT, self.LON)
        coordinators = {
            DATA_CURRENT: c.GeoSphereCurrentCoordinator(hass, self.STATION),
            DATA_PRECIPITATION_TODAY: c.GeoSpherePrecipitationTodayCoordinator(hass, self.STATION),
            DATA_PRECIPITATION_LOCATION: c.GeoSpherePrecipitationLocationCoordinator(*point),
            DATA_LOCATION_CURRENT: c.GeoSphereLocationCurrentCoordinator(*point),
            DATA_RAIN_NOWCAST: c.GeoSphereRainNowcastCoordinator(*point),
            DATA_FORECASTS: {"nwp-v2-1h-1km": c.GeoSphereForecastCoordinator(*point, "nwp-v2-1h-1km")},
            DATA_WARNINGS: c.GeoSphereWarningsCoordinator(*point),
            DATA_AIR_QUALITY: c.GeoSphereAirQualityCoordinator(*point),
            DATA_OPEN_METEO_DAILY: c.GeoSphereOpenMeteoDailyCoordinator(*point),
        }
        names = {
            DATA_CURRENT: "current", DATA_PRECIPITATION_TODAY: "precipitation_today",
            DATA_PRECIPITATION_LOCATION: "precipitation_location",
            DATA_LOCATION_CURRENT: "location_current", DATA_RAIN_NOWCAST: "rain_nowcast",
            DATA_WARNINGS: "warnings",
            DATA_AIR_QUALITY: "air_quality", DATA_OPEN_METEO_DAILY: "open_meteo",
        }
        entry = _make_entry(data={
            CONF_LATITUDE: self.LAT, CONF_LONGITUDE: self.LON, CONF_STATION_ID: self.STATION,
        })

        with patch(
            "custom_components.geosphere_austria_plus.diagnostics.async_redact_data",
            side_effect=lambda data, keys: {k: "**" if k in keys else v for k, v in data.items()},
        ):
            result = await async_get_config_entry_diagnostics(_make_hass(coordinators), entry)

        shown = result["coordinators"]
        assert {key: shown[key]["name"] for key in names} == {
            key: f"{DOMAIN}_{name}" for key, name in names.items()
        }
        assert shown[DATA_FORECASTS]["nwp-v2-1h-1km"]["name"] == f"{DOMAIN}_forecast_nwp-v2-1h-1km"
        text = str(result)
        for secret in (str(self.LAT), str(self.LON), self.STATION):
            assert secret not in text

    async def test_other_coordinators_get_no_analysis_fields(self):
        coord = _make_coordinator_stub("current", {"TL": 20.0})
        result = await async_get_config_entry_diagnostics(
            _make_hass({DATA_CURRENT: coord}), _make_entry()
        )
        snapshot = result["coordinators"][DATA_CURRENT]
        assert snapshot["name"] == "current"
        assert not {
            "analysis_time", "analysis_age_seconds", "reference_time", "reference_age_seconds",
        } & set(snapshot)
