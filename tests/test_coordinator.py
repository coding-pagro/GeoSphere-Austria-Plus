"""Tests für Coordinator-Fallback und Fibonacci-Retry bei API-Fehlern."""
from __future__ import annotations

import asyncio
import sys
from datetime import timedelta
import pytest
from unittest.mock import AsyncMock, MagicMock, call, patch

# conftest already populated sys.modules with HA stubs.
# Import from the mocked module so isinstance checks match.
from homeassistant.helpers.update_coordinator import UpdateFailed as _UpdateFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator as _BaseCoordinator

from custom_components.geosphere_austria_plus.coordinator import (
    GeoSphereCurrentCoordinator,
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
    NOWCAST_MAX_CACHE_AGE,
    OPEN_METEO_MAX_CACHE_AGE,
    WARNINGS_MAX_CACHE_AGE,
)
from custom_components.geosphere_austria_plus.api import GeoSphereApiError


# ---------------------------------------------------------------------------
# Hilfsfunktion
# ---------------------------------------------------------------------------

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
        coord.hass.async_create_task = MagicMock(return_value=fake_task)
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

        coord.hass.async_create_task.assert_called_once()
        assert coord._pending_retry_task is fake_task
        assert coord._cancel_retry is None  # Timer-Handle wurde geleert

    @pytest.mark.asyncio
    async def test_retry_callback_runs_in_event_loop(self):
        """Regression #53: Ohne @callback führt HA den Timer-Callback im
        Executor-Thread aus → async_create_task wirft RuntimeError."""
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
    async def test_timeout_without_cache_raises_update_failed(self):
        coord = _make_coordinator(GeoSphereOpenMeteoDailyCoordinator, lat=48.2, lon=16.37)
        coord._session = MagicMock()
        with patch(
            "custom_components.geosphere_austria_plus.coordinator.fetch_open_meteo_daily",
            side_effect=TimeoutError(),
        ):
            with pytest.raises(_UpdateFailed):
                await coord._async_update_data()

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
        coord.hass.async_create_task = asyncio.ensure_future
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


class TestCacheMaxAgePerSource:
    """Jeder Coordinator bekommt das Höchstalter seiner Datenquelle aus const.py."""

    @pytest.mark.parametrize(
        ("factory", "minutes"),
        [
            (lambda h: GeoSphereCurrentCoordinator(h, "11035"), CURRENT_MAX_CACHE_AGE),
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
