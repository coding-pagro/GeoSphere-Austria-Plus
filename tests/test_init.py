"""Tests für async_setup_entry in __init__.py (bedingte Coordinator-Erstellung)."""
import asyncio
import json
import logging
from contextlib import ExitStack
from datetime import datetime, timezone

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.const import Platform
from homeassistant.exceptions import ConfigEntryNotReady

from custom_components.geosphere_austria_plus.const import (
    CONF_FORECAST_MODEL,
    CONF_FORECAST_MODELS,
    CONF_ENABLE_WARNINGS,
    CONF_ENABLE_AIR_QUALITY,
    CONF_ENABLE_OPEN_METEO,
    CONF_ENABLE_LOCATION_CURRENT,
    CONF_ENABLE_PRECIPITATION_LOCATION,
    CONF_ENABLE_RAIN_NOWCAST,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_STATION_ID,
    DATA_FORECAST_HISTORY,
    DATA_FORECASTS,
    DATA_WARNINGS,
    DATA_AIR_QUALITY,
    DATA_CURRENT,
    DATA_LOCATION_CURRENT,
    DATA_PRECIPITATION_LOCATION,
    DATA_PRECIPITATION_TODAY,
    DATA_RAIN_NOWCAST,
    DATA_OPEN_METEO_DAILY,
    DOMAIN,
    DEFAULT_FORECAST_MODEL,
)
from custom_components.geosphere_austria_plus.forecast_history import Store


# ---------------------------------------------------------------------------
# Hilfsfunktionen
# ---------------------------------------------------------------------------

def _make_entry(data=None, options=None):
    entry = MagicMock()
    entry.entry_id = "test_entry_id"
    entry.data = data or {}
    entry.options = options or {}
    entry.async_on_unload = MagicMock()
    return entry


def _make_hass():
    hass = MagicMock()
    hass.data = {}
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    return hass


def _make_coordinator_mock(raises=False):
    """Erstellt einen Mock-Coordinator; optional mit fehlgeschlagenem ersten Abruf.

    Vorhersage-Coordinatoren nutzen async_first_refresh, die übrigen async_refresh.
    Beide werfen nicht, sondern setzen last_update_success auf False.
    """
    mock = MagicMock()
    mock.async_first_refresh = AsyncMock()
    mock.async_wait_first_refresh = AsyncMock()
    mock.async_refresh = AsyncMock()
    mock.async_shutdown = AsyncMock()
    mock.last_update_success = not raises
    return mock


# ---------------------------------------------------------------------------
# Patches für alle Koordinator-Klassen + er-Modul
# ---------------------------------------------------------------------------

_PATCH_BASE = "custom_components.geosphere_austria_plus"

_BASE_DATA = {
    CONF_LATITUDE: 48.21,
    CONF_LONGITUDE: 16.37,
    CONF_FORECAST_MODELS: [DEFAULT_FORECAST_MODEL],
}


@pytest.fixture(autouse=True)
def _mock_location_coordinators():
    """INCA- und Nowcast-Koordinatoren standardmäßig mocken.

    Ohne Station sind sie per Default aktiv (der Nowcast immer); ungemockt würde jeder Setup-Test
    echte Koordinatoren anlegen. Tests, die sie prüfen, patchen sie selbst.
    """
    with (
        patch(
            f"{_PATCH_BASE}.GeoSpherePrecipitationLocationCoordinator",
            side_effect=lambda *_args, **_kwargs: _make_coordinator_mock(),
        ),
        patch(
            f"{_PATCH_BASE}.GeoSphereLocationCurrentCoordinator",
            side_effect=lambda *_args, **_kwargs: _make_coordinator_mock(),
        ),
        patch(
            f"{_PATCH_BASE}.GeoSphereRainNowcastCoordinator",
            side_effect=lambda *_args, **_kwargs: _make_coordinator_mock(),
        ),
    ):
        yield


class TestWarningsCoordinatorConditional:
    async def test_warnings_enabled_coordinator_created(self):
        entry = _make_entry(data={**_BASE_DATA, CONF_ENABLE_WARNINGS: True})
        hass = _make_hass()
        warnings_instance = _make_coordinator_mock()

        with (
            patch(f"{_PATCH_BASE}.GeoSphereForecastCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereWarningsCoordinator", return_value=warnings_instance) as MockWarnings,
            patch(f"{_PATCH_BASE}.GeoSphereAirQualityCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.er") as mock_er,
        ):
            mock_er.async_entries_for_config_entry.return_value = []
            from custom_components.geosphere_austria_plus import async_setup_entry
            await async_setup_entry(hass, entry)

        MockWarnings.assert_called_once()
        assert DATA_WARNINGS in hass.data[DOMAIN][entry.entry_id]

    async def test_warnings_disabled_coordinator_not_created(self):
        entry = _make_entry(data={**_BASE_DATA, CONF_ENABLE_WARNINGS: False})
        hass = _make_hass()

        with (
            patch(f"{_PATCH_BASE}.GeoSphereForecastCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereWarningsCoordinator") as MockWarnings,
            patch(f"{_PATCH_BASE}.GeoSphereAirQualityCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.er") as mock_er,
        ):
            mock_er.async_entries_for_config_entry.return_value = []
            from custom_components.geosphere_austria_plus import async_setup_entry
            await async_setup_entry(hass, entry)

        MockWarnings.assert_not_called()
        assert DATA_WARNINGS not in hass.data[DOMAIN][entry.entry_id]

    async def test_warnings_missing_key_defaults_to_enabled(self):
        """Rückwärtskompatibilität: fehlender Schlüssel → Warnungen aktiv."""
        entry = _make_entry(data=_BASE_DATA)  # kein CONF_ENABLE_WARNINGS
        hass = _make_hass()
        warnings_instance = _make_coordinator_mock()

        with (
            patch(f"{_PATCH_BASE}.GeoSphereForecastCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereWarningsCoordinator", return_value=warnings_instance) as MockWarnings,
            patch(f"{_PATCH_BASE}.GeoSphereAirQualityCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.er") as mock_er,
        ):
            mock_er.async_entries_for_config_entry.return_value = []
            from custom_components.geosphere_austria_plus import async_setup_entry
            await async_setup_entry(hass, entry)

        MockWarnings.assert_called_once()

    async def test_warnings_disabled_via_options_overrides_data(self):
        """Options haben Vorrang: data=True, options=False → deaktiviert."""
        entry = _make_entry(
            data={**_BASE_DATA, CONF_ENABLE_WARNINGS: True},
            options={CONF_ENABLE_WARNINGS: False},
        )
        hass = _make_hass()

        with (
            patch(f"{_PATCH_BASE}.GeoSphereForecastCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereWarningsCoordinator") as MockWarnings,
            patch(f"{_PATCH_BASE}.GeoSphereAirQualityCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.er") as mock_er,
        ):
            mock_er.async_entries_for_config_entry.return_value = []
            from custom_components.geosphere_austria_plus import async_setup_entry
            await async_setup_entry(hass, entry)

        MockWarnings.assert_not_called()


class TestAirQualityCoordinatorConditional:
    async def test_air_quality_enabled_coordinator_created(self):
        entry = _make_entry(data={**_BASE_DATA, CONF_ENABLE_AIR_QUALITY: True})
        hass = _make_hass()
        aq_instance = _make_coordinator_mock()

        with (
            patch(f"{_PATCH_BASE}.GeoSphereForecastCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereWarningsCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereAirQualityCoordinator", return_value=aq_instance) as MockAQ,
            patch(f"{_PATCH_BASE}.er") as mock_er,
        ):
            mock_er.async_entries_for_config_entry.return_value = []
            from custom_components.geosphere_austria_plus import async_setup_entry
            await async_setup_entry(hass, entry)

        MockAQ.assert_called_once()
        assert DATA_AIR_QUALITY in hass.data[DOMAIN][entry.entry_id]

    async def test_air_quality_disabled_coordinator_not_created(self):
        entry = _make_entry(data={**_BASE_DATA, CONF_ENABLE_AIR_QUALITY: False})
        hass = _make_hass()

        with (
            patch(f"{_PATCH_BASE}.GeoSphereForecastCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereWarningsCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereAirQualityCoordinator") as MockAQ,
            patch(f"{_PATCH_BASE}.er") as mock_er,
        ):
            mock_er.async_entries_for_config_entry.return_value = []
            from custom_components.geosphere_austria_plus import async_setup_entry
            await async_setup_entry(hass, entry)

        MockAQ.assert_not_called()
        assert DATA_AIR_QUALITY not in hass.data[DOMAIN][entry.entry_id]

    async def test_air_quality_missing_key_defaults_to_enabled(self):
        """Rückwärtskompatibilität: fehlender Schlüssel → Luftqualität aktiv."""
        entry = _make_entry(data=_BASE_DATA)  # kein CONF_ENABLE_AIR_QUALITY
        hass = _make_hass()

        with (
            patch(f"{_PATCH_BASE}.GeoSphereForecastCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereWarningsCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereAirQualityCoordinator", return_value=_make_coordinator_mock()) as MockAQ,
            patch(f"{_PATCH_BASE}.er") as mock_er,
        ):
            mock_er.async_entries_for_config_entry.return_value = []
            from custom_components.geosphere_austria_plus import async_setup_entry
            await async_setup_entry(hass, entry)

        MockAQ.assert_called_once()

    async def test_air_quality_disabled_via_options_overrides_data(self):
        """Options haben Vorrang: data=True, options=False → deaktiviert."""
        entry = _make_entry(
            data={**_BASE_DATA, CONF_ENABLE_AIR_QUALITY: True},
            options={CONF_ENABLE_AIR_QUALITY: False},
        )
        hass = _make_hass()

        with (
            patch(f"{_PATCH_BASE}.GeoSphereForecastCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereWarningsCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereAirQualityCoordinator") as MockAQ,
            patch(f"{_PATCH_BASE}.er") as mock_er,
        ):
            mock_er.async_entries_for_config_entry.return_value = []
            from custom_components.geosphere_austria_plus import async_setup_entry
            await async_setup_entry(hass, entry)

        MockAQ.assert_not_called()


class TestForecastModelsConditional:
    async def test_zero_models_no_forecast_coordinators(self):
        """Leere Modellliste → keine Forecast-Koordinatoren."""
        entry = _make_entry(data={
            CONF_LATITUDE: 48.21,
            CONF_LONGITUDE: 16.37,
            CONF_FORECAST_MODELS: [],
        })
        hass = _make_hass()

        with (
            patch(f"{_PATCH_BASE}.GeoSphereForecastCoordinator") as MockForecast,
            patch(f"{_PATCH_BASE}.GeoSphereWarningsCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereAirQualityCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.er") as mock_er,
        ):
            mock_er.async_entries_for_config_entry.return_value = []
            from custom_components.geosphere_austria_plus import async_setup_entry
            await async_setup_entry(hass, entry)

        MockForecast.assert_not_called()
        assert hass.data[DOMAIN][entry.entry_id][DATA_FORECASTS] == {}

    async def test_zero_models_via_options_overrides_data(self):
        """Options [] überschreibt data [nwp] → keine Forecast-Koordinatoren."""
        entry = _make_entry(
            data={CONF_LATITUDE: 48.21, CONF_LONGITUDE: 16.37, CONF_FORECAST_MODELS: [DEFAULT_FORECAST_MODEL]},
            options={CONF_FORECAST_MODELS: []},
        )
        hass = _make_hass()

        with (
            patch(f"{_PATCH_BASE}.GeoSphereForecastCoordinator") as MockForecast,
            patch(f"{_PATCH_BASE}.GeoSphereWarningsCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereAirQualityCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.er") as mock_er,
        ):
            mock_er.async_entries_for_config_entry.return_value = []
            from custom_components.geosphere_austria_plus import async_setup_entry
            await async_setup_entry(hass, entry)

        MockForecast.assert_not_called()

    async def test_legacy_entry_without_forecast_models_key_uses_default(self):
        """Alte Einträge ohne CONF_FORECAST_MODELS fallen auf DEFAULT_FORECAST_MODEL zurück."""
        entry = _make_entry(data={CONF_LATITUDE: 48.21, CONF_LONGITUDE: 16.37})
        hass = _make_hass()
        forecast_instance = _make_coordinator_mock()

        with (
            patch(f"{_PATCH_BASE}.GeoSphereForecastCoordinator", return_value=forecast_instance) as MockForecast,
            patch(f"{_PATCH_BASE}.GeoSphereWarningsCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereAirQualityCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.er") as mock_er,
        ):
            mock_er.async_entries_for_config_entry.return_value = []
            from custom_components.geosphere_austria_plus import async_setup_entry
            await async_setup_entry(hass, entry)

        MockForecast.assert_called_once()
        _, kwargs = MockForecast.call_args
        assert DEFAULT_FORECAST_MODEL in MockForecast.call_args.args

    async def test_all_features_disabled(self):
        """Alle optionalen Features deaktiviert + 0 Modelle → nur TAWES-Koordinator (falls Station)."""
        entry = _make_entry(data={
            CONF_LATITUDE: 48.21,
            CONF_LONGITUDE: 16.37,
            CONF_FORECAST_MODELS: [],
            CONF_ENABLE_WARNINGS: False,
            CONF_ENABLE_AIR_QUALITY: False,
        })
        hass = _make_hass()

        with (
            patch(f"{_PATCH_BASE}.GeoSphereForecastCoordinator") as MockForecast,
            patch(f"{_PATCH_BASE}.GeoSphereWarningsCoordinator") as MockWarnings,
            patch(f"{_PATCH_BASE}.GeoSphereAirQualityCoordinator") as MockAQ,
            patch(f"{_PATCH_BASE}.er") as mock_er,
        ):
            mock_er.async_entries_for_config_entry.return_value = []
            from custom_components.geosphere_austria_plus import async_setup_entry
            await async_setup_entry(hass, entry)

        MockForecast.assert_not_called()
        MockWarnings.assert_not_called()
        MockAQ.assert_not_called()
        coordinators = hass.data[DOMAIN][entry.entry_id]
        assert DATA_FORECASTS in coordinators
        assert coordinators[DATA_FORECASTS] == {}
        assert DATA_WARNINGS not in coordinators
        assert DATA_AIR_QUALITY not in coordinators


class TestOpenMeteoCoordinatorConditional:
    async def test_open_meteo_enabled_coordinator_created(self):
        entry = _make_entry(data={**_BASE_DATA, CONF_ENABLE_OPEN_METEO: True})
        hass = _make_hass()
        om_instance = _make_coordinator_mock()

        with (
            patch(f"{_PATCH_BASE}.GeoSphereForecastCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereWarningsCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereAirQualityCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereOpenMeteoDailyCoordinator", return_value=om_instance) as MockOM,
            patch(f"{_PATCH_BASE}.er") as mock_er,
        ):
            mock_er.async_entries_for_config_entry.return_value = []
            from custom_components.geosphere_austria_plus import async_setup_entry
            await async_setup_entry(hass, entry)

        MockOM.assert_called_once()
        assert DATA_OPEN_METEO_DAILY in hass.data[DOMAIN][entry.entry_id]

    async def test_open_meteo_disabled_coordinator_not_created(self):
        entry = _make_entry(data={**_BASE_DATA, CONF_ENABLE_OPEN_METEO: False})
        hass = _make_hass()

        with (
            patch(f"{_PATCH_BASE}.GeoSphereForecastCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereWarningsCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereAirQualityCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereOpenMeteoDailyCoordinator") as MockOM,
            patch(f"{_PATCH_BASE}.er") as mock_er,
        ):
            mock_er.async_entries_for_config_entry.return_value = []
            from custom_components.geosphere_austria_plus import async_setup_entry
            await async_setup_entry(hass, entry)

        MockOM.assert_not_called()
        assert DATA_OPEN_METEO_DAILY not in hass.data[DOMAIN][entry.entry_id]

    async def test_open_meteo_missing_key_defaults_to_disabled(self):
        """Missing key defaults to disabled (opt-in)."""
        entry = _make_entry(data=_BASE_DATA)  # no CONF_ENABLE_OPEN_METEO
        hass = _make_hass()

        with (
            patch(f"{_PATCH_BASE}.GeoSphereForecastCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereWarningsCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereAirQualityCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereOpenMeteoDailyCoordinator") as MockOM,
            patch(f"{_PATCH_BASE}.er") as mock_er,
        ):
            mock_er.async_entries_for_config_entry.return_value = []
            from custom_components.geosphere_austria_plus import async_setup_entry
            await async_setup_entry(hass, entry)

        MockOM.assert_not_called()

    async def test_open_meteo_failed_first_refresh_does_not_fail_setup(self):
        """A failing Open-Meteo request must not abort integration setup."""
        entry = _make_entry(data={**_BASE_DATA, CONF_ENABLE_OPEN_METEO: True})
        hass = _make_hass()
        om_instance = _make_coordinator_mock(raises=True)

        with (
            patch(f"{_PATCH_BASE}.GeoSphereForecastCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereWarningsCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereAirQualityCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereOpenMeteoDailyCoordinator", return_value=om_instance),
            patch(f"{_PATCH_BASE}.er") as mock_er,
        ):
            mock_er.async_entries_for_config_entry.return_value = []
            from custom_components.geosphere_austria_plus import async_setup_entry
            # Must complete without raising
            await async_setup_entry(hass, entry)

        # The coordinator is kept so the regular polling can recover later.
        assert hass.data[DOMAIN][entry.entry_id][DATA_OPEN_METEO_DAILY] is om_instance

    async def test_open_meteo_disabled_via_options_overrides_data(self):
        """Options override data: data=True, options=False → disabled."""
        entry = _make_entry(
            data={**_BASE_DATA, CONF_ENABLE_OPEN_METEO: True},
            options={CONF_ENABLE_OPEN_METEO: False},
        )
        hass = _make_hass()

        with (
            patch(f"{_PATCH_BASE}.GeoSphereForecastCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereWarningsCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereAirQualityCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereOpenMeteoDailyCoordinator") as MockOM,
            patch(f"{_PATCH_BASE}.er") as mock_er,
        ):
            mock_er.async_entries_for_config_entry.return_value = []
            from custom_components.geosphere_austria_plus import async_setup_entry
            await async_setup_entry(hass, entry)

        MockOM.assert_not_called()


_OPTIONAL_SOURCES = [
    ("GeoSphereCurrentCoordinator", DATA_CURRENT, {CONF_STATION_ID: "11035"}),
    ("GeoSpherePrecipitationTodayCoordinator", DATA_PRECIPITATION_TODAY, {CONF_STATION_ID: "11035"}),
    ("GeoSphereWarningsCoordinator", DATA_WARNINGS, {CONF_ENABLE_WARNINGS: True}),
    ("GeoSphereAirQualityCoordinator", DATA_AIR_QUALITY, {CONF_ENABLE_AIR_QUALITY: True}),
    ("GeoSphereOpenMeteoDailyCoordinator", DATA_OPEN_METEO_DAILY, {CONF_ENABLE_OPEN_METEO: True}),
    (
        "GeoSpherePrecipitationLocationCoordinator",
        DATA_PRECIPITATION_LOCATION,
        {CONF_ENABLE_PRECIPITATION_LOCATION: True},
    ),
    (
        "GeoSphereLocationCurrentCoordinator",
        DATA_LOCATION_CURRENT,
        {CONF_ENABLE_LOCATION_CURRENT: True},
    ),
    ("GeoSphereRainNowcastCoordinator", DATA_RAIN_NOWCAST, {CONF_ENABLE_RAIN_NOWCAST: True}),
]


class TestPrecipitationLocationConditional:
    """INCA-Tagessumme (#97): ohne gespeicherte Auswahl an ohne Station, sonst aus."""

    @staticmethod
    async def _setup(entry):
        hass = _make_hass()
        instance = _make_coordinator_mock()
        with (
            patch(f"{_PATCH_BASE}.GeoSphereCurrentCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSpherePrecipitationTodayCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereForecastCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereWarningsCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereAirQualityCoordinator", return_value=_make_coordinator_mock()),
            patch(
                f"{_PATCH_BASE}.GeoSpherePrecipitationLocationCoordinator", return_value=instance
            ) as mock_class,
            patch(f"{_PATCH_BASE}.er") as mock_er,
        ):
            mock_er.async_entries_for_config_entry.return_value = []
            from custom_components.geosphere_austria_plus import async_setup_entry
            await async_setup_entry(hass, entry)
        return hass, mock_class, instance

    @pytest.mark.parametrize(
        ("data", "options", "created"),
        [
            ({}, {}, True),                                                   # keine Station
            ({CONF_STATION_ID: "11035"}, {}, False),                          # Station
            ({CONF_STATION_ID: "11035", CONF_ENABLE_PRECIPITATION_LOCATION: True}, {}, True),
            ({CONF_ENABLE_PRECIPITATION_LOCATION: False}, {}, False),
            ({CONF_STATION_ID: "11035"}, {CONF_STATION_ID: ""}, True),        # Station per Options entfernt
            ({}, {CONF_STATION_ID: "11035"}, False),                          # Station per Options gesetzt
            (
                {CONF_ENABLE_PRECIPITATION_LOCATION: True},
                {CONF_ENABLE_PRECIPITATION_LOCATION: False},
                False,                                                        # Options vor Data
            ),
        ],
    )
    async def test_created_only_when_effectively_enabled(self, data, options, created):
        entry = _make_entry(data={**_BASE_DATA, **data}, options=options)

        hass, mock_class, instance = await self._setup(entry)

        coordinators = hass.data[DOMAIN][entry.entry_id]
        if created:
            mock_class.assert_called_once_with(hass, 48.21, 16.37)
            instance.async_refresh.assert_awaited_once()
            assert coordinators[DATA_PRECIPITATION_LOCATION] is instance
        else:
            mock_class.assert_not_called()
            assert DATA_PRECIPITATION_LOCATION not in coordinators

    async def test_reset_timer_started_and_unload_registered(self):
        entry = _make_entry(data=_BASE_DATA)

        _, _, instance = await self._setup(entry)

        instance.start_reset_listener.assert_called_once()
        unload_callbacks = [c.args[0] for c in entry.async_on_unload.call_args_list]
        assert instance.cancel_reset_listener in unload_callbacks

    async def test_both_precipitation_coordinators_get_a_reset_timer(self):
        entry = _make_entry(data={
            **_BASE_DATA,
            CONF_STATION_ID: "11035",
            CONF_ENABLE_PRECIPITATION_LOCATION: True,
        })

        hass, _, instance = await self._setup(entry)

        station = hass.data[DOMAIN][entry.entry_id][DATA_PRECIPITATION_TODAY]
        station.start_reset_listener.assert_called_once()
        instance.start_reset_listener.assert_called_once()


class TestLocationCurrentConditional:
    """INCA-Istwerte am Standort (#113): Regel, Gebietsausschluss, Entitäten."""

    _QUIET = {
        CONF_ENABLE_WARNINGS: False, CONF_ENABLE_AIR_QUALITY: False,
        CONF_ENABLE_RAIN_NOWCAST: False,
    }

    @staticmethod
    async def _setup(entry, hass=None, **patches):
        hass = hass or _make_hass()
        mocks = {}
        names = (
            "GeoSphereCurrentCoordinator", "GeoSpherePrecipitationTodayCoordinator",
            "GeoSphereForecastCoordinator", "GeoSphereLocationCurrentCoordinator",
        )
        with ExitStack() as stack:
            for name in names:
                mocks[name] = stack.enter_context(patch(
                    f"{_PATCH_BASE}.{name}",
                    **patches.get(name, {"return_value": _make_coordinator_mock()}),
                ))
            mock_er = stack.enter_context(patch(f"{_PATCH_BASE}.er"))
            mock_er.async_entries_for_config_entry.return_value = patches.get("registered", [])
            from custom_components.geosphere_austria_plus import async_setup_entry
            await async_setup_entry(hass, entry)
        return hass.data[DOMAIN][entry.entry_id], mocks, mock_er.async_get.return_value

    @pytest.mark.parametrize(
        ("data", "options", "created"),
        [
            ({}, {}, True),
            ({CONF_STATION_ID: "11035"}, {}, False),
            ({CONF_STATION_ID: "11035", CONF_ENABLE_LOCATION_CURRENT: True}, {}, True),
            ({CONF_ENABLE_LOCATION_CURRENT: False}, {}, False),
            ({CONF_ENABLE_LOCATION_CURRENT: True}, {CONF_ENABLE_LOCATION_CURRENT: False}, False),
            # Upgrade: Nur der ältere Schalter ist gespeichert, er sagt nichts über diesen.
            ({CONF_ENABLE_PRECIPITATION_LOCATION: False}, {}, True),
            ({}, {CONF_ENABLE_PRECIPITATION_LOCATION: False, CONF_STATION_ID: ""}, True),
        ],
    )
    async def test_created_only_when_effectively_enabled(self, data, options, created):
        entry = _make_entry(data={**_BASE_DATA, **self._QUIET, **data}, options=options)
        coordinators, mocks, _ = await self._setup(entry)
        mock_class = mocks["GeoSphereLocationCurrentCoordinator"]
        assert (DATA_LOCATION_CURRENT in coordinators) is created
        assert mock_class.call_count == int(created)
        if created:
            assert mock_class.call_args.args[1:] == (48.21, 16.37)
            mock_class.return_value.async_refresh.assert_awaited_once()
            mock_class.return_value.start_reset_listener.assert_not_called()

    async def test_alignment_does_not_take_the_analysis_for_a_station(self):
        entry = _make_entry(data={**_BASE_DATA, **self._QUIET, "forecast_alignment": True})
        coordinators, mocks, _ = await self._setup(entry)
        assert DATA_CURRENT not in coordinators
        assert mocks["GeoSphereForecastCoordinator"].call_args.kwargs["station_point"] is None

    async def test_outside_the_domain_each_coordinator_warns_once(self, caplog):
        """Mit echten Koordinatoren; Warnung und Stopp gelten je Koordinator (#115)."""
        from custom_components.geosphere_austria_plus.api import (
            GeoSphereApi,
            GeoSphereOutOfDomainError,
        )
        from custom_components.geosphere_austria_plus.coordinator import (
            GeoSphereLocationCurrentCoordinator,
            GeoSpherePrecipitationLocationCoordinator,
        )

        outside = AsyncMock(side_effect=GeoSphereOutOfDomainError("outside"))
        entry = _make_entry(data={**_BASE_DATA, **self._QUIET})
        with (
            patch.object(GeoSphereApi, "get_current_location", outside),
            patch.object(GeoSphereApi, "get_precipitation_today_location", outside),
            patch(
                f"{_PATCH_BASE}.GeoSpherePrecipitationLocationCoordinator",
                GeoSpherePrecipitationLocationCoordinator,
            ),
            patch("custom_components.geosphere_austria_plus.coordinator.async_track_time_change"),
            caplog.at_level(logging.WARNING),
        ):
            coordinators, _, _ = await self._setup(entry, GeoSphereLocationCurrentCoordinator={
                "new": GeoSphereLocationCurrentCoordinator,
            })
        assert outside.await_count == 2
        assert ["außerhalb des INCA-Gebiets" in r.getMessage() for r in caplog.records] == [True, True]
        for key in (DATA_LOCATION_CURRENT, DATA_PRECIPITATION_LOCATION):
            assert coordinators[key].update_interval is None
            assert coordinators[key].last_update_success is False

    @staticmethod
    def _registered(entry, keys):
        return [
            MagicMock(unique_id=f"geosphere_plus_{entry.entry_id}_{key}", entity_id=f"sensor.{key}")
            for key in keys
        ]

    @pytest.mark.parametrize("enabled", [True, False])
    async def test_cleanup_touches_only_the_location_entities(self, enabled):
        """Beide Quellen nebeneinander: Abschalten entfernt genau die acht Standort-Entitäten."""
        from custom_components.geosphere_austria_plus import sensor

        location = {
            "temperature_location", "humidity_location", "dew_point_location",
            "wind_speed_location", "wind_direction_location", "pressure_reduced_location",
            "global_radiation_location", "analysis_time_location",
        }
        station = {
            "temperature", "dew_point", "humidity", "wind_direction", "wind_speed", "wind_gust",
            "pressure", "pressure_reduced", "precipitation", "sunshine_duration", "snow_height",
            "global_radiation", "soil_temperature_10cm", "precipitation_today", "precipitation_total",
        }
        entry = _make_entry(data={
            **_BASE_DATA, **self._QUIET, CONF_STATION_ID: "11035",
            CONF_ENABLE_LOCATION_CURRENT: enabled,
        })
        hass = _make_hass()
        added = []

        async def forward(_entry, _platforms):
            await sensor.async_setup_entry(hass, entry, added.extend)

        hass.config_entries.async_forward_entry_setups = AsyncMock(side_effect=forward)
        _, _, registry = await self._setup(
            entry, hass, registered=self._registered(entry, sorted(station | location))
        )

        prefix = f"geosphere_plus_{entry.entry_id}_"
        ids = [e.unique_id.removeprefix(prefix) for e in added]
        assert len(ids) == len(set(ids))
        assert set(ids) == (station | location if enabled else station)
        removed = {c.args[0].removeprefix("sensor.") for c in registry.async_remove.call_args_list}
        assert removed == (set() if enabled else location)


class TestRainNowcast:
    """Regen-Nowcast (#131): Schalter, Entitäten beider Plattformen, Timer."""

    _QUIET = {CONF_ENABLE_WARNINGS: False, CONF_ENABLE_AIR_QUALITY: False}
    _KEYS = {"rain_start", "rain_end", "precipitation_next_hour", "rain_expected"}

    @staticmethod
    async def _setup(entry, *, registered=(), fails=False):
        """Setup mit echtem Nowcast-Coordinator, echten Sensor-Plattformen und gemocktem Rest."""
        from custom_components.geosphere_austria_plus import (
            async_setup_entry, binary_sensor, sensor,
        )
        from custom_components.geosphere_austria_plus.api import GeoSphereApi, GeoSphereApiError
        from custom_components.geosphere_austria_plus.coordinator import (
            GeoSphereRainNowcastCoordinator,
        )

        hass = _make_hass()
        added = []

        async def forward(_entry, platforms):
            # Nur weitergeleitete Plattformen einrichten, wie Home Assistant
            for name, platform in ((Platform.SENSOR, sensor), (Platform.BINARY_SENSOR, binary_sensor)):
                if name in platforms:
                    await platform.async_setup_entry(hass, entry, added.extend)

        hass.config_entries.async_forward_entry_setups = AsyncMock(side_effect=forward)
        fetch = AsyncMock(
            **({"side_effect": GeoSphereApiError("down")} if fails else {"return_value": {
                "reference_time": datetime.now(timezone.utc), "steps": [],
            }})
        )
        removers = []

        def track(*_args, **_kwargs):
            removers.append(MagicMock())
            return removers[-1]

        with ExitStack() as stack:
            for name in (
                "GeoSphereCurrentCoordinator", "GeoSpherePrecipitationTodayCoordinator",
                "GeoSphereForecastCoordinator",
            ):
                stack.enter_context(
                    patch(f"{_PATCH_BASE}.{name}", return_value=_make_coordinator_mock())
                )
            stack.enter_context(patch(
                f"{_PATCH_BASE}.GeoSphereRainNowcastCoordinator", GeoSphereRainNowcastCoordinator
            ))
            stack.enter_context(patch.object(GeoSphereApi, "get_rain_nowcast", fetch))
            tracker = stack.enter_context(patch(
                f"{_PATCH_BASE}.coordinator.async_track_time_change", side_effect=track
            ))
            mock_er = stack.enter_context(patch(f"{_PATCH_BASE}.er"))
            mock_er.async_entries_for_config_entry.return_value = list(registered)
            await async_setup_entry(hass, entry)
        prefix = f"geosphere_plus_{entry.entry_id}_"
        rain = [e for e in added if e.unique_id.removeprefix(prefix) in TestRainNowcast._KEYS]
        return hass, rain, mock_er.async_get.return_value, tracker, removers

    def _entry(self, data=None, options=None):
        return _make_entry(data={**_BASE_DATA, **self._QUIET, **(data or {})}, options=options)

    def _registered(self, entry):
        return [
            MagicMock(unique_id=f"geosphere_plus_{entry.entry_id}_{key}", entity_id=key)
            for key in sorted(self._KEYS)
        ]

    @pytest.mark.parametrize(("data", "options", "created"), [
        ({}, {}, False),                                  # bestehender Eintrag ohne Schlüssel
        ({CONF_STATION_ID: "11035"}, {}, False),          # Station ändert den Standard nicht
        ({CONF_ENABLE_RAIN_NOWCAST: True}, {}, True),
        ({CONF_ENABLE_RAIN_NOWCAST: True, CONF_FORECAST_MODELS: []}, {}, True),
        ({CONF_ENABLE_RAIN_NOWCAST: True}, {CONF_ENABLE_RAIN_NOWCAST: False}, False),
        ({CONF_ENABLE_RAIN_NOWCAST: False}, {CONF_ENABLE_RAIN_NOWCAST: True}, True),
    ])
    async def test_switch_and_cleanup(self, data, options, created):
        """An: vier Entitäten am selben Gerät, keine wird aufgeräumt. Aus: alle vier entfernt."""
        entry = self._entry(data, options)
        hass, rain, registry, _, _ = await self._setup(entry, registered=self._registered(entry))
        assert (DATA_RAIN_NOWCAST in hass.data[DOMAIN][entry.entry_id]) is created
        assert len(rain) == (4 if created else 0)
        assert all(e._attr_device_info["identifiers"] == {(DOMAIN, entry.entry_id)} for e in rain)
        removed = {c.args[0] for c in registry.async_remove.call_args_list}
        assert removed == (set() if created else self._KEYS)

    async def test_entities_survive_a_failed_first_fetch(self):
        entry = self._entry({CONF_ENABLE_RAIN_NOWCAST: True})
        _, rain, registry, tracker, _ = await self._setup(
            entry, registered=self._registered(entry), fails=True
        )
        assert len(rain) == 4
        assert [e.available for e in rain] == [False] * 4
        registry.async_remove.assert_not_called()
        tracker.assert_called_once()

    async def test_quarter_timer_only_updates_the_entities(self):
        entry = self._entry({CONF_ENABLE_RAIN_NOWCAST: True})
        hass, _, _, tracker, _ = await self._setup(entry)
        coordinator = hass.data[DOMAIN][entry.entry_id][DATA_RAIN_NOWCAST]
        tracker.assert_called_once()
        assert tracker.call_args.kwargs == {"minute": [0, 15, 30, 45], "second": 0}
        fire = tracker.call_args.args[1]
        assert fire._hass_callback is True

        coordinator._api.get_rain_nowcast = AsyncMock()
        listener = MagicMock()
        coordinator.async_add_listener(listener)
        fire(datetime.now(timezone.utc))
        listener.assert_called_once_with()
        coordinator._api.get_rain_nowcast.assert_not_called()
        hass.async_create_task.assert_not_called()

    async def test_both_unload_paths_cancel_the_timer_once(self):
        from custom_components.geosphere_austria_plus import async_unload_entry

        entry = self._entry({CONF_ENABLE_RAIN_NOWCAST: True})
        hass, _, _, _, removers = await self._setup(entry)
        coordinator = hass.data[DOMAIN][entry.entry_id][DATA_RAIN_NOWCAST]
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)

        await async_unload_entry(hass, entry)
        removers[0].assert_called_once_with()
        callbacks = [c.args[0] for c in entry.async_on_unload.call_args_list]
        assert coordinator.cancel_quarter_listener in callbacks
        coordinator.cancel_quarter_listener()
        removers[0].assert_called_once_with()

    async def test_timer_start_is_idempotent_and_restartable(self):
        entry = self._entry({CONF_ENABLE_RAIN_NOWCAST: True})
        hass, _, _, _, removers = await self._setup(entry)
        coordinator = hass.data[DOMAIN][entry.entry_id][DATA_RAIN_NOWCAST]
        with patch(f"{_PATCH_BASE}.coordinator.async_track_time_change") as tracker:
            coordinator.start_quarter_listener()
            tracker.assert_not_called()
            coordinator.cancel_quarter_listener()
            coordinator.start_quarter_listener()
            tracker.assert_called_once()


class TestWarningBoundaryTimer:
    """Einmal-Timer der Warnsensoren (#138): Start, Abmeldung, Aufräumen."""

    _KEYS = {"warning_level", "current_warning_level", "upcoming_warning_level"}

    @staticmethod
    async def _setup(entry, *, registered=(), warnings=()):
        """Setup mit echtem Warnungs-Coordinator, echter Sensor-Plattform und gemocktem Rest."""
        from custom_components.geosphere_austria_plus import async_setup_entry, sensor
        from custom_components.geosphere_austria_plus.api import GeoSphereApi
        from custom_components.geosphere_austria_plus.coordinator import (
            GeoSphereWarningsCoordinator,
        )

        hass = _make_hass()
        added, log = [], []

        async def forward(_entry, _platforms):
            await sensor.async_setup_entry(hass, entry, added.extend)

        hass.config_entries.async_forward_entry_setups = AsyncMock(side_effect=forward)
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
        entry.async_on_unload.side_effect = lambda func: log.append(("on_unload", func))

        def track(_hass, _action, point):
            remove = MagicMock()
            log.append(("timer", point, remove))
            return remove

        with ExitStack() as stack:
            for name in ("GeoSphereForecastCoordinator", "GeoSphereAirQualityCoordinator"):
                stack.enter_context(
                    patch(f"{_PATCH_BASE}.{name}", return_value=_make_coordinator_mock())
                )
            stack.enter_context(patch(
                f"{_PATCH_BASE}.GeoSphereWarningsCoordinator", GeoSphereWarningsCoordinator
            ))
            stack.enter_context(patch.object(
                GeoSphereApi, "get_warnings", AsyncMock(return_value=list(warnings))
            ))
            stack.enter_context(patch(
                f"{_PATCH_BASE}.coordinator.async_track_point_in_utc_time", side_effect=track
            ))
            mock_er = stack.enter_context(patch(f"{_PATCH_BASE}.er"))
            mock_er.async_entries_for_config_entry.return_value = list(registered)
            await async_setup_entry(hass, entry)
        prefix = f"geosphere_plus_{entry.entry_id}_"
        keys = {e.unique_id.removeprefix(prefix) for e in added} & TestWarningBoundaryTimer._KEYS
        return hass, keys, mock_er.async_get.return_value, log

    @staticmethod
    def _announced():
        begin = int(datetime.now(timezone.utc).timestamp()) + 3600
        return {"type_id": 1, "level": 2, "begin": begin, "end": None, "text": ""}

    @pytest.mark.parametrize("enabled", [True, False])
    async def test_entities_follow_the_existing_switch(self, enabled):
        entry = _make_entry(data={**_BASE_DATA, CONF_ENABLE_WARNINGS: enabled})
        registered = [
            MagicMock(unique_id=f"geosphere_plus_{entry.entry_id}_{key}", entity_id=key)
            for key in sorted(self._KEYS)
        ]
        _, keys, registry, log = await self._setup(
            entry, registered=registered, warnings=[self._announced()]
        )
        assert keys == (self._KEYS if enabled else set())
        removed = {c.args[0] for c in registry.async_remove.call_args_list}
        assert removed == (set() if enabled else self._KEYS)
        assert len([e for e in log if e[0] == "timer"]) == int(enabled)

    async def test_unload_callback_is_registered_first_and_cancels(self):
        entry = _make_entry(data=_BASE_DATA)
        warning = self._announced()
        hass, _, _, log = await self._setup(entry, warnings=[warning])
        coordinator = hass.data[DOMAIN][entry.entry_id][DATA_WARNINGS]

        position = log.index(("on_unload", coordinator.cancel_boundary_listener))
        (index, timer), = [(i, e) for i, e in enumerate(log) if e[0] == "timer"]
        assert position < index
        assert timer[1].timestamp() == warning["begin"]

        log[position][1]()
        timer[2].assert_called_once_with()

    async def test_unload_entry_cancels_the_timer(self):
        from custom_components.geosphere_austria_plus import async_unload_entry

        entry = _make_entry(data=_BASE_DATA)
        hass, _, _, log = await self._setup(entry, warnings=[self._announced()])
        coordinator = hass.data[DOMAIN][entry.entry_id][DATA_WARNINGS]
        remove = next(e[2] for e in log if e[0] == "timer")

        assert await async_unload_entry(hass, entry) is True
        remove.assert_called_once_with()
        coordinator.cancel_boundary_listener()
        remove.assert_called_once_with()


class TestFirstRefreshFailure:
    """Ein fehlgeschlagener erster Abruf darf optionale Quellen nicht entfernen."""

    @staticmethod
    async def _setup(hass, entry, failing_class=None, registered=()):
        """Einrichtung mit gemockten Coordinatoren; liefert (failing_mock, registry_mock)."""
        failing = _make_coordinator_mock(raises=True)
        with ExitStack() as stack:
            for class_name, _, _ in _OPTIONAL_SOURCES:
                instance = failing if class_name == failing_class else _make_coordinator_mock()
                stack.enter_context(
                    patch(f"{_PATCH_BASE}.{class_name}", return_value=instance)
                )
            stack.enter_context(
                patch(
                    f"{_PATCH_BASE}.GeoSphereForecastCoordinator",
                    return_value=_make_coordinator_mock(),
                )
            )
            mock_er = stack.enter_context(patch(f"{_PATCH_BASE}.er"))
            mock_er.async_entries_for_config_entry.return_value = list(registered)
            from custom_components.geosphere_austria_plus import async_setup_entry
            await async_setup_entry(hass, entry)
        return failing, mock_er.async_get.return_value

    @pytest.mark.parametrize(("class_name", "data_key", "config"), _OPTIONAL_SOURCES)
    async def test_optional_coordinator_is_kept(self, class_name, data_key, config, caplog):
        entry = _make_entry(data={**_BASE_DATA, **config})
        hass = _make_hass()

        with caplog.at_level(logging.WARNING):
            failing, _ = await self._setup(hass, entry, failing_class=class_name)

        failing.async_refresh.assert_awaited_once()
        assert hass.data[DOMAIN][entry.entry_id][data_key] is failing
        assert "nicht verfügbar" in caplog.text

    async def test_successful_first_refresh_logs_no_warning(self, caplog):
        entry = _make_entry(data={**_BASE_DATA, CONF_STATION_ID: "11035"})
        hass = _make_hass()

        with caplog.at_level(logging.WARNING):
            await self._setup(hass, entry)

        assert "nicht verfügbar" not in caplog.text

    async def test_alignment_registers_station_retry_on_tawes_updates(self):
        """Mit Angleichung und Station holt jedes TAWES-Update fehlende Stationsreihen nach (#92)."""
        entry = _make_entry(
            data={**_BASE_DATA, CONF_STATION_ID: "11035", "forecast_alignment": True}
        )
        hass = _make_hass()
        await self._setup(hass, entry)
        current = hass.data[DOMAIN][entry.entry_id][DATA_CURRENT]
        current.async_add_listener.assert_called_once()
        remove = current.async_add_listener.return_value
        remove.assert_not_called()

        hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
        from custom_components.geosphere_austria_plus import async_unload_entry
        await async_unload_entry(hass, entry)
        # Genau einmal: Home Assistant wirft beim zweiten Abmelden KeyError.
        remove.assert_called_once_with()
        assert remove not in [call.args[0] for call in entry.async_on_unload.call_args_list]

    async def test_no_station_retry_listener_without_alignment(self):
        entry = _make_entry(data={**_BASE_DATA, CONF_STATION_ID: "11035"})
        hass = _make_hass()
        await self._setup(hass, entry)
        current = hass.data[DOMAIN][entry.entry_id][DATA_CURRENT]
        current.async_add_listener.assert_not_called()

    async def test_real_open_meteo_coordinator_fetches_during_setup(self):
        """Ohne Klassen-Mock: Die Einrichtung muss den ersten Abruf wirklich ausführen.

        Die übrigen Tests ersetzen die Coordinator-Klassen und hätten deshalb
        nicht bemerkt, dass async_refresh zur Laufzeit ein No-op war.
        """
        entry = _make_entry(data={
            **_BASE_DATA,
            CONF_ENABLE_WARNINGS: False,
            CONF_ENABLE_AIR_QUALITY: False,
            CONF_ENABLE_OPEN_METEO: True,
        })
        hass = _make_hass()
        days = [{"datetime": "2026-11-20T00:00:00+00:00", "condition": "sunny"}]

        with (
            patch(
                f"{_PATCH_BASE}.GeoSphereForecastCoordinator",
                return_value=_make_coordinator_mock(),
            ),
            patch(
                f"{_PATCH_BASE}.coordinator.fetch_open_meteo_daily",
                new=AsyncMock(return_value=days),
            ) as fetch,
            patch(f"{_PATCH_BASE}.er") as mock_er,
        ):
            mock_er.async_entries_for_config_entry.return_value = []
            from custom_components.geosphere_austria_plus import async_setup_entry
            await async_setup_entry(hass, entry)

        fetch.assert_awaited_once()
        assert hass.data[DOMAIN][entry.entry_id][DATA_OPEN_METEO_DAILY].data == days

    async def _setup_with_failing(self, hass, **failing):
        """Eintrag mit Station einrichten; failing nennt die gescheiterten Quellen."""
        classes = {
            "GeoSphereCurrentCoordinator": "current",
            "GeoSpherePrecipitationTodayCoordinator": "precipitation",
            "GeoSphereForecastCoordinator": "forecast",
        }
        mocks = {
            key: _make_coordinator_mock(raises=failing.get(key, False))
            for key in classes.values()
        }
        entry = _make_entry(data={
            **_BASE_DATA,
            CONF_STATION_ID: "11035",
            CONF_ENABLE_WARNINGS: False,
            CONF_ENABLE_AIR_QUALITY: False,
        })
        with ExitStack() as stack:
            for name, key in classes.items():
                stack.enter_context(patch(f"{_PATCH_BASE}.{name}", return_value=mocks[key]))
            mock_er = stack.enter_context(patch(f"{_PATCH_BASE}.er"))
            mock_er.async_entries_for_config_entry.return_value = []
            from custom_components.geosphere_austria_plus import async_setup_entry
            try:
                assert await async_setup_entry(hass, entry) is True
            finally:
                self.mocks = mocks
        return hass.data[DOMAIN][entry.entry_id]

    async def test_failed_forecast_does_not_abort_setup(self, caplog):
        """Station und Warnungen laufen auch ohne das Vorhersagemodell (#167)."""
        with caplog.at_level(logging.WARNING):
            coordinators = await self._setup_with_failing(_make_hass(), forecast=True)

        self.mocks["forecast"].async_first_refresh.assert_awaited_once_with()
        assert coordinators["forecasts"] == {DEFAULT_FORECAST_MODEL: self.mocks["forecast"]}
        warnings = [m for m in caplog.messages if "nicht verfügbar" in m]
        assert len(warnings) == 1
        assert warnings[0].startswith(f"Vorhersage {DEFAULT_FORECAST_MODEL} beim Start")

    async def test_working_forecast_is_enough(self):
        await self._setup_with_failing(_make_hass(), current=True, precipitation=True)

    async def test_setup_is_retried_when_no_source_answers(self):
        hass = _make_hass()
        with pytest.raises(ConfigEntryNotReady) as exc:
            await self._setup_with_failing(hass, current=True, precipitation=True, forecast=True)

        assert exc.value.translation_key == "no_source_available"
        self.mocks["precipitation"].start_reset_listener.assert_not_called()
        hass.config_entries.async_forward_entry_setups.assert_not_awaited()

    async def test_successful_setup_starts_reset_timer_and_registers_unload(self):
        entry = _make_entry(data={
            **_BASE_DATA,
            CONF_STATION_ID: "11035",
            CONF_ENABLE_WARNINGS: False,
            CONF_ENABLE_AIR_QUALITY: False,
        })
        hass = _make_hass()
        precip_mock = _make_coordinator_mock()

        with (
            patch(f"{_PATCH_BASE}.GeoSphereCurrentCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSpherePrecipitationTodayCoordinator", return_value=precip_mock),
            patch(f"{_PATCH_BASE}.GeoSphereForecastCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.er") as mock_er,
        ):
            mock_er.async_entries_for_config_entry.return_value = []
            from custom_components.geosphere_austria_plus import async_setup_entry
            await async_setup_entry(hass, entry)

        precip_mock.start_reset_listener.assert_called_once()
        unload_callbacks = [c.args[0] for c in entry.async_on_unload.call_args_list]
        assert precip_mock.cancel_reset_listener in unload_callbacks

    @staticmethod
    def _forward_to_sensor_platform(hass):
        """Lässt async_forward_entry_setups die echte Sensor-Plattform einrichten."""
        async def _forward(entry, _platforms):
            from custom_components.geosphere_austria_plus import sensor
            await sensor.async_setup_entry(hass, entry, MagicMock())

        hass.config_entries.async_forward_entry_setups = AsyncMock(side_effect=_forward)

    async def test_tawes_entities_survive_failed_first_refresh(self):
        entry = _make_entry(data={
            **_BASE_DATA,
            CONF_STATION_ID: "11035",
            CONF_ENABLE_WARNINGS: False,
            CONF_ENABLE_AIR_QUALITY: False,
        })
        hass = _make_hass()
        self._forward_to_sensor_platform(hass)
        registered = MagicMock()
        registered.unique_id = f"geosphere_plus_{entry.entry_id}_temperature"

        _, registry = await self._setup(
            hass, entry, failing_class="GeoSphereCurrentCoordinator", registered=[registered]
        )

        registry.async_remove.assert_not_called()

    async def test_tawes_entities_removed_when_station_deselected(self):
        entry = _make_entry(data={
            **_BASE_DATA,
            CONF_ENABLE_WARNINGS: False,
            CONF_ENABLE_AIR_QUALITY: False,
        })
        hass = _make_hass()
        self._forward_to_sensor_platform(hass)
        registered = MagicMock()
        registered.unique_id = f"geosphere_plus_{entry.entry_id}_temperature"

        _, registry = await self._setup(hass, entry, registered=[registered])

        registry.async_remove.assert_called_once_with(registered.entity_id)

    async def test_precipitation_today_entity_survives_failed_first_refresh(self):
        entry = _make_entry(data={
            **_BASE_DATA,
            CONF_STATION_ID: "11035",
            CONF_ENABLE_WARNINGS: False,
            CONF_ENABLE_AIR_QUALITY: False,
        })
        hass = _make_hass()
        self._forward_to_sensor_platform(hass)
        registered = MagicMock()
        registered.unique_id = f"geosphere_plus_{entry.entry_id}_precipitation_today"

        _, registry = await self._setup(
            hass,
            entry,
            failing_class="GeoSpherePrecipitationTodayCoordinator",
            registered=[registered],
        )

        registry.async_remove.assert_not_called()

    async def test_precipitation_today_entity_removed_when_station_deselected(self):
        entry = _make_entry(data={
            **_BASE_DATA,
            CONF_ENABLE_WARNINGS: False,
            CONF_ENABLE_AIR_QUALITY: False,
        })
        hass = _make_hass()
        self._forward_to_sensor_platform(hass)
        registered = MagicMock()
        registered.unique_id = f"geosphere_plus_{entry.entry_id}_precipitation_today"

        _, registry = await self._setup(hass, entry, registered=[registered])

        registry.async_remove.assert_called_once_with(registered.entity_id)


class TestAsyncUnloadEntry:
    async def test_unload_removes_entry_from_hass_data(self):
        entry = _make_entry(data=_BASE_DATA)
        hass = _make_hass()
        hass.data = {DOMAIN: {entry.entry_id: {"some": "data"}}}
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)

        from custom_components.geosphere_austria_plus import async_unload_entry
        result = await async_unload_entry(hass, entry)

        assert result is True
        assert entry.entry_id not in hass.data[DOMAIN]

    async def test_unload_keeps_entry_when_unload_fails(self):
        entry = _make_entry(data=_BASE_DATA)
        hass = _make_hass()
        hass.data = {DOMAIN: {entry.entry_id: {"some": "data"}}}
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=False)

        from custom_components.geosphere_austria_plus import async_unload_entry
        result = await async_unload_entry(hass, entry)

        assert result is False
        assert entry.entry_id in hass.data[DOMAIN]

    async def test_unload_cancels_pending_retries_on_all_coordinators(self):
        """H2: Beim Unload müssen alle Coordinator-Retry-Timer/Tasks abgebrochen
        werden — sowohl Top-Level- als auch DATA_FORECASTS-Coordinatoren."""
        entry = _make_entry(data=_BASE_DATA)
        hass = _make_hass()
        # Coordinator-Mocks, die stop_retries haben
        top_coord = MagicMock()
        top_coord.stop_retries = MagicMock()
        nested_coord = MagicMock()
        nested_coord.stop_retries = MagicMock()
        location_coord = MagicMock()

        coordinators = {
            DATA_CURRENT: top_coord,
            DATA_LOCATION_CURRENT: location_coord,
            DATA_FORECASTS: {"nwp-v2-1h-1km": nested_coord},
            "_active_unique_ids": set(),  # Strings/Sets ohne stop_retries
        }
        hass.data = {DOMAIN: {entry.entry_id: coordinators}}
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)

        from custom_components.geosphere_austria_plus import async_unload_entry
        await async_unload_entry(hass, entry)

        top_coord.stop_retries.assert_called_once()
        nested_coord.stop_retries.assert_called_once()
        location_coord.stop_retries.assert_called_once()

    async def test_unload_cancels_reset_listener(self):
        entry = _make_entry(data=_BASE_DATA)
        hass = _make_hass()
        precip_coord = MagicMock()
        precip_coord.stop_retries = MagicMock()
        precip_coord.cancel_reset_listener = MagicMock()

        hass.data = {DOMAIN: {entry.entry_id: {DATA_PRECIPITATION_TODAY: precip_coord}}}
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)

        from custom_components.geosphere_austria_plus import async_unload_entry
        await async_unload_entry(hass, entry)

        precip_coord.stop_retries.assert_called_once()
        precip_coord.cancel_reset_listener.assert_called_once()


class TestDeprecationIssue:
    async def test_legacy_forecast_model_creates_issue(self):
        """Eintrag mit altem forecast_model-Schlüssel → Repair-Issue wird angelegt."""
        entry = _make_entry(data={
            CONF_LATITUDE: 48.21,
            CONF_LONGITUDE: 16.37,
            CONF_FORECAST_MODEL: "nwp-v2-1h-1km",  # legacy key, no forecast_models
        })
        hass = _make_hass()

        with (
            patch(f"{_PATCH_BASE}.GeoSphereForecastCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereWarningsCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereAirQualityCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.er") as mock_er,
            patch(f"{_PATCH_BASE}.ir") as mock_ir,
        ):
            mock_er.async_entries_for_config_entry.return_value = []
            from custom_components.geosphere_austria_plus import async_setup_entry
            await async_setup_entry(hass, entry)

        mock_ir.async_create_issue.assert_called_once()
        # Issue-ID enthält die entry_id für Uniqueness
        call = mock_ir.async_create_issue.call_args
        assert call.args[1] == DOMAIN
        assert "deprecated_forecast_model" in call.args[2]
        assert entry.entry_id in call.args[2]

    async def test_new_forecast_models_deletes_legacy_issue(self):
        """Eintrag mit neuem forecast_models-Schlüssel → eventuelles Altissue löschen."""
        entry = _make_entry(data=_BASE_DATA)  # _BASE_DATA enthält CONF_FORECAST_MODELS
        hass = _make_hass()

        with (
            patch(f"{_PATCH_BASE}.GeoSphereForecastCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereWarningsCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereAirQualityCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.er") as mock_er,
            patch(f"{_PATCH_BASE}.ir") as mock_ir,
        ):
            mock_er.async_entries_for_config_entry.return_value = []
            from custom_components.geosphere_austria_plus import async_setup_entry
            await async_setup_entry(hass, entry)

        mock_ir.async_create_issue.assert_not_called()
        mock_ir.async_delete_issue.assert_called_once()


class TestActiveUniqueIdsCleanup:
    async def test_active_unique_ids_initialized_upfront(self):
        """H3: _active_unique_ids muss vor async_forward_entry_setups
        im coordinators-Dict existieren, damit Plattformen es nutzen können —
        auch wenn eine Plattform mid-setup crashed."""
        entry = _make_entry(data=_BASE_DATA)
        hass = _make_hass()

        captured = {}

        async def _capture_coordinators_state(_entry, _platforms):
            # Snapshot zum Zeitpunkt des Forward-Calls
            captured["coords"] = dict(hass.data[DOMAIN][_entry.entry_id])

        hass.config_entries.async_forward_entry_setups = AsyncMock(
            side_effect=_capture_coordinators_state
        )

        with (
            patch(f"{_PATCH_BASE}.GeoSphereForecastCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereWarningsCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereAirQualityCoordinator", return_value=_make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.er") as mock_er,
        ):
            mock_er.async_entries_for_config_entry.return_value = []
            from custom_components.geosphere_austria_plus import async_setup_entry
            await async_setup_entry(hass, entry)

        # Beim forward_entry_setups-Aufruf MUSS der Key bereits vorhanden sein.
        assert "_active_unique_ids" in captured["coords"]
        assert isinstance(captured["coords"]["_active_unique_ids"], set)


class TestAsyncMigrateEntry:
    """v1 → v2: eingestellte GeoSphere-Modelle (04.11.2026) auf Nachfolger umstellen."""

    async def _migrate(self, entry):
        hass = _make_hass()
        with patch(f"{_PATCH_BASE}.er") as mock_er:
            mock_er.async_migrate_entries = AsyncMock()
            from custom_components.geosphere_austria_plus import async_migrate_entry
            result = await async_migrate_entry(hass, entry)
        return result, hass, mock_er

    def _v1_entry(self, data=None, options=None):
        entry = _make_entry(data=data, options=options)
        entry.version = 1
        return entry

    async def test_migrates_model_ids_in_data_and_options(self):
        entry = self._v1_entry(
            data={**_BASE_DATA, CONF_FORECAST_MODELS: ["nwp-v1-1h-2500m", "nowcast-v1-15min-1km"]},
            options={CONF_FORECAST_MODELS: ["ensemble-v1-1h-2500m", "nwp-v1-1h-2500m"]},
        )
        result, hass, _ = await self._migrate(entry)

        assert result is True
        kwargs = hass.config_entries.async_update_entry.call_args.kwargs
        assert kwargs["version"] == 2
        assert kwargs["data"][CONF_FORECAST_MODELS] == ["nwp-v2-1h-1km", "nowcast-v1-15min-1km"]
        assert kwargs["options"][CONF_FORECAST_MODELS] == ["ensemble-v2-1h-1km", "nwp-v2-1h-1km"]
        # Übrige Felder bleiben erhalten
        assert kwargs["data"][CONF_LATITUDE] == 48.21

    async def test_migrates_legacy_single_model_key(self):
        entry = self._v1_entry(data={CONF_LATITUDE: 48.21, CONF_LONGITUDE: 16.37,
                                     CONF_FORECAST_MODEL: "ensemble-v1-1h-2500m"})
        _, hass, _ = await self._migrate(entry)

        kwargs = hass.config_entries.async_update_entry.call_args.kwargs
        assert kwargs["data"][CONF_FORECAST_MODEL] == "ensemble-v2-1h-1km"
        assert CONF_FORECAST_MODELS not in kwargs["data"]
        assert kwargs["options"] == {}

    async def test_deduplicates_after_mapping(self):
        entry = self._v1_entry(
            data={**_BASE_DATA, CONF_FORECAST_MODELS: ["nwp-v1-1h-2500m", "nwp-v2-1h-1km"]},
        )
        _, hass, _ = await self._migrate(entry)

        kwargs = hass.config_entries.async_update_entry.call_args.kwargs
        assert kwargs["data"][CONF_FORECAST_MODELS] == ["nwp-v2-1h-1km"]

    async def test_migrates_weather_entity_unique_ids(self):
        entry = self._v1_entry(data=_BASE_DATA)
        _, _, mock_er = await self._migrate(entry)

        mock_er.async_migrate_entries.assert_awaited_once()
        _hass, entry_id, migrate = mock_er.async_migrate_entries.call_args.args
        assert entry_id == "test_entry_id"

        def reg(unique_id):
            return MagicMock(unique_id=unique_id)

        assert migrate(reg("geosphere_plus_test_entry_id_nwp-v1-1h-2500m")) == {
            "new_unique_id": "geosphere_plus_test_entry_id_nwp-v2-1h-1km"
        }
        assert migrate(reg("geosphere_plus_test_entry_id_ensemble-v1-1h-2500m")) == {
            "new_unique_id": "geosphere_plus_test_entry_id_ensemble-v2-1h-1km"
        }
        # Nowcast und Sensoren bleiben unverändert
        assert migrate(reg("geosphere_plus_test_entry_id_nowcast-v1-15min-1km")) is None
        assert migrate(reg("geosphere_plus_test_entry_id_TL")) is None

    async def test_current_version_is_noop(self):
        entry = _make_entry(data=_BASE_DATA)
        entry.version = 2
        result, hass, mock_er = await self._migrate(entry)

        assert result is True
        hass.config_entries.async_update_entry.assert_not_called()
        mock_er.async_migrate_entries.assert_not_called()

    async def test_downgrade_from_future_version_fails(self):
        entry = _make_entry(data=_BASE_DATA)
        entry.version = 3
        result, hass, _ = await self._migrate(entry)

        assert result is False
        hass.config_entries.async_update_entry.assert_not_called()


class TestForecastHistory:
    """Gespeicherte Vorhersagestunden: laden, weitergeben, schließen, löschen (#156)."""

    KEY = f"{DOMAIN}.test_entry_id.forecast_hours"

    async def _setup(self, models):
        entry = _make_entry(data={**_BASE_DATA, CONF_FORECAST_MODELS: models})
        hass = _make_hass()
        with (
            patch(f"{_PATCH_BASE}.er") as mock_er,
            patch(
                f"{_PATCH_BASE}.GeoSphereForecastCoordinator",
                side_effect=lambda *_args, **_kwargs: _make_coordinator_mock(),
            ) as forecast,
            patch(f"{_PATCH_BASE}.GeoSphereWarningsCoordinator",
                  side_effect=lambda *_args, **_kwargs: _make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereAirQualityCoordinator",
                  side_effect=lambda *_args, **_kwargs: _make_coordinator_mock()),
            patch(f"{_PATCH_BASE}.GeoSphereOpenMeteoDailyCoordinator",
                  side_effect=lambda *_args, **_kwargs: _make_coordinator_mock()),
        ):
            from custom_components.geosphere_austria_plus import async_setup_entry

            mock_er.async_entries_for_config_entry.return_value = []
            assert await async_setup_entry(hass, entry) is True
        return hass, entry, forecast

    async def test_all_models_share_one_loaded_history(self):
        Store.files[self.KEY] = json.dumps({
            "lat": 48.21, "lon": 16.37,
            "models": {"nwp-v2-1h-1km": [{"datetime": "2026-12-29T00:00+00:00"}]},
        })
        hass, entry, forecast = await self._setup(["nwp-v2-1h-1km", "ensemble-v2-1h-1km"])
        histories = [call.kwargs["history"] for call in forecast.call_args_list]
        assert len(histories) == 2
        assert histories[0] is histories[1]
        assert histories[0] is hass.data[DOMAIN][entry.entry_id][DATA_FORECAST_HISTORY]
        assert list(histories[0]._hours) == ["nwp-v2-1h-1km"]
        assert histories[0]._closed is False

    async def test_only_nowcast_removes_the_file(self):
        Store.files[self.KEY] = json.dumps({
            "lat": 48.21, "lon": 16.37,
            "models": {"nwp-v2-1h-1km": [{"datetime": "2026-12-29T00:00+00:00"}]},
        })
        await self._setup(["nowcast-v1-15min-1km"])
        assert self.KEY not in Store.files

    @pytest.mark.parametrize("error", [RuntimeError("Plattform"), asyncio.CancelledError()])
    async def test_failed_setup_waits_for_a_running_write(self, error):
        """Sonst schriebe das alte Setup in die Datei des nächsten oder nach dem Entfernen."""
        release, started, order = asyncio.Event(), asyncio.Event(), []

        async def _save(_self, _data):
            started.set()
            await release.wait()
            order.append("geschrieben")

        def _coordinator(*_args, history, **_kwargs):
            async def _refresh():
                hours = [{"datetime": "2026-12-29T12:00:00+00:00"}]
                midnight = datetime(2026, 12, 28, 23, tzinfo=timezone.utc)
                merge = asyncio.create_task(history.async_merge("nwp-v2-1h-1km", hours, midnight))
                await started.wait()
                merge.cancel()

            mock = _make_coordinator_mock()
            mock.async_first_refresh = _refresh
            return mock

        data = {**_BASE_DATA, CONF_ENABLE_WARNINGS: False, CONF_ENABLE_AIR_QUALITY: False}
        hass = _make_hass()
        hass.config_entries.async_forward_entry_setups.side_effect = error
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)

        with (
            patch.object(Store, "async_save", _save),
            patch(f"{_PATCH_BASE}.GeoSphereForecastCoordinator", side_effect=_coordinator),
        ):
            from custom_components.geosphere_austria_plus import async_setup_entry

            setup = asyncio.create_task(async_setup_entry(hass, _make_entry(data=data)))
            await started.wait()
            for _ in range(5):
                await asyncio.sleep(0)
            assert not setup.done()
            release.set()
            with pytest.raises(type(error)):
                await setup
        assert order == ["geschrieben"]

    async def test_unload_closes_and_remove_deletes(self):
        from custom_components.geosphere_austria_plus import (
            async_remove_entry,
            async_unload_entry,
        )

        hass, entry, _ = await self._setup(["nwp-v2-1h-1km"])
        history = hass.data[DOMAIN][entry.entry_id][DATA_FORECAST_HISTORY]
        hours = [{"datetime": "2026-12-29T12:00:00+00:00"}]
        midnight = datetime(2026, 12, 28, 23, tzinfo=timezone.utc)
        await history.async_merge("nwp-v2-1h-1km", hours, midnight)
        assert self.KEY in Store.files

        hass.config_entries.async_unload_platforms = AsyncMock(return_value=False)
        assert await async_unload_entry(hass, entry) is False
        assert history._closed is False
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
        assert await async_unload_entry(hass, entry) is True
        assert history._closed is True

        await async_remove_entry(hass, entry)
        await history.async_merge("nwp-v2-1h-1km", hours, midnight)
        assert self.KEY not in Store.files
