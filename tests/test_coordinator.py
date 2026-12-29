"""Tests für Coordinator-Fallback und Fibonacci-Retry bei API-Fehlern."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

# conftest already populated sys.modules with HA stubs.
# Import from the mocked module so isinstance checks match.
from homeassistant.helpers.update_coordinator import UpdateFailed as _UpdateFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator as _BaseCoordinator

from custom_components.geosphere_austria_plus.coordinator import (
    GeoSphereCurrentCoordinator,
    GeoSphereLocationCurrentCoordinator,
    GeoSphereRainNowcastCoordinator,
    GeoSpherePrecipitationLocationCoordinator,
    GeoSpherePrecipitationTodayCoordinator,
    GeoSphereForecastCoordinator,
    GeoSphereWarningsCoordinator,
    GeoSphereAirQualityCoordinator,
    GeoSphereOpenMeteoDailyCoordinator,
    _RETRY_INTERVALS,
    _monotonic,
)
from custom_components.geosphere_austria_plus import coordinator as coordinator_module
from custom_components.geosphere_austria_plus.const import (
    AIR_QUALITY_MAX_CACHE_AGE,
    CURRENT_MAX_CACHE_AGE,
    FORECAST_MAX_CACHE_AGE,
    INCA_MAX_CACHE_AGE,
    INCA_RESET_DEADLINE,
    NOWCAST_MAX_CACHE_AGE,
    PRECIPITATION_TODAY_RESET_DEADLINE,
    OPEN_METEO_MAX_CACHE_AGE,
    RAIN_NOWCAST_MAX_CACHE_AGE,
    WARNINGS_MAX_CACHE_AGE,
)
from custom_components.geosphere_austria_plus.api import GeoSphereApiError


# ---------------------------------------------------------------------------
# Hilfsfunktion
# ---------------------------------------------------------------------------

def _daily(data):
    """Teil der Koordinatordaten für den Tagessensor (ohne Felder des Gesamtzählers)."""
    return {k: v for k, v in data.items() if k not in ("day_sums", "has_rr")}


def _make_coordinator(cls, **kwargs):
    """Erstellt einen Koordinator mit gemocktem hass und API."""
    hass = MagicMock()
    coord = cls.__new__(cls)
    _BaseCoordinator.__init__(coord, hass=hass)
    coord._last_good_data = None
    # Frischer Cache-Zeitstempel: Tests, die _last_good_data direkt setzen,
    # prüfen das Verhalten innerhalb der Altersgrenze.
    coord._last_good_time = _monotonic()
    coord._max_cache_age = timedelta(minutes=60)
    coord._serving_cache = False
    coord._expiry_logged = False
    coord._retry_step = 0
    coord._cancel_retry = None
    coord._pending_retry_task = None
    coord._api = MagicMock()
    for k, v in kwargs.items():
        setattr(coord, k, v)
    return coord


# ---------------------------------------------------------------------------
# GeoSphereCurrentCoordinator – Basis-Fallback
# ---------------------------------------------------------------------------

class TestCurrentCoordinatorFallback:
    @pytest.mark.asyncio
    async def test_returns_fresh_data_on_success(self):
        coord = _make_coordinator(GeoSphereCurrentCoordinator, station_id="11035")
        fresh = {"TL": 20.0}
        coord._api.get_current = AsyncMock(return_value=fresh)

        result = await coord._async_update_data()

        assert result == fresh
        assert coord._last_good_data == fresh

    @pytest.mark.asyncio
    async def test_returns_cached_data_on_api_error(self):
        coord = _make_coordinator(GeoSphereCurrentCoordinator, station_id="11035")
        cached = {"TL": 18.5}
        coord._last_good_data = cached
        coord._api.get_current = AsyncMock(side_effect=GeoSphereApiError("timeout"))

        result = await coord._async_update_data()

        assert result == cached

    @pytest.mark.asyncio
    async def test_raises_update_failed_without_cache(self):
        coord = _make_coordinator(GeoSphereCurrentCoordinator, station_id="11035")
        coord._api.get_current = AsyncMock(side_effect=GeoSphereApiError("timeout"))

        with pytest.raises(_UpdateFailed):
            await coord._async_update_data()

    @pytest.mark.asyncio
    async def test_cache_is_updated_after_recovery(self):
        coord = _make_coordinator(GeoSphereCurrentCoordinator, station_id="11035")
        coord._last_good_data = {"TL": 18.5}
        new_data = {"TL": 22.0}
        coord._api.get_current = AsyncMock(return_value=new_data)

        result = await coord._async_update_data()

        assert result == new_data
        assert coord._last_good_data == new_data


# ---------------------------------------------------------------------------
# Retry-Mechanismus (_RetryMixin)
# ---------------------------------------------------------------------------

class TestRetryMechanism:
    @pytest.mark.asyncio
    async def test_first_failure_schedules_retry_after_1_min(self):
        coord = _make_coordinator(GeoSphereCurrentCoordinator, station_id="11035")
        coord._last_good_data = {"TL": 18.5}
        coord._api.get_current = AsyncMock(side_effect=GeoSphereApiError("timeout"))

        await coord._async_update_data()

        coord.hass.async_call_later.assert_called_once()
        delay = coord.hass.async_call_later.call_args[0][0]
        assert delay == _RETRY_INTERVALS[0] * 60  # 1 Minute

    @pytest.mark.asyncio
    async def test_retry_step_increments_on_each_failure(self):
        coord = _make_coordinator(GeoSphereCurrentCoordinator, station_id="11035")
        coord._last_good_data = {"TL": 18.5}
        coord._api.get_current = AsyncMock(side_effect=GeoSphereApiError("timeout"))

        for expected_step in range(len(_RETRY_INTERVALS)):
            coord._retry_step = expected_step
            await coord._async_update_data()
            expected_delay = _RETRY_INTERVALS[min(expected_step, len(_RETRY_INTERVALS) - 1)] * 60
            delay = coord.hass.async_call_later.call_args[0][0]
            assert delay == expected_delay

    @pytest.mark.asyncio
    async def test_retry_step_caps_at_max(self):
        coord = _make_coordinator(GeoSphereCurrentCoordinator, station_id="11035")
        coord._last_good_data = {"TL": 18.5}
        coord._retry_step = len(_RETRY_INTERVALS) - 1  # schon am Maximum
        coord._api.get_current = AsyncMock(side_effect=GeoSphereApiError("timeout"))

        await coord._async_update_data()

        assert coord._retry_step == len(_RETRY_INTERVALS) - 1  # bleibt am Maximum
        delay = coord.hass.async_call_later.call_args[0][0]
        assert delay == _RETRY_INTERVALS[-1] * 60  # 30 Minuten

    @pytest.mark.asyncio
    async def test_success_resets_retry_step(self):
        coord = _make_coordinator(GeoSphereCurrentCoordinator, station_id="11035")
        coord._last_good_data = {"TL": 18.5}
        coord._retry_step = 4
        coord._api.get_current = AsyncMock(return_value={"TL": 20.0})

        await coord._async_update_data()

        assert coord._retry_step == 0

    @pytest.mark.asyncio
    async def test_success_cancels_pending_retry(self):
        coord = _make_coordinator(GeoSphereCurrentCoordinator, station_id="11035")
        coord._last_good_data = {"TL": 18.5}
        cancel_mock = MagicMock()
        coord._cancel_retry = cancel_mock
        coord._api.get_current = AsyncMock(return_value={"TL": 20.0})

        await coord._async_update_data()

        cancel_mock.assert_called_once()
        assert coord._cancel_retry is None

    @pytest.mark.asyncio
    async def test_new_failure_cancels_previous_scheduled_retry(self):
        """Wenn ein Refresh (z.B. reguläres Intervall) feuert bevor der Retry feuert,
        soll der geplante Retry zuerst abgebrochen werden."""
        coord = _make_coordinator(GeoSphereCurrentCoordinator, station_id="11035")
        coord._last_good_data = {"TL": 18.5}
        old_cancel = MagicMock()
        coord._cancel_retry = old_cancel
        coord._api.get_current = AsyncMock(side_effect=GeoSphereApiError("timeout"))

        await coord._async_update_data()

        old_cancel.assert_called_once()

    @pytest.mark.asyncio
    async def test_fibonacci_sequence_matches_expected(self):
        """Vollständige Fibonacci-Sequenz: 1,2,3,5,8,13,21,30 Minuten."""
        assert _RETRY_INTERVALS == (1, 2, 3, 5, 8, 13, 21, 30)


# ---------------------------------------------------------------------------
# Retry-Lifecycle (H2): Task-Tracking und Cancel auf Shutdown
# ---------------------------------------------------------------------------

class TestRetryLifecycle:
    @pytest.mark.asyncio
    async def test_cancel_pending_retry_cancels_timer_and_task(self):
        """_cancel_pending_retry bricht sowohl den Timer als auch einen
        bereits gestarteten Refresh-Task ab."""
        coord = _make_coordinator(GeoSphereCurrentCoordinator, station_id="11035")
        timer_cancel = MagicMock()
        task = MagicMock()
        task.done.return_value = False
        coord._cancel_retry = timer_cancel
        coord._pending_retry_task = task

        coord._cancel_pending_retry()

        timer_cancel.assert_called_once()
        task.cancel.assert_called_once()
        assert coord._cancel_retry is None
        assert coord._pending_retry_task is None

    @pytest.mark.asyncio
    async def test_cancel_pending_retry_skips_finished_task(self):
        """Wenn der Refresh-Task bereits fertig ist, wird cancel() nicht gerufen."""
        coord = _make_coordinator(GeoSphereCurrentCoordinator, station_id="11035")
        task = MagicMock()
        task.done.return_value = True
        coord._pending_retry_task = task

        coord._cancel_pending_retry()

        task.cancel.assert_not_called()
        assert coord._pending_retry_task is None

    @pytest.mark.asyncio
    async def test_retry_not_scheduled_during_ha_shutdown(self):
        """Während HA-Shutdown (CoreState.stopping) darf kein neuer Retry
        geplant werden — sonst läuft der Refresh auf einem zerstörten Coordinator."""
        from homeassistant.core import CoreState
        coord = _make_coordinator(GeoSphereCurrentCoordinator, station_id="11035")
        coord._last_good_data = {"TL": 18.5}
        coord.hass.state = CoreState.stopping
        coord._api.get_current = AsyncMock(side_effect=GeoSphereApiError("timeout"))

        result = await coord._async_update_data()

        # Cache wird trotzdem zurückgegeben, aber kein Timer geplant.
        assert result == {"TL": 18.5}
        coord.hass.async_call_later.assert_not_called()

    @pytest.mark.asyncio
    async def test_retry_callback_tracks_created_task(self):
        """Der Timer-Callback weist den erzeugten Refresh-Task an
        _pending_retry_task zu, damit er später abgebrochen werden kann."""
        coord = _make_coordinator(GeoSphereCurrentCoordinator, station_id="11035")
        coord._last_good_data = {"TL": 18.5}
        coord._api.get_current = AsyncMock(side_effect=GeoSphereApiError("timeout"))

        fake_task = MagicMock()
        coord.hass.async_create_background_task = MagicMock(return_value=fake_task)
        # async_call_later soll den Callback nicht sofort feuern; wir simulieren
        # das manuell unten.
        captured_cb = {}
        def _capture(delay, cb):
            captured_cb["cb"] = cb
            return MagicMock()
        coord.hass.async_call_later.side_effect = _capture

        await coord._async_update_data()

        # Simuliere Timer-Firing:
        captured_cb["cb"](None)

        # Als Hintergrund-Task, damit ein langsamer Abruf den HA-Start nicht aufhält
        coord.hass.async_create_background_task.assert_called_once()
        coord.hass.async_create_task.assert_not_called()
        assert coord._pending_retry_task is fake_task
        assert coord._cancel_retry is None  # Timer-Handle wurde geleert

    @pytest.mark.asyncio
    async def test_retry_callback_runs_in_event_loop(self):
        """Regression #53: Ohne @callback führt HA den Timer-Callback im
        Executor-Thread aus → das Anlegen des Tasks wirft RuntimeError."""
        coord = _make_coordinator(GeoSphereCurrentCoordinator, station_id="11035")
        coord._last_good_data = {"TL": 18.5}
        coord._api.get_current = AsyncMock(side_effect=GeoSphereApiError("timeout"))

        await coord._async_update_data()

        cb = coord.hass.async_call_later.call_args[0][1]
        assert getattr(cb, "_hass_callback", False) is True


# ---------------------------------------------------------------------------
# Andere Koordinatoren – Stichproben für Fallback + Retry
# ---------------------------------------------------------------------------

class TestForecastCoordinatorFallback:
    @pytest.mark.asyncio
    async def test_returns_fresh_data_on_success(self):
        coord = _make_coordinator(GeoSphereForecastCoordinator, lat=48.2, lon=16.37, model="nwp-v2-1h-1km")
        fresh = [{"t2m": 15.0}]
        coord._api.get_forecast = AsyncMock(return_value=fresh)
        assert await coord._async_update_data() == fresh
        assert coord._last_good_data == fresh

    @pytest.mark.asyncio
    async def test_returns_cached_data_on_api_error(self):
        coord = _make_coordinator(GeoSphereForecastCoordinator, lat=48.2, lon=16.37, model="nwp-v2-1h-1km")
        cached = [{"t2m": 15.0}]
        coord._last_good_data = cached
        coord._api.get_forecast = AsyncMock(side_effect=GeoSphereApiError("500"))

        assert await coord._async_update_data() == cached

    @pytest.mark.asyncio
    async def test_schedules_retry_on_failure(self):
        coord = _make_coordinator(GeoSphereForecastCoordinator, lat=48.2, lon=16.37, model="nwp-v2-1h-1km")
        coord._last_good_data = [{"t2m": 15.0}]
        coord._api.get_forecast = AsyncMock(side_effect=GeoSphereApiError("500"))

        await coord._async_update_data()

        coord.hass.async_call_later.assert_called_once()

    @pytest.mark.asyncio
    async def test_raises_update_failed_without_cache(self):
        coord = _make_coordinator(GeoSphereForecastCoordinator, lat=48.2, lon=16.37, model="nwp-v2-1h-1km")
        coord._api.get_forecast = AsyncMock(side_effect=GeoSphereApiError("500"))

        with pytest.raises(_UpdateFailed):
            await coord._async_update_data()


class TestWarningsCoordinatorFallback:
    @pytest.mark.asyncio
    async def test_returns_fresh_data_on_success(self):
        coord = _make_coordinator(GeoSphereWarningsCoordinator, lat=48.2, lon=16.37)
        fresh = [{"warnstufeid": 1}]
        coord._api.get_warnings = AsyncMock(return_value=fresh)
        assert await coord._async_update_data() == fresh
        assert coord._last_good_data == fresh

    @pytest.mark.asyncio
    async def test_returns_cached_data_on_api_error(self):
        coord = _make_coordinator(GeoSphereWarningsCoordinator, lat=48.2, lon=16.37)
        cached = [{"warnstufeid": 2}]
        coord._last_good_data = cached
        coord._api.get_warnings = AsyncMock(side_effect=GeoSphereApiError("503"))

        assert await coord._async_update_data() == cached

    @pytest.mark.asyncio
    async def test_raises_update_failed_without_cache(self):
        coord = _make_coordinator(GeoSphereWarningsCoordinator, lat=48.2, lon=16.37)
        coord._api.get_warnings = AsyncMock(side_effect=GeoSphereApiError("503"))

        with pytest.raises(_UpdateFailed):
            await coord._async_update_data()


class TestAirQualityCoordinatorFallback:
    @pytest.mark.asyncio
    async def test_returns_fresh_data_on_success(self):
        coord = _make_coordinator(GeoSphereAirQualityCoordinator, lat=48.2, lon=16.37)
        fresh = {"no2surf": 20.0}
        coord._api.get_air_quality = AsyncMock(return_value=fresh)
        assert await coord._async_update_data() == fresh
        assert coord._last_good_data == fresh

    @pytest.mark.asyncio
    async def test_returns_cached_data_on_api_error(self):
        coord = _make_coordinator(GeoSphereAirQualityCoordinator, lat=48.2, lon=16.37)
        cached = {"no2surf": 35.0}
        coord._last_good_data = cached
        coord._api.get_air_quality = AsyncMock(side_effect=GeoSphereApiError("404"))

        assert await coord._async_update_data() == cached

    @pytest.mark.asyncio
    async def test_raises_update_failed_without_cache(self):
        coord = _make_coordinator(GeoSphereAirQualityCoordinator, lat=48.2, lon=16.37)
        coord._api.get_air_quality = AsyncMock(side_effect=GeoSphereApiError("404"))

        with pytest.raises(_UpdateFailed):
            await coord._async_update_data()


# ---------------------------------------------------------------------------
# Open-Meteo coordinator – ClientError / ValueError / KeyError handling
# ---------------------------------------------------------------------------

class TestOpenMeteoCoordinatorErrorPaths:
    """Open-Meteo catches aiohttp.ClientError / ValueError / KeyError — not the
    GeoSphere-specific GeoSphereApiError. Pin those branches explicitly."""

    @pytest.mark.asyncio
    async def test_returns_fresh_data_on_success(self):
        from custom_components.geosphere_austria_plus.coordinator import (
            GeoSphereOpenMeteoDailyCoordinator,
        )
        coord = _make_coordinator(GeoSphereOpenMeteoDailyCoordinator, lat=48.2, lon=16.37)
        coord._session = MagicMock()
        fresh = [{"datetime": "2026-05-17T00:00:00+00:00"}]
        with patch(
            "custom_components.geosphere_austria_plus.coordinator.fetch_open_meteo_daily",
            return_value=fresh,
        ):
            result = await coord._async_update_data()
        assert result == fresh
        assert coord._last_good_data == fresh

    @pytest.mark.asyncio
    async def test_client_error_returns_cached_data(self):
        from custom_components.geosphere_austria_plus.coordinator import (
            GeoSphereOpenMeteoDailyCoordinator,
        )
        import aiohttp
        coord = _make_coordinator(GeoSphereOpenMeteoDailyCoordinator, lat=48.2, lon=16.37)
        coord._session = MagicMock()
        coord._last_good_data = [{"datetime": "2026-05-16T00:00:00+00:00"}]
        with patch(
            "custom_components.geosphere_austria_plus.coordinator.fetch_open_meteo_daily",
            side_effect=aiohttp.ClientError("connection reset"),
        ):
            result = await coord._async_update_data()
        assert result == [{"datetime": "2026-05-16T00:00:00+00:00"}]

    @pytest.mark.asyncio
    async def test_value_error_returns_cached_data(self):
        from custom_components.geosphere_austria_plus.coordinator import (
            GeoSphereOpenMeteoDailyCoordinator,
        )
        coord = _make_coordinator(GeoSphereOpenMeteoDailyCoordinator, lat=48.2, lon=16.37)
        coord._session = MagicMock()
        coord._last_good_data = [{"datetime": "2026-05-16T00:00:00+00:00"}]
        with patch(
            "custom_components.geosphere_austria_plus.coordinator.fetch_open_meteo_daily",
            side_effect=ValueError("malformed JSON"),
        ):
            result = await coord._async_update_data()
        assert result == [{"datetime": "2026-05-16T00:00:00+00:00"}]

    @pytest.mark.asyncio
    async def test_timeout_serves_cache_and_schedules_retry(self):
        """ClientTimeout(total=…) wirft TimeoutError, das kein aiohttp.ClientError
        ist. Unbehandelt setzte HA last_update_success auf False, und die
        Wetterentität verwürfe die Open-Meteo-Tage trotz gültigem Cache."""
        coord = _make_coordinator(GeoSphereOpenMeteoDailyCoordinator, lat=48.2, lon=16.37)
        coord._session = MagicMock()
        cached = [{"datetime": "2026-11-28"}]
        coord._last_good_data = cached
        with patch(
            "custom_components.geosphere_austria_plus.coordinator.fetch_open_meteo_daily",
            side_effect=TimeoutError(),
        ):
            await coord.async_refresh()

        assert coord.last_update_success is True
        assert coord.data == cached
        assert coord._serving_cache is True
        coord.hass.async_call_later.assert_called_once()

    @pytest.mark.asyncio
    async def test_timeout_is_named_in_the_retry_warning(self, caplog):
        coord = _make_coordinator(GeoSphereOpenMeteoDailyCoordinator, lat=48.2, lon=16.37)
        coord._session = MagicMock()
        coord._last_good_data = [{"datetime": "2026-11-28"}]
        with patch(
            "custom_components.geosphere_austria_plus.coordinator.fetch_open_meteo_daily",
            side_effect=TimeoutError(),
        ):
            await coord._async_update_data()

        assert (
            "Open-Meteo nicht erreichbar, verwende letzte bekannte Daten "
            "(Retry in 1 min): Zeitüberschreitung"
        ) in caplog.text

    @pytest.mark.asyncio
    async def test_an_outage_is_logged_once_with_its_end(self, caplog):
        """Sonst schreibt jeder Wiederholungsversuch eine Warnung ins Log."""
        caplog.set_level(logging.DEBUG, logger="custom_components.geosphere_austria_plus")
        coord = _make_coordinator(GeoSphereOpenMeteoDailyCoordinator, lat=48.2, lon=16.37)
        coord._session = MagicMock()
        coord._last_good_data = [{"datetime": "2026-11-28"}]
        fetch = AsyncMock(side_effect=TimeoutError())

        def levels():
            result = [record.levelname for record in caplog.records]
            caplog.clear()
            return result

        with patch(
            "custom_components.geosphere_austria_plus.coordinator.fetch_open_meteo_daily", fetch
        ):
            for _ in range(2):  # auch der nächste Ausfall meldet sich wieder
                fetch.side_effect = TimeoutError()
                for _ in range(3):
                    await coord._async_update_data()
                assert levels() == ["WARNING", "DEBUG", "DEBUG"]
                fetch.side_effect = None
                fetch.return_value = [{"datetime": "2026-11-29"}]
                await coord._async_update_data()
                assert "Open-Meteo wieder erreichbar" in caplog.text
                assert levels() == ["INFO"]
                await coord._async_update_data()
                assert levels() == []

    @pytest.mark.parametrize("end", ["expired", "dropped", "stopped"])
    @pytest.mark.asyncio
    async def test_no_own_message_after_the_cache_or_unload(self, caplog, end):
        """Ohne Cache meldet Home Assistant die Rückkehr, nach dem Entladen niemand."""
        caplog.set_level(logging.INFO, logger="custom_components.geosphere_austria_plus")
        coord = _make_coordinator(GeoSphereOpenMeteoDailyCoordinator, lat=48.2, lon=16.37)
        coord._session = MagicMock()
        coord._last_good_data = [{"datetime": "2026-11-28"}]
        fetch = AsyncMock(side_effect=TimeoutError())
        with patch(
            "custom_components.geosphere_austria_plus.coordinator.fetch_open_meteo_daily", fetch
        ):
            await coord._async_update_data()
            if end == "stopped":
                coord.stop_retries()
            else:
                if end == "expired":
                    _age_cache(coord, OPEN_METEO_MAX_CACHE_AGE + 1)
                else:
                    coord._last_good_data = None
                with pytest.raises(_UpdateFailed):
                    await coord._async_update_data()
            fetch.side_effect = None
            fetch.return_value = [{"datetime": "2026-11-29"}]
            await coord._async_update_data()
        assert "nicht erreichbar" in caplog.text
        assert "wieder erreichbar" not in caplog.text

    @pytest.mark.asyncio
    async def test_timeout_is_named_when_the_cache_expired(self, caplog):
        coord = _make_coordinator(GeoSphereOpenMeteoDailyCoordinator, lat=48.2, lon=16.37)
        coord._session = MagicMock()
        coord._last_good_data = [{"datetime": "2026-11-28"}]
        _age_cache(coord, OPEN_METEO_MAX_CACHE_AGE + 1)
        with patch(
            "custom_components.geosphere_austria_plus.coordinator.fetch_open_meteo_daily",
            side_effect=TimeoutError(),
        ):
            with pytest.raises(_UpdateFailed) as exc_info:
                await coord._async_update_data()

        assert "Cache abgelaufen (Retry in 1 min): Zeitüberschreitung" in caplog.text
        assert exc_info.value.translation_placeholders == {"error": "Zeitüberschreitung"}

    @pytest.mark.asyncio
    async def test_timeout_without_cache_raises_update_failed(self):
        coord = _make_coordinator(GeoSphereOpenMeteoDailyCoordinator, lat=48.2, lon=16.37)
        coord._session = MagicMock()
        with patch(
            "custom_components.geosphere_austria_plus.coordinator.fetch_open_meteo_daily",
            side_effect=TimeoutError(),
        ):
            with pytest.raises(_UpdateFailed) as exc_info:
                await coord._async_update_data()
        assert exc_info.value.translation_placeholders == {"error": "Zeitüberschreitung"}

    @pytest.mark.asyncio
    async def test_key_error_without_cache_raises_update_failed(self):
        from custom_components.geosphere_austria_plus.coordinator import (
            GeoSphereOpenMeteoDailyCoordinator,
        )
        coord = _make_coordinator(GeoSphereOpenMeteoDailyCoordinator, lat=48.2, lon=16.37)
        coord._session = MagicMock()
        with patch(
            "custom_components.geosphere_austria_plus.coordinator.fetch_open_meteo_daily",
            side_effect=KeyError("daily"),
        ):
            with pytest.raises(_UpdateFailed):
                await coord._async_update_data()


# ---------------------------------------------------------------------------
# Coordinator __init__ bodies — exercise real constructors
# ---------------------------------------------------------------------------

class TestCoordinatorConstructors:
    """The other tests use cls.__new__(cls) to skip __init__ for speed.
    These tests exercise the real constructors to verify attribute setup
    and that _retry_init() leaves the mixin in a clean initial state."""

    def _hass(self):
        h = MagicMock()
        # async_get_clientsession returns a MagicMock — fine for construction.
        return h

    def test_current_coordinator_init(self):
        from custom_components.geosphere_austria_plus.coordinator import (
            GeoSphereCurrentCoordinator,
        )
        coord = GeoSphereCurrentCoordinator(self._hass(), "11035")
        assert coord.station_id == "11035"
        assert coord._last_good_data is None
        assert coord._retry_step == 0
        assert coord._cancel_retry is None
        assert coord._pending_retry_task is None

    def test_forecast_coordinator_init(self):
        from custom_components.geosphere_austria_plus.coordinator import (
            GeoSphereForecastCoordinator,
        )
        coord = GeoSphereForecastCoordinator(self._hass(), 48.2, 16.37, "nwp-v2-1h-1km")
        assert coord.lat == 48.2
        assert coord.lon == 16.37
        assert coord.model == "nwp-v2-1h-1km"
        assert coord._last_good_data is None
        assert coord._retry_step == 0

    def test_warnings_coordinator_init(self):
        from custom_components.geosphere_austria_plus.coordinator import (
            GeoSphereWarningsCoordinator,
        )
        coord = GeoSphereWarningsCoordinator(self._hass(), 48.2, 16.37)
        assert coord.lat == 48.2
        assert coord.lon == 16.37
        assert coord._last_good_data is None

    def test_air_quality_coordinator_init(self):
        from custom_components.geosphere_austria_plus.coordinator import (
            GeoSphereAirQualityCoordinator,
        )
        coord = GeoSphereAirQualityCoordinator(self._hass(), 48.2, 16.37)
        assert coord.lat == 48.2
        assert coord.lon == 16.37

    def test_open_meteo_coordinator_init(self):
        from custom_components.geosphere_austria_plus.coordinator import (
            GeoSphereOpenMeteoDailyCoordinator,
        )
        coord = GeoSphereOpenMeteoDailyCoordinator(self._hass(), 48.2, 16.37)
        assert coord.lat == 48.2
        assert coord.lon == 16.37
        assert coord._last_good_data is None


# ---------------------------------------------------------------------------
# async_refresh must reach DataUpdateCoordinator (regression)
# ---------------------------------------------------------------------------

_ALL_COORDINATORS = (
    GeoSphereCurrentCoordinator,
    GeoSphereLocationCurrentCoordinator,
    GeoSphereRainNowcastCoordinator,
    GeoSphereForecastCoordinator,
    GeoSphereWarningsCoordinator,
    GeoSphereAirQualityCoordinator,
    GeoSphereOpenMeteoDailyCoordinator,
)


class TestAsyncRefreshReachesBase:
    """_RetryMixin steht in der MRO vor DataUpdateCoordinator. Eine dort zur
    Laufzeit definierte async_refresh-Methode machte jeden Refresh zum No-op:
    den ersten Abruf optionaler Quellen beim Start und jeden Fibonacci-Retry."""

    @pytest.mark.parametrize("cls", _ALL_COORDINATORS, ids=lambda c: c.__name__)
    def test_async_refresh_resolves_to_data_update_coordinator(self, cls):
        assert cls.async_refresh is _BaseCoordinator.async_refresh

    @pytest.mark.asyncio
    async def test_async_refresh_fetches_open_meteo_data(self):
        coord = _make_coordinator(
            GeoSphereOpenMeteoDailyCoordinator, lat=48.2, lon=16.37, _session=MagicMock()
        )
        days =[{"datetime": "2026-11-20T00:00:00+00:00", "condition": "sunny"}]
        with patch(
            "custom_components.geosphere_austria_plus.coordinator.fetch_open_meteo_daily",
            new=AsyncMock(return_value=days),
        ):
            await coord.async_refresh()

        assert coord.data == days
        assert coord.last_update_success is True

    @pytest.mark.asyncio
    async def test_retry_callback_runs_a_real_refresh(self):
        coord = _make_coordinator(GeoSphereCurrentCoordinator, station_id="11035")
        coord._last_good_data = {"TL": 18.5}
        coord._api.get_current = AsyncMock(
            side_effect=[GeoSphereApiError("timeout"), {"TL": 21.0}]
        )
        coord.hass.async_create_background_task = lambda coro, name: asyncio.create_task(coro)
        captured_cb = {}

        def _capture(delay, cb):
            captured_cb["cb"] = cb
            return MagicMock()

        coord.hass.async_call_later.side_effect = _capture

        # Erster Abruf scheitert → Cache + geplanter Retry
        await coord.async_refresh()
        assert coord.data == {"TL": 18.5}

        captured_cb["cb"](None)
        await coord._pending_retry_task

        assert coord._api.get_current.await_count == 2
        assert coord.data == {"TL": 21.0}
        assert coord._retry_step == 0


class TestCancelPendingRetryInsideRetryTask:
    @pytest.mark.asyncio
    async def test_retry_task_does_not_cancel_itself(self):
        """Erfolg oder Fehler im Retry-Abruf rufen _cancel_pending_retry aus dem
        Retry-Task heraus auf. Bräche der Task sich dabei selbst ab, endete er
        als abgebrochen statt mit den frisch geholten Daten."""
        coord = _make_coordinator(GeoSphereCurrentCoordinator, station_id="11035")

        async def _retry_body():
            coord._cancel_pending_retry()
            return "done"

        task = asyncio.ensure_future(_retry_body())
        coord._pending_retry_task = task

        assert await task == "done"
        assert coord._pending_retry_task is None


# ---------------------------------------------------------------------------
# Höchstalter des Last-known-good-Caches (#74)
# ---------------------------------------------------------------------------

def _age_cache(coord, minutes: float) -> None:
    """Letzten erfolgreichen Abruf um `minutes` in die Vergangenheit legen."""
    coord._last_good_time = _monotonic() - minutes * 60


class TestCacheMaxAge:
    @pytest.mark.asyncio
    async def test_cache_within_limit_is_served(self):
        coord = _make_coordinator(GeoSphereCurrentCoordinator, station_id="11035")
        coord._last_good_data = {"TL": 18.5}
        _age_cache(coord, 59)
        coord._api.get_current = AsyncMock(side_effect=GeoSphereApiError("timeout"))

        result = await coord._async_update_data()

        assert result == {"TL": 18.5}
        assert coord._serving_cache is True

    @pytest.mark.asyncio
    async def test_cache_beyond_limit_raises_update_failed(self):
        coord = _make_coordinator(GeoSphereCurrentCoordinator, station_id="11035")
        coord._last_good_data = {"TL": 18.5}
        _age_cache(coord, 61)
        coord._api.get_current = AsyncMock(side_effect=GeoSphereApiError("timeout"))

        with pytest.raises(_UpdateFailed):
            await coord._async_update_data()
        assert coord._serving_cache is False
        # Der Cache bleibt erhalten, liefert aber nichts mehr aus.
        assert coord._last_good_data == {"TL": 18.5}

    @pytest.mark.asyncio
    async def test_retry_continues_after_limit(self):
        coord = _make_coordinator(GeoSphereCurrentCoordinator, station_id="11035")
        coord._last_good_data = {"TL": 18.5}
        coord._retry_step = 3
        _age_cache(coord, 90)
        coord._api.get_current = AsyncMock(side_effect=GeoSphereApiError("timeout"))

        with pytest.raises(_UpdateFailed):
            await coord._async_update_data()

        coord.hass.async_call_later.assert_called_once()
        assert coord.hass.async_call_later.call_args[0][0] == _RETRY_INTERVALS[3] * 60
        assert coord._retry_step == 4

    @pytest.mark.asyncio
    async def test_no_retry_during_shutdown_after_limit(self):
        from homeassistant.core import CoreState
        coord = _make_coordinator(GeoSphereCurrentCoordinator, station_id="11035")
        coord.hass.state = CoreState.stopping
        coord._last_good_data = {"TL": 18.5}
        _age_cache(coord, 90)
        coord._api.get_current = AsyncMock(side_effect=GeoSphereApiError("timeout"))

        with pytest.raises(_UpdateFailed):
            await coord._async_update_data()
        coord.hass.async_call_later.assert_not_called()

    @pytest.mark.asyncio
    async def test_recovery_after_outage(self):
        """Ausfall über die Grenze → nicht verfügbar; erster Erfolg → wieder verfügbar."""
        coord = _make_coordinator(GeoSphereCurrentCoordinator, station_id="11035")
        coord._api.get_current = AsyncMock(
            side_effect=[GeoSphereApiError("down"), GeoSphereApiError("down"), {"TL": 21.0}]
        )
        coord.hass.async_call_later.return_value = MagicMock()
        coord._last_good_data = {"TL": 18.5}
        coord.data = {"TL": 18.5}

        # Innerhalb der Grenze: Cache, weiterhin verfügbar
        _age_cache(coord, 30)
        await coord.async_refresh()
        assert coord.last_update_success is True
        assert coord.data == {"TL": 18.5}

        # Über der Grenze: Fehler, nicht verfügbar
        _age_cache(coord, 75)
        await coord.async_refresh()
        assert coord.last_update_success is False

        # Erster erfolgreicher Abruf: wieder verfügbar, Zustand zurückgesetzt
        await coord.async_refresh()
        assert coord.last_update_success is True
        assert coord.data == {"TL": 21.0}
        assert coord._serving_cache is False
        assert coord._retry_step == 0
        assert coord.data_age is not None and coord.data_age < timedelta(seconds=5)

    @pytest.mark.asyncio
    async def test_success_records_time(self):
        coord = _make_coordinator(GeoSphereCurrentCoordinator, station_id="11035")
        coord._last_good_time = None
        assert coord.data_age is None
        coord._api.get_current = AsyncMock(return_value={"TL": 20.0})

        await coord._async_update_data()

        assert coord.data_age is not None
        assert coord.data_age < timedelta(seconds=5)

    @pytest.mark.asyncio
    async def test_expiry_uses_clock(self):
        """Die Grenze wird gegen die monotone Uhr geprüft (Uhr per _monotonic)."""
        coord = _make_coordinator(GeoSphereWarningsCoordinator, lat=48.2, lon=16.37)
        coord._max_cache_age = timedelta(minutes=WARNINGS_MAX_CACHE_AGE)
        coord._api.get_warnings = AsyncMock(return_value=[{"level": 2}])
        await coord._async_update_data()
        coord._api.get_warnings = AsyncMock(side_effect=GeoSphereApiError("down"))

        start = _monotonic()
        with patch.object(
            coordinator_module, "_monotonic",
            return_value=start + (WARNINGS_MAX_CACHE_AGE - 1) * 60,
        ):
            assert await coord._async_update_data() == [{"level": 2}]
        with patch.object(
            coordinator_module, "_monotonic",
            return_value=start + (WARNINGS_MAX_CACHE_AGE + 1) * 60,
        ):
            with pytest.raises(_UpdateFailed):
                await coord._async_update_data()

    @pytest.mark.asyncio
    async def test_expired_warning_logged_once_until_recovery(self):
        """Nach Ablauf nur einmal als WARNING loggen, danach als DEBUG bis zur Erholung."""
        coord = _make_coordinator(GeoSphereCurrentCoordinator, station_id="11035")
        coord._last_good_data = {"TL": 18.5}
        _age_cache(coord, 90)
        coord._api.get_current = AsyncMock(side_effect=GeoSphereApiError("down"))

        with patch.object(coordinator_module, "_LOGGER") as mock_logger:
            with pytest.raises(_UpdateFailed):
                await coord._async_update_data()
            assert mock_logger.warning.call_count == 1
            assert mock_logger.debug.call_count == 0

            with pytest.raises(_UpdateFailed):
                await coord._async_update_data()
            assert mock_logger.warning.call_count == 1
            assert mock_logger.debug.call_count == 1

            # Erholung setzt das Flag zurück
            coord._api.get_current = AsyncMock(return_value={"TL": 20.0})
            await coord._async_update_data()
            assert coord._expiry_logged is False

            _age_cache(coord, 90)
            coord._api.get_current = AsyncMock(side_effect=GeoSphereApiError("down"))
            with pytest.raises(_UpdateFailed):
                await coord._async_update_data()
            assert mock_logger.warning.call_count == 2


class TestForecastUpdateInterval:
    """Der Nowcast erscheint alle 15 Minuten, die anderen Modelle alle 3 Stunden (#155)."""

    @pytest.mark.parametrize(("model", "minutes"), [
        ("nwp-v2-1h-1km", 60),
        ("ensemble-v2-1h-1km", 60),
        ("nowcast-v1-15min-1km", 15),
    ])
    def test_interval_per_model(self, model, minutes):
        with patch.object(_BaseCoordinator, "__init__", return_value=None) as init:
            GeoSphereForecastCoordinator(MagicMock(), 48.2, 16.37, model)
        assert init.call_args.kwargs["update_interval"] == timedelta(minutes=minutes)


class TestCacheMaxAgePerSource:
    """Jeder Coordinator bekommt das Höchstalter seiner Datenquelle aus const.py."""

    @pytest.mark.parametrize(
        ("factory", "minutes"),
        [
            (lambda h: GeoSphereCurrentCoordinator(h, "11035"), CURRENT_MAX_CACHE_AGE),
            (lambda h: GeoSpherePrecipitationTodayCoordinator(h, "11035"), CURRENT_MAX_CACHE_AGE),
            (lambda h: GeoSpherePrecipitationLocationCoordinator(h, 48.2, 16.37), INCA_MAX_CACHE_AGE),
            (lambda h: GeoSphereLocationCurrentCoordinator(h, 48.2, 16.37), INCA_MAX_CACHE_AGE),
            (lambda h: GeoSphereRainNowcastCoordinator(h, 48.2, 16.37), RAIN_NOWCAST_MAX_CACHE_AGE),
            (lambda h: GeoSphereForecastCoordinator(h, 48.2, 16.37), FORECAST_MAX_CACHE_AGE),
            (lambda h: GeoSphereForecastCoordinator(h, 48.2, 16.37, "nowcast-v1-15min-1km"), NOWCAST_MAX_CACHE_AGE),
            (lambda h: GeoSphereWarningsCoordinator(h, 48.2, 16.37), WARNINGS_MAX_CACHE_AGE),
            (lambda h: GeoSphereAirQualityCoordinator(h, 48.2, 16.37), AIR_QUALITY_MAX_CACHE_AGE),
            (lambda h: GeoSphereOpenMeteoDailyCoordinator(h, 48.2, 16.37), OPEN_METEO_MAX_CACHE_AGE),
        ],
    )
    def test_max_age_from_const(self, factory, minutes):
        coord = factory(MagicMock())
        assert coord._max_cache_age == timedelta(minutes=minutes)
        assert coord._last_good_time is None
        assert coord._serving_cache is False
        assert coord._expiry_logged is False
        assert coord.data_age is None

    def test_start_values(self):
        assert CURRENT_MAX_CACHE_AGE == 60
        assert WARNINGS_MAX_CACHE_AGE == 120
        assert NOWCAST_MAX_CACHE_AGE == 120
        assert AIR_QUALITY_MAX_CACHE_AGE == 360
        assert FORECAST_MAX_CACHE_AGE == 360
        assert OPEN_METEO_MAX_CACHE_AGE == 1440
        assert INCA_MAX_CACHE_AGE == 180

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("cls", "kwargs", "api_attr", "minutes", "cached"),
        [
            (GeoSphereForecastCoordinator, {"lat": 48.2, "lon": 16.37, "model": "nwp-v2-1h-1km"},
             "get_forecast", FORECAST_MAX_CACHE_AGE, [{"t2m": 1.0}]),
            (GeoSphereForecastCoordinator, {"lat": 48.2, "lon": 16.37, "model": "nowcast-v1-15min-1km"},
             "get_forecast", NOWCAST_MAX_CACHE_AGE, [{"t2m": 1.0}]),
            (GeoSphereAirQualityCoordinator, {"lat": 48.2, "lon": 16.37},
             "get_air_quality", AIR_QUALITY_MAX_CACHE_AGE, {"timestamps": []}),
        ],
    )
    async def test_expired_cache_raises_for_source(self, cls, kwargs, api_attr, minutes, cached):
        coord = _make_coordinator(cls, **kwargs)
        coord._max_cache_age = timedelta(minutes=minutes)
        coord._last_good_data = cached
        api_call = AsyncMock(side_effect=GeoSphereApiError("down"))
        setattr(coord._api, api_attr, api_call)

        _age_cache(coord, minutes - 1)
        assert await coord._async_update_data() == cached

        _age_cache(coord, minutes + 1)
        with pytest.raises(_UpdateFailed):
            await coord._async_update_data()

    @pytest.mark.asyncio
    async def test_open_meteo_expired_cache_raises(self):
        coord = _make_coordinator(GeoSphereOpenMeteoDailyCoordinator, lat=48.2, lon=16.37)
        coord._session = MagicMock()
        coord._max_cache_age = timedelta(minutes=OPEN_METEO_MAX_CACHE_AGE)
        coord._last_good_data = [{"datetime": "2026-11-28"}]
        _age_cache(coord, OPEN_METEO_MAX_CACHE_AGE + 1)
        with patch(
            "custom_components.geosphere_austria_plus.coordinator.fetch_open_meteo_daily",
            side_effect=ValueError("bad"),
        ):
            with pytest.raises(_UpdateFailed):
                await coord._async_update_data()


# ---------------------------------------------------------------------------
# GeoSpherePrecipitationTodayCoordinator
# ---------------------------------------------------------------------------

_VIENNA = ZoneInfo("Europe/Vienna")


class TestPrecipitationTodayCoordinator:
    @pytest.mark.asyncio
    async def test_success_uses_single_local_anchor_after_utc_midnight(self):
        """Um 00:30 MEZ (= 23:30 UTC Vortag) muss day_start der neue lokale Tag sein."""
        coord = _make_coordinator(GeoSpherePrecipitationTodayCoordinator, station_id="11035")
        now_utc = datetime(2026, 12, 6, 23, 30, tzinfo=timezone.utc)  # 2026-12-07 00:30 MEZ
        expected_day_start = datetime(2026, 12, 7, 0, 0, tzinfo=_VIENNA)
        last_ts = datetime(2026, 12, 6, 23, 20, tzinfo=timezone.utc)
        coord._api.get_precipitation_today = AsyncMock(
            return_value={"has_rr": True, "total": 1.4, "last_valid_ts": last_ts}
        )

        with patch("homeassistant.util.dt.utcnow", return_value=now_utc):
            result = await coord._async_update_data()

        # Ein Abruf für beide Tage: Er reicht bis zur Mitternacht des Vortags zurück.
        coord._api.get_precipitation_today.assert_awaited_once_with(
            "11035",
            expected_day_start,
            now_utc,
            previous_start=datetime(2026, 12, 6, 0, 0, tzinfo=_VIENNA),
        )
        assert _daily(result) == {
            "value": 1.4,
            "day_start": expected_day_start,
            "available": True,
            "last_valid_ts": last_ts,
        }

    @pytest.mark.asyncio
    async def test_midnight_window_without_any_valid_timestamp_is_unavailable(self):
        """Um 00:05 MEZ ohne gültigen Messzeitpunkt in beiden Tagesfenstern fehlt
        der Frischenachweis (z. B. Ausfall > 24 h) → available=False, value=None."""
        coord = _make_coordinator(GeoSpherePrecipitationTodayCoordinator, station_id="11035")
        now_utc = datetime(2026, 12, 6, 23, 5, tzinfo=timezone.utc)  # 00:05 MEZ
        coord._api.get_precipitation_today = AsyncMock(
            return_value={"has_rr": True, "total": None, "last_valid_ts": None}
        )

        with patch("homeassistant.util.dt.utcnow", return_value=now_utc):
            result = await coord._async_update_data()

        assert result["available"] is False
        assert result["value"] is None
        assert result["day_start"] == datetime(2026, 12, 7, 0, 0, tzinfo=_VIENNA)

    @pytest.mark.asyncio
    async def test_all_null_more_than_60_min_after_midnight_is_unavailable(self):
        """Um 01:05 MEZ immer noch kein einziger gültiger Wert → stale → available=False."""
        coord = _make_coordinator(GeoSpherePrecipitationTodayCoordinator, station_id="11035")
        now_utc = datetime(2026, 12, 7, 0, 5, tzinfo=timezone.utc)  # 01:05 MEZ
        coord._api.get_precipitation_today = AsyncMock(
            return_value={"has_rr": True, "total": None, "last_valid_ts": None}
        )

        with patch("homeassistant.util.dt.utcnow", return_value=now_utc):
            result = await coord._async_update_data()

        assert result["available"] is False
        assert result["value"] is None

    @pytest.mark.asyncio
    async def test_stale_last_valid_ts_over_60_min_is_unavailable(self):
        """Letzter gültiger Messwert älter als 60 min trotz HTTP 200 → available=False."""
        coord = _make_coordinator(GeoSpherePrecipitationTodayCoordinator, station_id="11035")
        now_utc = datetime(2026, 12, 7, 13, 0, tzinfo=timezone.utc)  # 14:00 MEZ
        old_ts = datetime(2026, 12, 7, 11, 50, tzinfo=timezone.utc)  # 70 min alt
        coord._api.get_precipitation_today = AsyncMock(
            return_value={"has_rr": True, "total": 2.0, "last_valid_ts": old_ts}
        )

        with patch("homeassistant.util.dt.utcnow", return_value=now_utc):
            result = await coord._async_update_data()

        assert result["available"] is False
        assert result["value"] is None

    @pytest.mark.asyncio
    async def test_station_without_rr_is_unavailable_and_logs_once(self, caplog):
        coord = _make_coordinator(
            GeoSpherePrecipitationTodayCoordinator,
            station_id="99999",
            _missing_rr_logged=False,
        )
        now_utc = datetime(2026, 12, 7, 11, 0, tzinfo=timezone.utc)
        coord._api.get_precipitation_today = AsyncMock(
            return_value={"has_rr": False, "total": None, "last_valid_ts": None}
        )

        with caplog.at_level("INFO"), patch("homeassistant.util.dt.utcnow", return_value=now_utc):
            first = await coord._async_update_data()
            second = await coord._async_update_data()

        assert first["available"] is False
        assert first["value"] is None
        assert second["available"] is False
        info_logs = [r for r in caplog.records if "99999" in r.message]
        assert len(info_logs) == 1

    @pytest.mark.asyncio
    async def test_malformed_api_response_serves_cache_and_schedules_retry(self):
        """Unerwartetes 200-JSON (z. B. Liste) muss über GeoSphereApiError in Cache/Retry laufen."""
        from custom_components.geosphere_austria_plus.api import GeoSphereApi

        coord = _make_coordinator(
            GeoSpherePrecipitationTodayCoordinator,
            station_id="11035",
            _missing_rr_logged=False,
        )
        day_start = datetime(2026, 12, 7, 0, 0, tzinfo=_VIENNA)
        now_utc = datetime(2026, 12, 7, 11, 30, tzinfo=timezone.utc)
        cached = {
            "value": 3.2,
            "day_start": day_start,
            "available": True,
            "last_valid_ts": datetime(2026, 12, 7, 11, 10, tzinfo=timezone.utc),
        }
        coord._last_good_data = cached
        _age_cache(coord, 20)

        resp = AsyncMock()
        resp.status = 200
        resp.raise_for_status = MagicMock()
        resp.json = AsyncMock(return_value=["unexpected", "list"])
        resp.__aenter__ = AsyncMock(return_value=resp)
        resp.__aexit__ = AsyncMock(return_value=False)
        session = MagicMock()
        session.get = MagicMock(return_value=resp)
        coord._api = GeoSphereApi(session)

        with patch("homeassistant.util.dt.utcnow", return_value=now_utc):
            result = await coord._async_update_data()

        assert result == cached
        coord.hass.async_call_later.assert_called_once()

    @pytest.mark.asyncio
    async def test_post_request_midnight_crossing_holds_yesterday(self):
        """Request startet um 23:59:59 MEZ und endet um 00:00:02 MEZ → seine
        Tagessumme ist jetzt die Vortagssumme und wird gehalten (#101)."""
        coord = _make_coordinator(GeoSpherePrecipitationTodayCoordinator, station_id="11035")
        before = datetime(2026, 12, 6, 22, 59, 59, tzinfo=timezone.utc)  # 23:59:59 MEZ
        after = datetime(2026, 12, 6, 23, 0, 2, tzinfo=timezone.utc)     # 00:00:02 MEZ
        coord._api.get_precipitation_today = AsyncMock(
            return_value={
                "has_rr": True,
                "total": 9.8,
                "last_valid_ts": datetime(2026, 12, 6, 22, 50, tzinfo=timezone.utc),
            }
        )

        with patch("homeassistant.util.dt.utcnow", side_effect=[before, after]):
            result = await coord._async_update_data()

        assert _daily(result) == {
            "value": 9.8,
            "day_start": datetime(2026, 12, 6, 0, 0, tzinfo=_VIENNA),
            "available": True,
            "last_valid_ts": datetime(2026, 12, 6, 22, 50, tzinfo=timezone.utc),
        }

    @pytest.mark.asyncio
    async def test_post_request_midnight_crossing_without_values_starts_new_day(self):
        """Wie oben, aber der alte Tag hatte keinen gültigen Wert → nichts zu halten,
        und ohne Frischenachweis bleibt der neue Tag unavailable."""
        coord = _make_coordinator(GeoSpherePrecipitationTodayCoordinator, station_id="11035")
        before = datetime(2026, 12, 6, 22, 59, 59, tzinfo=timezone.utc)
        after = datetime(2026, 12, 6, 23, 0, 2, tzinfo=timezone.utc)
        coord._api.get_precipitation_today = AsyncMock(
            return_value={"has_rr": True, "total": None, "last_valid_ts": None}
        )

        with patch("homeassistant.util.dt.utcnow", side_effect=[before, after]):
            result = await coord._async_update_data()

        assert result["day_start"] == datetime(2026, 12, 7, 0, 0, tzinfo=_VIENNA)
        assert result["value"] is None
        assert result["available"] is False
        assert result["last_valid_ts"] is None

    @pytest.mark.asyncio
    async def test_cache_served_same_day_within_60_min(self):
        coord = _make_coordinator(GeoSpherePrecipitationTodayCoordinator, station_id="11035")
        day_start = datetime(2026, 12, 7, 0, 0, tzinfo=_VIENNA)
        now_utc = datetime(2026, 12, 7, 11, 30, tzinfo=timezone.utc)
        cached = {
            "value": 3.2,
            "day_start": day_start,
            "available": True,
            "last_valid_ts": datetime(2026, 12, 7, 11, 0, tzinfo=timezone.utc),
        }
        coord._last_good_data = cached
        _age_cache(coord, 30)
        coord._api.get_precipitation_today = AsyncMock(side_effect=GeoSphereApiError("down"))

        with patch("homeassistant.util.dt.utcnow", return_value=now_utc):
            result = await coord._async_update_data()

        assert result == cached
        coord.hass.async_call_later.assert_called_once()

    @pytest.mark.asyncio
    async def test_yesterday_cache_served_during_hold(self):
        """API-Fehler um 00:05 MEZ: Der Vortages-Cache ist die gehaltene
        Vortagssumme und wird innerhalb der Frist ausgeliefert (#101)."""
        coord = _make_coordinator(GeoSpherePrecipitationTodayCoordinator, station_id="11035")
        cached = {
            "value": 8.4,
            "day_start": datetime(2026, 12, 6, 0, 0, tzinfo=_VIENNA),
            "available": True,
            "last_valid_ts": datetime(2026, 12, 6, 22, 50, tzinfo=timezone.utc),
        }
        coord._last_good_data = cached
        _age_cache(coord, 10)
        coord._api.get_precipitation_today = AsyncMock(side_effect=GeoSphereApiError("down"))

        after_midnight = datetime(2026, 12, 6, 23, 5, tzinfo=timezone.utc)  # 00:05 MEZ
        with patch("homeassistant.util.dt.utcnow", return_value=after_midnight):
            result = await coord._async_update_data()

        assert result == cached
        coord.hass.async_call_later.assert_called_once()

    @pytest.mark.asyncio
    async def test_yesterday_cache_rejected_after_deadline_with_active_backoff(self):
        """Nach der Rücksetzfrist (00:30 MEZ) wird ein erst 10 min alter
        Vortages-Cache verworfen, und der Fibonacci-Backoff läuft dennoch weiter."""
        coord = _make_coordinator(GeoSpherePrecipitationTodayCoordinator, station_id="11035")
        yesterday = datetime(2026, 12, 6, 0, 0, tzinfo=_VIENNA)
        coord._last_good_data = {
            "value": 8.4,
            "day_start": yesterday,
            "available": True,
            "last_valid_ts": datetime(2026, 12, 6, 23, 0, tzinfo=timezone.utc),
        }
        _age_cache(coord, 10)
        coord._api.get_precipitation_today = AsyncMock(side_effect=GeoSphereApiError("down"))

        after_deadline = datetime(2026, 12, 6, 23, 30, tzinfo=timezone.utc)  # 00:30 MEZ
        with patch("homeassistant.util.dt.utcnow", return_value=after_deadline):
            with pytest.raises(_UpdateFailed) as exc_info:
                await coord._async_update_data()

        assert exc_info.value.translation_key == "precipitation_today_api_error"
        # Fibonacci-Retry (1 min = 60 s) wurde trotz verworfenem Cache geplant!
        coord.hass.async_call_later.assert_called_once()
        assert coord.hass.async_call_later.call_args.args[0] == 60
        assert coord._retry_step == 1

    @pytest.mark.asyncio
    async def test_cache_rejected_when_last_valid_ts_older_than_60_min(self):
        """Monotones Cache-Alter erst 20 min, aber letzter Messwert bereits 70 min alt → verwerfen."""
        coord = _make_coordinator(GeoSpherePrecipitationTodayCoordinator, station_id="11035")
        day_start = datetime(2026, 12, 7, 0, 0, tzinfo=_VIENNA)
        coord._last_good_data = {
            "value": 2.1,
            "day_start": day_start,
            "available": True,
            "last_valid_ts": datetime(2026, 12, 7, 12, 10, tzinfo=timezone.utc),
        }
        _age_cache(coord, 20)
        coord._api.get_precipitation_today = AsyncMock(side_effect=GeoSphereApiError("down"))

        now_utc = datetime(2026, 12, 7, 13, 20, tzinfo=timezone.utc)  # 70 min nach last_valid_ts
        with patch("homeassistant.util.dt.utcnow", return_value=now_utc):
            with pytest.raises(_UpdateFailed):
                await coord._async_update_data()

    @pytest.mark.asyncio
    async def test_cache_rejected_when_monotonic_age_exceeds_60_min(self):
        """Monotones Cache-Alter > 60 min lässt den Cache ablaufen."""
        coord = _make_coordinator(GeoSpherePrecipitationTodayCoordinator, station_id="11035")
        day_start = datetime(2026, 12, 7, 0, 0, tzinfo=_VIENNA)
        now_utc = datetime(2026, 12, 7, 13, 20, tzinfo=timezone.utc)
        coord._last_good_data = {
            "value": 2.1,
            "day_start": day_start,
            "available": True,
            "last_valid_ts": now_utc - timedelta(minutes=10),
        }
        _age_cache(coord, 61)
        coord._api.get_precipitation_today = AsyncMock(side_effect=GeoSphereApiError("down"))

        with patch("homeassistant.util.dt.utcnow", return_value=now_utc):
            with pytest.raises(_UpdateFailed):
                await coord._async_update_data()

    @pytest.mark.asyncio
    async def test_cache_rejected_when_cached_entry_unavailable(self):
        """Ein bereits als unavailable markierter Cache wird bei API-Fehler nicht ausgeliefert."""
        coord = _make_coordinator(GeoSpherePrecipitationTodayCoordinator, station_id="11035")
        day_start = datetime(2026, 12, 7, 0, 0, tzinfo=_VIENNA)
        now_utc = datetime(2026, 12, 7, 13, 20, tzinfo=timezone.utc)
        coord._last_good_data = {
            "value": None,
            "day_start": day_start,
            "available": False,
            "last_valid_ts": None,
        }
        _age_cache(coord, 10)
        coord._api.get_precipitation_today = AsyncMock(side_effect=GeoSphereApiError("down"))

        with patch("homeassistant.util.dt.utcnow", return_value=now_utc):
            with pytest.raises(_UpdateFailed):
                await coord._async_update_data()

    @pytest.mark.asyncio
    async def test_cache_rejected_when_cached_entry_has_no_last_valid_ts(self):
        """Ein Cache-Eintrag ohne Messzeitpunkt gilt mangels Frischenachweis als abgelaufen."""
        coord = _make_coordinator(GeoSpherePrecipitationTodayCoordinator, station_id="11035")
        day_start = datetime(2026, 12, 7, 0, 0, tzinfo=_VIENNA)
        now_utc = datetime(2026, 12, 6, 23, 10, tzinfo=timezone.utc)  # 00:10 MEZ
        coord._last_good_data = {
            "value": 0.0,
            "day_start": day_start,
            "available": True,
            "last_valid_ts": None,
        }
        _age_cache(coord, 5)
        coord._api.get_precipitation_today = AsyncMock(side_effect=GeoSphereApiError("down"))

        with patch("homeassistant.util.dt.utcnow", return_value=now_utc):
            with pytest.raises(_UpdateFailed):
                await coord._async_update_data()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("now_utc", "expected_day_start", "expected_utc_start"),
        [
            # Frühjahrsumstellung 2026-03-29 (23-Stunden-Tag): 00:00 MEZ (+01:00) = 23:00Z Vortag
            (
                datetime(2026, 3, 29, 12, 0, tzinfo=timezone.utc),  # 14:00 MESZ
                datetime(2026, 3, 29, 0, 0, tzinfo=_VIENNA),
                datetime(2026, 3, 28, 23, 0, tzinfo=timezone.utc),
            ),
            # Herbstumstellung 2026-10-25 (25-Stunden-Tag): 00:00 MESZ (+02:00) = 22:00Z Vortag
            (
                datetime(2026, 10, 25, 13, 0, tzinfo=timezone.utc),  # 14:00 MEZ
                datetime(2026, 10, 25, 0, 0, tzinfo=_VIENNA),
                datetime(2026, 10, 24, 22, 0, tzinfo=timezone.utc),
            ),
        ],
        ids=["dst_spring_23h", "dst_fall_25h"],
    )
    async def test_dst_transitions_compute_exact_utc_midnight(
        self, now_utc, expected_day_start, expected_utc_start
    ):
        coord = _make_coordinator(GeoSpherePrecipitationTodayCoordinator, station_id="11035")
        coord._api.get_precipitation_today = AsyncMock(
            return_value={
                "has_rr": True,
                "total": 4.5,
                "last_valid_ts": now_utc - timedelta(minutes=10),
            }
        )

        with patch("homeassistant.util.dt.utcnow", return_value=now_utc):
            result = await coord._async_update_data()

        passed_start = coord._api.get_precipitation_today.call_args.args[1]
        assert passed_start == expected_day_start
        assert passed_start.astimezone(timezone.utc) == expected_utc_start
        assert result["day_start"] == expected_day_start

    def test_reset_timer_fires_at_deadline_and_cancels_idempotently(self):
        """Der Timer feuert zur Frist (00:30), nicht mehr um Mitternacht, und
        ruft nur neu ab, solange noch die Vortagssumme gemeldet ist (#101)."""
        cancel_fn = MagicMock()
        captured = {}

        def _fake_track(_hass, action, **kwargs):
            captured["action"] = action
            captured["kwargs"] = kwargs
            return cancel_fn

        with patch(
            "custom_components.geosphere_austria_plus.coordinator.async_track_time_change",
            side_effect=_fake_track,
        ) as mock_track:
            coord = GeoSpherePrecipitationTodayCoordinator(MagicMock(), "11035")
            # Im Konstruktor wird noch kein Timer registriert (kein Leak bei Setup-Fehler).
            mock_track.assert_not_called()

            coord.start_reset_listener()
            coord.start_reset_listener()  # idempotent
            mock_track.assert_called_once()

        assert PRECIPITATION_TODAY_RESET_DEADLINE == 30
        assert captured["kwargs"] == {"hour": 0, "minute": 30, "second": 0}
        assert getattr(captured["action"], "_hass_callback", False) is True

        # Der Timer weckt keine Listener mehr (kein „unknown“ um Mitternacht).
        listener = MagicMock()
        coord.async_add_listener(listener)
        coord.async_refresh = MagicMock(return_value="refresh-coro")
        fired_at = datetime(2026, 12, 7, 0, 30, tzinfo=_VIENNA)
        now_utc = datetime(2026, 12, 6, 23, 30, tzinfo=timezone.utc)

        with patch("homeassistant.util.dt.utcnow", return_value=now_utc):
            # Noch kein Abruf → nichts zu tun
            coord.data = None
            captured["action"](fired_at)
            # Bereits auf den neuen Tag gewechselt → kein zusätzlicher Abruf
            coord.data = {
                "value": 0.2,
                "day_start": datetime(2026, 12, 7, 0, 0, tzinfo=_VIENNA),
                "available": True,
                "last_valid_ts": now_utc,
            }
            captured["action"](fired_at)
            coord.hass.async_create_task.assert_not_called()

            # Noch die Vortagssumme gemeldet → Abruf zur Frist
            coord.data = {
                "value": 8.4,
                "day_start": datetime(2026, 12, 6, 0, 0, tzinfo=_VIENNA),
                "available": True,
                "last_valid_ts": datetime(2026, 12, 6, 22, 50, tzinfo=timezone.utc),
            }
            captured["action"](fired_at)
        coord.hass.async_create_task.assert_called_once_with("refresh-coro")
        listener.assert_not_called()

        coord.cancel_reset_listener()
        coord.cancel_reset_listener()  # idempotent
        cancel_fn.assert_called_once()

    def test_location_reset_timer_uses_inca_deadline(self):
        captured = {}

        def _fake_track(_hass, action, **kwargs):
            captured["kwargs"] = kwargs
            return MagicMock()

        with patch(
            "custom_components.geosphere_austria_plus.coordinator.async_track_time_change",
            side_effect=_fake_track,
        ):
            GeoSpherePrecipitationLocationCoordinator(
                MagicMock(), 48.2, 16.37
            ).start_reset_listener()

        assert INCA_RESET_DEADLINE == 90
        assert captured["kwargs"] == {"hour": 1, "minute": 30, "second": 0}


# ---------------------------------------------------------------------------
# Tageswechsel der Niederschlagssumme: später zurücksetzen (#101)
# ---------------------------------------------------------------------------

_PREV_START = datetime(2026, 12, 6, 0, 0, tzinfo=_VIENNA)
_DAY_START = datetime(2026, 12, 7, 0, 0, tzinfo=_VIENNA)
_MIDNIGHT_UTC = datetime(2026, 12, 6, 23, 0, tzinfo=timezone.utc)


def _reading(total, last_valid_ts, previous_total, previous_ts, complete):
    return {
        "has_rr": True,
        "total": total,
        "last_valid_ts": last_valid_ts,
        "previous_total": previous_total,
        "previous_last_valid_ts": previous_ts,
        "previous_complete": complete,
    }


def _at(hour, minute):
    """Zeitpunkt am 2026-12-07 in MEZ als UTC."""
    return datetime(2026, 12, 7, hour, minute, tzinfo=_VIENNA).astimezone(timezone.utc)


async def _poll(coord, now_utc, reading):
    """Ein Abruf des Stationskoordinators zum Zeitpunkt now_utc."""
    coord._api.get_precipitation_today = AsyncMock(return_value=reading)
    with patch("homeassistant.util.dt.utcnow", return_value=now_utc):
        return await coord._async_update_data()


class TestPrecipitationDelayedReset:
    @staticmethod
    def _coord(last=None):
        coord = _make_coordinator(GeoSpherePrecipitationTodayCoordinator, station_id="11035")
        coord._last_good_data = last
        return coord

    @staticmethod
    def _yesterday(value, last_valid_ts):
        return {
            "value": value,
            "day_start": _PREV_START,
            "available": True,
            "last_valid_ts": last_valid_ts,
        }

    @pytest.mark.asyncio
    async def test_holds_previous_total_while_midnight_value_is_missing(self):
        """00:05, Mitternachtswert fehlt → Vortagssumme mit altem day_start."""
        prev_ts = _MIDNIGHT_UTC - timedelta(minutes=10)
        coord = self._coord(self._yesterday(8.4, prev_ts))

        result = await _poll(coord, _at(0, 5), _reading(None, None, 8.4, prev_ts, False))

        assert _daily(result) == self._yesterday(8.4, prev_ts)
        assert coord._last_good_data == result

    @pytest.mark.asyncio
    async def test_null_midnight_value_does_not_complete_the_day(self):
        """Mitternachts-Zeitstempel vorhanden, aber null: Der Parser meldet
        previous_complete=False, der Koordinator hält weiter."""
        from custom_components.geosphere_austria_plus.api import GeoSphereApi

        payload = {
            "timestamps": ["2026-12-06T22:50+00:00", "2026-12-06T23:00+00:00", "2026-12-06T23:10+00:00"],
            "features": [{"properties": {"parameters": {"RR": {"data": [1.5, None, 0.3]}}}}],
        }
        reading = GeoSphereApi._parse_precipitation_history(
            payload, _MIDNIGHT_UTC, _at(0, 15), _PREV_START.astimezone(timezone.utc)
        )
        assert reading["previous_complete"] is False
        assert reading["previous_total"] == 1.5
        assert reading["total"] == 0.3

        coord = self._coord(self._yesterday(1.5, _MIDNIGHT_UTC - timedelta(minutes=10)))
        result = await _poll(coord, _at(0, 15), reading)

        assert result["value"] == 1.5
        assert result["day_start"] == _PREV_START

    @pytest.mark.asyncio
    async def test_switches_when_complete_total_was_already_reported(self):
        """Mitternachtswert da und ohne Niederschlag: Die gemeldete Vortagssumme
        ist schon vollständig → sofort neuer Tag, inklusive Regen seit Mitternacht."""
        coord = self._coord(self._yesterday(8.4, _MIDNIGHT_UTC - timedelta(minutes=10)))
        last_ts = _MIDNIGHT_UTC + timedelta(minutes=10)

        result = await _poll(
            coord, _at(0, 13), _reading(0.6, last_ts, 8.4, _MIDNIGHT_UTC, True)
        )

        assert _daily(result) == {
            "value": 0.6,
            "day_start": _DAY_START,
            "available": True,
            "last_valid_ts": last_ts,
        }

    @pytest.mark.asyncio
    async def test_reports_complete_total_once_before_switching(self):
        """Bringt der Abruf das letzte Intervall mit Niederschlag, wird zuerst
        die vollständige Vortagssumme gemeldet und erst beim nächsten Abruf
        gewechselt. Sonst fehlte das letzte Intervall in der Statistik."""
        coord = self._coord(self._yesterday(8.4, _MIDNIGHT_UTC - timedelta(minutes=10)))
        last_ts = _MIDNIGHT_UTC + timedelta(minutes=10)

        first = await _poll(
            coord, _at(0, 13), _reading(0.6, last_ts, 8.9, _MIDNIGHT_UTC, True)
        )
        assert _daily(first) == self._yesterday(8.9, _MIDNIGHT_UTC)

        second = await _poll(
            coord,
            _at(0, 23),
            _reading(0.7, last_ts + timedelta(minutes=10), 8.9, _MIDNIGHT_UTC, True),
        )
        assert second["value"] == 0.7
        assert second["day_start"] == _DAY_START

    @pytest.mark.asyncio
    async def test_deadline_switches_without_midnight_value(self):
        """00:30 ohne Mitternachtswert → trotzdem neuer Tag."""
        prev_ts = _MIDNIGHT_UTC - timedelta(minutes=10)
        coord = self._coord(self._yesterday(8.4, prev_ts))

        just_before = await _poll(
            coord, _at(0, 29), _reading(None, None, 8.4, prev_ts, False)
        )
        assert just_before["day_start"] == _PREV_START

        result = await _poll(coord, _at(0, 30), _reading(None, None, 8.4, prev_ts, False))

        assert result["day_start"] == _DAY_START
        assert result["value"] is None
        assert result["available"] is True

    @pytest.mark.asyncio
    async def test_deadline_switches_even_if_complete_total_was_never_reported(self, caplog):
        coord = self._coord(self._yesterday(8.4, _MIDNIGHT_UTC - timedelta(minutes=10)))
        last_ts = _MIDNIGHT_UTC + timedelta(minutes=20)

        with caplog.at_level("WARNING"):
            result = await _poll(
                coord, _at(0, 30), _reading(0.6, last_ts, 8.9, _MIDNIGHT_UTC, True)
            )

        assert result["day_start"] == _DAY_START
        assert result["value"] == 0.6
        # Die vollständige Summe (8.9) wurde nie gemeldet → Warnung mit 8.4
        warnings = self._deadline_warnings(caplog)
        assert len(warnings) == 1
        assert "8.4 mm" in warnings[0].getMessage()

    @staticmethod
    def _deadline_warnings(caplog):
        return [
            r for r in caplog.records
            if r.levelname == "WARNING" and "Rücksetzfrist" in r.getMessage()
        ]

    @pytest.mark.asyncio
    async def test_deadline_without_midnight_value_logs_warning_once(self, caplog):
        """Frist läuft ohne Mitternachtswert ab → genau eine Warnung mit
        Quelle, Frist und unvollständiger Vortagssumme; vor der Frist keine."""
        prev_ts = _MIDNIGHT_UTC - timedelta(minutes=10)
        coord = self._coord(self._yesterday(8.4, prev_ts))
        reading = _reading(None, None, 8.4, prev_ts, False)

        with caplog.at_level("WARNING"):
            await _poll(coord, _at(0, 29), reading)
            assert self._deadline_warnings(caplog) == []

            await _poll(coord, _at(0, 30), reading)
            await _poll(coord, _at(0, 40), reading)

        warnings = self._deadline_warnings(caplog)
        assert len(warnings) == 1
        message = warnings[0].getMessage()
        assert "GeoSphere Niederschlag heute" in message
        assert "30 min" in message
        assert "8.4 mm" in message

    def test_deadline_warning_guard_holds_while_previous_day_is_still_cached(self, caplog):
        """Absicherung unabhängig vom Ablauf: Bleibt `_last_good_data` beim
        Vortag (z. B. Abbruch nach der Warnung), wird nicht erneut gewarnt."""
        coord = self._coord(self._yesterday(8.4, _MIDNIGHT_UTC - timedelta(minutes=10)))

        with caplog.at_level("WARNING"):
            coord._warn_incomplete_previous_day(_PREV_START, _DAY_START)
            coord._warn_incomplete_previous_day(_PREV_START, _DAY_START)

        assert len(self._deadline_warnings(caplog)) == 1
        assert coord._deadline_warned_day == _DAY_START

    @pytest.mark.asyncio
    async def test_deadline_with_reported_complete_total_logs_no_warning(self, caplog):
        """Vollständige Vortagssumme schon gemeldet, nur der neue Tag hatte
        bis zur Frist noch keinen Wert → keine Warnung."""
        coord = self._coord(self._yesterday(8.4, _MIDNIGHT_UTC))
        reading = _reading(None, None, 8.4, _MIDNIGHT_UTC, True)

        with caplog.at_level("WARNING"):
            result = await _poll(coord, _at(0, 30), reading)

        assert result["day_start"] == _DAY_START
        assert self._deadline_warnings(caplog) == []

    @pytest.mark.asyncio
    async def test_deadline_with_unavailable_previous_day_logs_no_warning(self, caplog):
        """Quelle schon vor Mitternacht ausgefallen: Es gibt keine gemeldete
        Summe, die zu kurz bliebe → keine Warnung."""
        prev_ts = _MIDNIGHT_UTC - timedelta(minutes=70)
        coord = self._coord(
            {"value": None, "day_start": _PREV_START, "available": False, "last_valid_ts": prev_ts}
        )

        with caplog.at_level("WARNING"):
            await _poll(coord, _at(0, 30), _reading(None, None, 3.1, prev_ts, False))

        assert self._deadline_warnings(caplog) == []

    @pytest.mark.asyncio
    async def test_location_deadline_warning_needs_no_station_id(self, caplog):
        """INCA hat keine station_id: Die Warnung nennt Quelle und INCA-Frist."""
        prev_ts = _MIDNIGHT_UTC - timedelta(hours=1)
        coord = _make_coordinator(GeoSpherePrecipitationLocationCoordinator, lat=48.2, lon=16.37)
        coord._last_good_data = self._yesterday(5.0, prev_ts)
        coord._api.get_precipitation_today_location = AsyncMock(
            return_value=_reading(0.0, None, 5.0, prev_ts, False)
        )

        with caplog.at_level("WARNING"), patch(
            "homeassistant.util.dt.utcnow", return_value=_at(1, 30)
        ):
            await coord._async_update_data()

        warnings = self._deadline_warnings(caplog)
        assert len(warnings) == 1
        assert "GeoSphere INCA-Niederschlag heute" in warnings[0].getMessage()
        assert "90 min" in warnings[0].getMessage()

    @pytest.mark.asyncio
    async def test_start_during_hold_shows_previous_total(self):
        """Home Assistant startet um 00:10: Der erste Abruf zeigt die
        Vortagssumme, nicht unknown."""
        prev_ts = _MIDNIGHT_UTC - timedelta(minutes=10)
        coord = self._coord(None)

        result = await _poll(coord, _at(0, 10), _reading(None, None, 3.1, prev_ts, False))

        assert _daily(result) == self._yesterday(3.1, prev_ts)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("total", [0.2, None], ids=["with_value", "no_value_yet"])
    async def test_start_with_complete_previous_day_goes_straight_to_today(self, total):
        """Start nach Veröffentlichung des Mitternachtswerts: Ohne früheren
        Abruf ist unbekannt, ob vor dem Neustart schon zurückgesetzt wurde.
        Die Vortagssumme noch einmal zu melden, könnte den Vortag in der
        Statistik doppelt zählen → direkt der neue Tag."""
        coord = self._coord(None)
        last_ts = None if total is None else _MIDNIGHT_UTC + timedelta(minutes=10)

        result = await _poll(
            coord, _at(0, 15), _reading(total, last_ts, 3.1, _MIDNIGHT_UTC, True)
        )

        assert result["day_start"] == _DAY_START
        assert result["value"] == total
        assert result["available"] is True

    @pytest.mark.asyncio
    async def test_holds_until_new_day_has_a_value(self):
        """Trockene Nacht, 00:05: Mitternachtswert da und Vortagssumme schon
        gemeldet, aber der 00:10-Wert fehlt noch → weiter halten statt
        „unknown“; gewechselt wird, sobald der neue Tag einen Wert hat."""
        prev_ts = _MIDNIGHT_UTC - timedelta(minutes=10)
        coord = self._coord(self._yesterday(8.4, prev_ts))

        first = await _poll(coord, _at(0, 5), _reading(None, None, 8.4, _MIDNIGHT_UTC, True))
        assert _daily(first) == self._yesterday(8.4, _MIDNIGHT_UTC)

        last_ts = _MIDNIGHT_UTC + timedelta(minutes=10)
        second = await _poll(
            coord, _at(0, 15), _reading(0.0, last_ts, 8.4, _MIDNIGHT_UTC, True)
        )
        assert _daily(second) == {
            "value": 0.0,
            "day_start": _DAY_START,
            "available": True,
            "last_valid_ts": last_ts,
        }

    @pytest.mark.asyncio
    async def test_no_previous_day_data_starts_new_day_immediately(self):
        """Erster Tag: Die Quelle hat für den Vortag keinen Wert → kein Halten."""
        coord = self._coord(None)
        last_ts = _MIDNIGHT_UTC + timedelta(minutes=10)

        result = await _poll(coord, _at(0, 15), _reading(0.2, last_ts, None, None, False))

        assert result["day_start"] == _DAY_START
        assert result["value"] == 0.2

    @pytest.mark.asyncio
    async def test_never_returns_to_previous_day_after_switch(self):
        """Verschwindet der Mitternachtswert nach dem Wechsel wieder aus der
        Antwort, bleibt der Sensor beim neuen Tag (kein zweiter Reset)."""
        coord = self._coord(
            {
                "value": 0.2,
                "day_start": _DAY_START,
                "available": True,
                "last_valid_ts": _MIDNIGHT_UTC + timedelta(minutes=10),
            }
        )
        last_ts = _MIDNIGHT_UTC + timedelta(minutes=20)

        result = await _poll(
            coord,
            _at(0, 25),
            _reading(0.3, last_ts, 3.1, _MIDNIGHT_UTC - timedelta(minutes=10), False),
        )

        assert result["day_start"] == _DAY_START
        assert result["value"] == 0.3

    @pytest.mark.asyncio
    async def test_stale_previous_day_is_not_held(self):
        """Letzter Wert des Vortags älter als das Höchstalter (60 min): Die
        Quelle war schon vor Mitternacht veraltet → nichts halten und unavailable."""
        prev_ts = _MIDNIGHT_UTC - timedelta(minutes=70)
        coord = self._coord(None)

        result = await _poll(coord, _at(0, 5), _reading(None, None, 3.1, prev_ts, False))

        assert result["day_start"] == _DAY_START
        assert result["value"] is None
        assert result["available"] is False
        assert result["last_valid_ts"] == prev_ts

    @pytest.mark.asyncio
    async def test_previous_day_timestamp_expires_after_deadline_without_today_values(self):
        """Nach der Frist (00:30) ohne heutigen Messwert läuft die 60-min-Grenze ab
        dem letzten Vortageswert (23:50 → 00:51 ist veraltet, nicht erst 01:01)."""
        prev_ts = _MIDNIGHT_UTC - timedelta(minutes=10)  # 23:50 MEZ
        coord = self._coord(self._yesterday(8.4, prev_ts))
        reading = _reading(None, None, 8.4, prev_ts, False)

        fresh = await _poll(coord, _at(0, 30), reading)
        assert fresh["day_start"] == _DAY_START
        assert fresh["available"] is True
        assert fresh["last_valid_ts"] == prev_ts

        stale = await _poll(coord, _at(0, 51), reading)
        assert stale["day_start"] == _DAY_START
        assert stale["available"] is False
        assert stale["value"] is None
        assert stale["last_valid_ts"] == prev_ts

    @pytest.mark.asyncio
    async def test_api_error_during_hold_serves_held_value_until_deadline(self):
        """API-Fehler während des Haltens: Der gehaltene Wert kommt aus dem
        Cache, aber nicht über die Frist hinaus."""
        prev_ts = _MIDNIGHT_UTC - timedelta(minutes=10)
        coord = self._coord(self._yesterday(8.4, prev_ts))
        held = await _poll(coord, _at(0, 5), _reading(None, None, 8.4, prev_ts, False))
        coord._api.get_precipitation_today = AsyncMock(side_effect=GeoSphereApiError("down"))

        with patch("homeassistant.util.dt.utcnow", return_value=_at(0, 15)):
            assert await coord._async_update_data() == held

        with patch("homeassistant.util.dt.utcnow", return_value=_at(0, 30)):
            with pytest.raises(_UpdateFailed):
                await coord._async_update_data()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("now_utc", "expected_prev_utc", "expected_start_utc", "prev_day_hours"),
        [
            # Tag nach der Frühjahrsumstellung: Der Vortag (29.03.) hat 23 Stunden
            (
                datetime(2026, 3, 29, 22, 5, tzinfo=timezone.utc),  # 30.03. 00:05 MESZ
                datetime(2026, 3, 28, 23, 0, tzinfo=timezone.utc),
                datetime(2026, 3, 29, 22, 0, tzinfo=timezone.utc),
                23,
            ),
            # Tag nach der Herbstumstellung: Der Vortag (25.10.) hat 25 Stunden
            (
                datetime(2026, 10, 25, 23, 5, tzinfo=timezone.utc),  # 26.10. 00:05 MEZ
                datetime(2026, 10, 24, 22, 0, tzinfo=timezone.utc),
                datetime(2026, 10, 25, 23, 0, tzinfo=timezone.utc),
                25,
            ),
        ],
        ids=["after_spring_23h_day", "after_fall_25h_day"],
    )
    async def test_dst_previous_day_window_and_hold(
        self, now_utc, expected_prev_utc, expected_start_utc, prev_day_hours
    ):
        """Der Vortag ist an Umstellungstagen 23 bzw. 25 Stunden lang; das
        Fenster kommt aus dem lokalen Datum, nicht aus −24 h."""
        coord = self._coord(None)
        prev_ts = expected_start_utc - timedelta(minutes=10)
        coord._api.get_precipitation_today = AsyncMock(
            return_value=_reading(None, None, 5.0, prev_ts, False)
        )

        with patch("homeassistant.util.dt.utcnow", return_value=now_utc):
            result = await coord._async_update_data()

        call = coord._api.get_precipitation_today.call_args
        passed_start = call.args[1]
        passed_prev = call.kwargs["previous_start"]
        assert passed_start.astimezone(timezone.utc) == expected_start_utc
        assert passed_prev.astimezone(timezone.utc) == expected_prev_utc
        assert expected_start_utc - expected_prev_utc == timedelta(hours=prev_day_hours)
        assert result["value"] == 5.0
        assert result["day_start"] == passed_prev
