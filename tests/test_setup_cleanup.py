"""Wiederholung nach dem ersten Abruf und Aufräumen danach (#162)."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

from homeassistant.core import CoreState
from homeassistant.exceptions import ConfigEntryNotReady

import custom_components.geosphere_austria_plus as integration
from custom_components.geosphere_austria_plus import coordinator as c
from custom_components.geosphere_austria_plus.api import GeoSphereApi
from custom_components.geosphere_austria_plus.const import (
    DATA_AIR_QUALITY,
    DATA_CURRENT,
    DATA_FORECASTS,
    DATA_WARNINGS,
    DOMAIN,
)

MODEL = "nwp-v2-1h-1km"
SOURCES = [
    (c.GeoSphereCurrentCoordinator, ("11035",)),
    (c.GeoSpherePrecipitationTodayCoordinator, ("11035",)),
    (c.GeoSpherePrecipitationLocationCoordinator, (48.2, 16.4)),
    (c.GeoSphereLocationCurrentCoordinator, (48.2, 16.4)),
    (c.GeoSphereRainNowcastCoordinator, (48.2, 16.4)),
    (c.GeoSphereWarningsCoordinator, (48.2, 16.4)),
    (c.GeoSphereAirQualityCoordinator, (48.2, 16.4)),
    (c.GeoSphereOpenMeteoDailyCoordinator, (48.2, 16.4)),
]


class _Timers:
    """Zeitgeber von async_call_later, die noch nicht abgelaufen oder abgemeldet sind."""

    def __init__(self, hass):
        self.pending = {}
        self.delays = []
        hass.async_call_later.side_effect = self._call_later

    def _call_later(self, delay, action):
        key = object()
        self.pending[key] = action
        self.delays.append(delay // 60)
        return lambda: self.pending.pop(key)

    def fire(self):
        (key, action), = self.pending.items()
        del self.pending[key]
        action(None)


def _hass():
    hass = MagicMock()
    hass.data = {}
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
    hass.async_create_background_task = lambda coro, name: asyncio.create_task(coro)
    return hass


def _down():
    return MagicMock(get=MagicMock(side_effect=aiohttp.ClientConnectionError("down")))


@pytest.fixture(autouse=True)
def session():
    with patch.object(c, "async_get_clientsession", return_value=_down()) as getter:
        yield getter


@pytest.mark.parametrize(("cls", "args"), SOURCES)
async def test_every_optional_source_retries_from_the_first_failure(cls, args):
    hass = _hass()
    timers = _Timers(hass)
    coordinator = cls(hass, *args)
    await coordinator.async_refresh()
    for _ in range(8):
        timers.fire()
        await coordinator._pending_retry_task
    assert timers.delays == [1, 2, 3, 5, 8, 13, 21, 30, 30]
    assert len(timers.pending) == 1
    assert coordinator._serving_cache is False

    coordinator._reset_retry_state()  # wie nach einem erfolgreichen Abruf
    assert timers.pending == {}
    await coordinator.async_refresh()
    assert timers.delays[-1] == 1


async def test_no_retry_while_stopping():
    hass = _hass()
    timers = _Timers(hass)
    hass.state = CoreState.stopping
    await c.GeoSphereWarningsCoordinator(hass, 48.2, 16.4).async_refresh()
    assert timers.delays == []


async def test_a_timer_that_fires_after_the_stop_does_nothing():
    hass = _hass()
    timers = _Timers(hass)
    coordinator = c.GeoSphereWarningsCoordinator(hass, 48.2, 16.4)
    await coordinator.async_refresh()
    (action,) = timers.pending.values()
    coordinator.stop_retries()
    action(None)
    assert coordinator._pending_retry_task is None


def _entry(models, **data):
    entry = MagicMock(entry_id="id", options={})
    entry.data = {
        "lat": 48.2, "lon": 16.4, "station_id": "11035", "forecast_models": models,
        "forecast_alignment": True, **data,
    }
    return entry


def _track(created):
    """Alle angelegten Coordinator merken, auch die eines gescheiterten Setups."""
    original = c._RetryMixin._retry_init

    def _init(self, minutes):
        created.append(self)
        original(self, minutes)

    return patch.object(c._RetryMixin, "_retry_init", _init)


@pytest.mark.parametrize(("models", "error"), [
    ([MODEL], None),
    ([], RuntimeError("Plattform")),
    ([], asyncio.CancelledError()),
])
async def test_failed_setup_leaves_nothing_behind(models, error):
    """Ohne Fehler der Plattformen antwortet keine Quelle (ConfigEntryNotReady)."""
    hass, entry, created = _hass(), _entry(models), []
    timers = _Timers(hass)
    listeners_at_failure = []

    async def _forward(*_args):
        listeners_at_failure.extend(hass.data[DOMAIN]["id"][DATA_CURRENT]._listeners)
        raise error

    hass.config_entries.async_forward_entry_setups = _forward
    with _track(created), patch.object(integration, "er"):
        with pytest.raises(BaseException) as exc:
            await integration.async_setup_entry(hass, entry)
    if error is None:
        assert isinstance(exc.value, ConfigEntryNotReady)
    else:
        assert exc.value is error
        assert len(listeners_at_failure) == 1

    assert len(created) == (5 if error is None else 4)
    assert timers.delays == [1] * len(created)
    assert timers.pending == {}
    assert not hass.data.get(DOMAIN)
    for coordinator in created:
        assert coordinator.shut_down
        assert coordinator._listeners == []
    # Schon angelegte Entitäten haben eigene Zeitgeber
    unload = hass.config_entries.async_unload_platforms
    assert unload.await_count == (0 if error is None else 1)


@pytest.mark.parametrize("unload", [True, False, RuntimeError("48.20817")])
async def test_failed_setup_cleans_up_when_unloading_fails(unload, caplog):
    """Der Rest wird trotzdem aufgeräumt, und der ursprüngliche Fehler bleibt."""
    hass, entry, created = _hass(), _entry([]), []
    hass.config_entries.async_unload_platforms.side_effect = [unload]
    histories = []

    async def _forward(*_args):
        histories.append(hass.data[DOMAIN]["id"]["forecast_history"])
        raise asyncio.CancelledError

    hass.config_entries.async_forward_entry_setups = _forward
    with _track(created), patch.object(integration, "er"):
        with pytest.raises(asyncio.CancelledError):
            await integration.async_setup_entry(hass, entry)
    assert len(created) == 4
    assert all(coordinator.shut_down for coordinator in created)
    assert histories[0]._closed is True
    logged = [m for m in caplog.messages if "Aufräumen unvollständig" in m]
    assert logged == (
        ["Aufräumen unvollständig: 48.21"] if isinstance(unload, Exception) else []
    )


async def test_failing_shutdown_does_not_stop_the_cleanup():
    hass, entry, created = _hass(), _entry([]), []
    histories = []

    async def _forward(*_args):
        histories.append(hass.data[DOMAIN]["id"]["forecast_history"])
        created[0].async_shutdown = AsyncMock(side_effect=RuntimeError("shutdown"))
        raise asyncio.CancelledError

    hass.config_entries.async_forward_entry_setups = _forward
    with _track(created), patch.object(integration, "er"):
        with pytest.raises(asyncio.CancelledError):
            await integration.async_setup_entry(hass, entry)
    created[0].async_shutdown.assert_awaited_once()
    assert all(coordinator.shut_down for coordinator in created[1:])
    hass.config_entries.async_unload_platforms.assert_awaited_once()
    assert histories[0]._closed is True


async def test_failing_cancel_does_not_stop_the_cleanup():
    hass, entry, created = _hass(), _entry([]), []
    station_retrier = MagicMock()
    histories = []

    async def _forward(*_args):
        coordinators = hass.data[DOMAIN]["id"]
        histories.append(coordinators["forecast_history"])
        remove = coordinators[integration._CANCEL_STATION_RETRIER]
        station_retrier.side_effect = lambda: (remove(), 1 / 0)
        coordinators[integration._CANCEL_STATION_RETRIER] = station_retrier
        raise asyncio.CancelledError

    hass.config_entries.async_forward_entry_setups = _forward
    with _track(created), patch.object(integration, "er"):
        with pytest.raises(asyncio.CancelledError):
            await integration.async_setup_entry(hass, entry)
    station_retrier.assert_called_once()
    assert all(c_._retries_stopped and c_.shut_down for c_ in created)
    hass.config_entries.async_unload_platforms.assert_awaited_once()
    assert histories[0]._closed is True


async def test_cancelled_cleanup_still_closes_the_history():
    hass, entry, created = _hass(), _entry([]), []
    hass.config_entries.async_unload_platforms.side_effect = asyncio.CancelledError
    histories = []

    async def _forward(*_args):
        histories.append(hass.data[DOMAIN]["id"]["forecast_history"])
        raise RuntimeError("Plattform")

    hass.config_entries.async_forward_entry_setups = _forward
    with _track(created), patch.object(integration, "er"):
        with pytest.raises(asyncio.CancelledError):
            await integration.async_setup_entry(hass, entry)
    assert all(coordinator.shut_down for coordinator in created)
    assert histories[0]._closed is True


def _blocked(started, release):
    """Antwort, die erst nach `release` scheitert."""
    response = MagicMock()

    async def _enter(_self):
        started.set()
        await release.wait()
        raise aiohttp.ClientConnectionError("down")

    response.__aenter__ = _enter
    response.__aexit__ = AsyncMock(return_value=False)
    return MagicMock(get=MagicMock(return_value=response))


async def test_regular_fetch_failing_after_unload_plans_nothing():
    hass, entry = _hass(), _entry([])
    timers = _Timers(hass)
    warnings = c.GeoSphereWarningsCoordinator(hass, 48.2, 16.4)
    started, release = asyncio.Event(), asyncio.Event()
    warnings._api = GeoSphereApi(_blocked(started, release))
    hass.data = {DOMAIN: {"id": {DATA_FORECASTS: {}, DATA_WARNINGS: warnings}}}
    fetch = asyncio.create_task(warnings.async_refresh())
    await started.wait()
    assert await integration.async_unload_entry(hass, entry)
    release.set()
    await fetch
    assert warnings.last_update_success is False
    assert timers.delays == []


@pytest.mark.parametrize("stop_while", ["waiting", "fetching"])
async def test_station_series_does_not_reach_a_stopped_coordinator(stop_while):
    """Der Nachholabruf der Stationsreihe überlebt das Entladen nicht."""
    forecast = c.GeoSphereForecastCoordinator(_hass(), 48.2, 16.4, MODEL)
    forecast.data = [{"datetime": "x"}]
    forecast.last_update_success = forecast._station_forecast_stale = True
    forecast.async_update_listeners = MagicMock()
    started, release = asyncio.Event(), asyncio.Event()

    async def _update(_data):
        started.set()
        await release.wait()
        forecast._station_forecast_stale = False

    forecast._update_station_forecast = AsyncMock(side_effect=_update)
    lock = forecast._fetch_lock()
    if stop_while == "waiting":
        await lock.acquire()
    task = asyncio.create_task(forecast.async_retry_station_forecast())
    if stop_while == "waiting":
        await asyncio.sleep(0)
        forecast.stop_retries()
        release.set()
        lock.release()
    else:
        await started.wait()
        forecast.stop_retries()
        release.set()
    await task
    assert forecast._update_station_forecast.await_count == (stop_while == "fetching")
    forecast.async_update_listeners.assert_not_called()


async def test_running_retry_is_cancelled():
    hass, entry = _hass(), _entry([])
    timers = _Timers(hass)
    air = c.GeoSphereAirQualityCoordinator(hass, 48.2, 16.4)
    await air.async_refresh()
    started = asyncio.Event()
    air._api = GeoSphereApi(_blocked(started, asyncio.Event()))
    timers.fire()
    task = air._pending_retry_task
    await started.wait()
    hass.data = {DOMAIN: {"id": {DATA_FORECASTS: {}, DATA_AIR_QUALITY: air}}}
    await integration.async_unload_entry(hass, entry)
    with pytest.raises(asyncio.CancelledError):
        await task
    assert timers.pending == {}


async def test_without_models_an_outage_does_not_abort_setup():
    hass = _hass()
    with patch.object(integration, "er") as er:
        er.async_entries_for_config_entry.return_value = []
        assert await integration.async_setup_entry(hass, _entry([])) is True


class _SlowModel:
    """Vorhersage, die erst nach `release` antwortet; die Einrichtung wartet kaum."""

    def __init__(self):
        self.started, self.release = asyncio.Event(), asyncio.Event()
        self.hours = [{"datetime": "2026-12-29T12:00:00+00:00"}]

    async def get_forecast(self, *_args):
        self.started.set()
        await self.release.wait()
        return self.hours


@pytest.fixture
def slow():
    with patch.object(c, "FORECAST_SETUP_WAIT", 0.01):
        yield _SlowModel()


async def test_slow_model_does_not_hold_up_the_setup(slow):
    """Die Antwort nach Ablauf der Wartezeit wird trotzdem übernommen (#167)."""
    hass = _hass()
    timers = _Timers(hass)
    forecast = c.GeoSphereForecastCoordinator(hass, 48.2, 16.4, "nowcast-v1-15min-1km")
    forecast._api = slow
    await forecast.async_first_refresh()
    assert slow.started.is_set()
    assert forecast.last_update_success is False
    assert forecast.data is None

    updated = MagicMock()
    forecast.async_add_listener(updated)
    task = forecast._first_refresh_task
    slow.release.set()
    await task
    assert forecast.last_update_success is True
    assert forecast.data == slow.hours
    updated.assert_called_once_with()
    assert timers.pending == {}


async def test_fast_model_is_ready_after_the_first_refresh(slow):
    forecast = c.GeoSphereForecastCoordinator(_hass(), 48.2, 16.4, "nowcast-v1-15min-1km")
    forecast._api = slow
    slow.release.set()
    await forecast.async_first_refresh()
    assert forecast.last_update_success is True
    assert forecast.data == slow.hours


async def test_failed_model_retries_after_a_minute():
    hass = _hass()
    timers = _Timers(hass)
    forecast = c.GeoSphereForecastCoordinator(hass, 48.2, 16.4, MODEL)
    await forecast.async_first_refresh()
    assert forecast.last_update_success is False
    assert timers.delays == [1]
    assert len(timers.pending) == 1


async def test_unload_cancels_a_first_fetch_that_is_still_running(slow):
    hass = _hass()
    timers = _Timers(hass)
    forecast = c.GeoSphereForecastCoordinator(hass, 48.2, 16.4, MODEL)
    forecast._api = slow
    await forecast.async_first_refresh()
    task = forecast._first_refresh_task
    hass.data = {DOMAIN: {"id": {DATA_FORECASTS: {MODEL: forecast}}}}
    await integration.async_unload_entry(hass, _entry([MODEL]))
    with pytest.raises(asyncio.CancelledError):
        await task
    assert forecast.data is None
    assert timers.delays == []


async def test_cancelled_setup_cancels_the_first_fetch():
    """Bricht Home Assistant die Einrichtung ab, läuft kein Abruf weiter."""
    hass, created, slow = _hass(), [], _SlowModel()
    with (
        _track(created),
        patch.object(integration, "er"),
        patch.object(c.GeoSphereApi, "get_forecast", slow.get_forecast),
    ):
        setup = asyncio.create_task(integration.async_setup_entry(hass, _entry([MODEL])))
        await slow.started.wait()
        task = created[-1]._first_refresh_task
        setup.cancel()
        with pytest.raises(asyncio.CancelledError):
            await setup
        with pytest.raises(asyncio.CancelledError):
            await task
    assert created[-1].shut_down


NOWCAST = "nowcast-v1-15min-1km"


def _setup(hass, created, get_forecast, models, *, warnings_up=False, **data):
    """Einrichtung mit echten Coordinatoren; nur die Vorhersage antwortet nach Vorgabe."""
    entry = _entry(models, forecast_alignment=False, **data)

    async def _run():
        with (
            _track(created),
            patch.object(integration, "er") as er,
            patch.object(c.GeoSphereApi, "get_forecast", get_forecast),
        ):
            er.async_entries_for_config_entry.return_value = []
            if not warnings_up:
                return await integration.async_setup_entry(hass, entry)
            with patch.object(c.GeoSphereApi, "get_warnings", AsyncMock(return_value=[])):
                return await integration.async_setup_entry(hass, entry)

    return entry, asyncio.create_task(_run())


async def test_slow_model_as_only_source_is_waited_for(slow):
    """Ein Abbruch nach der Wartezeit begänne den Abruf bei jedem Versuch von vorn (#167)."""
    hass, created = _hass(), []
    _, setup = _setup(hass, created, slow.get_forecast, [NOWCAST])
    await slow.started.wait()
    await asyncio.sleep(0.05)
    assert not setup.done()
    slow.release.set()
    assert await setup is True
    assert hass.data[DOMAIN]["id"][DATA_FORECASTS][NOWCAST].data == slow.hours


async def test_first_answer_of_several_slow_models_is_enough(slow):
    """Ein hängendes Modell hält das andere nicht auf, sobald es liefert (#167)."""
    hass, created, hanging = _hass(), [], "nowcast-v2"

    async def _get(_self, _lat, _lon, model, *_args):
        if model == hanging:
            await asyncio.Event().wait()
        return await slow.get_forecast()

    _, setup = _setup(hass, created, _get, [hanging, NOWCAST])
    await slow.started.wait()
    await asyncio.sleep(0.05)
    assert not setup.done()
    slow.release.set()
    assert await asyncio.wait_for(setup, 1) is True
    forecasts = hass.data[DOMAIN]["id"][DATA_FORECASTS]
    assert forecasts[NOWCAST].data == slow.hours
    assert forecasts[hanging].running_first_refresh is not None
    integration._stop_coordinators(hass.data[DOMAIN]["id"])


async def test_setup_goes_on_without_the_slow_model_if_another_source_works(slow):
    hass, created = _hass(), []
    _, setup = _setup(hass, created, slow.get_forecast, [NOWCAST], warnings_up=True)
    assert await setup is True
    forecast = hass.data[DOMAIN]["id"][DATA_FORECASTS][NOWCAST]
    assert forecast.last_update_success is False
    slow.release.set()
    await asyncio.wait({forecast._first_refresh_task})
    assert forecast.last_update_success is True
    assert forecast._report_failure is False


async def test_failure_after_the_wait_is_logged_with_its_cause(slow, caplog):
    """Home Assistant meldet ihn nicht mehr, weil die Quelle schon als ausgefallen gilt."""
    hass = _hass()
    timers = _Timers(hass)
    forecast = c.GeoSphereForecastCoordinator(hass, 48.20817, 16.37386, MODEL)

    async def _late_failure(*_args):
        await slow.release.wait()
        raise c.GeoSphereApiError("503 bei 48.20817")

    forecast._api = MagicMock(get_forecast=_late_failure)
    await forecast.async_first_refresh()
    slow.release.set()
    await asyncio.wait({forecast._first_refresh_task})
    causes = [r for r in caplog.records if "503" in r.getMessage()]
    assert [r.levelname for r in causes] == ["WARNING"]
    assert "48.20817" not in caplog.text
    assert timers.delays == [1]

    with caplog.at_level("DEBUG"):
        timers.fire()
        await forecast._pending_retry_task
    assert [r.levelname for r in caplog.records if "503" in r.getMessage()] == ["WARNING", "DEBUG"]


async def test_setup_failing_after_the_wait_cancels_the_first_fetch(slow):
    hass, created = _hass(), []
    hass.config_entries.async_forward_entry_setups.side_effect = RuntimeError("Plattform")
    _, setup = _setup(hass, created, slow.get_forecast, [NOWCAST], warnings_up=True)
    with pytest.raises(RuntimeError, match="Plattform"):
        await setup
    (forecast,) = [x for x in created if isinstance(x, c.GeoSphereForecastCoordinator)]
    await asyncio.wait({forecast._first_refresh_task})
    assert forecast._first_refresh_task.cancelled()
    assert forecast.data is None


async def test_one_failing_model_keeps_the_other_and_recovers():
    hass, created, down = _hass(), [], {NOWCAST}
    timers = _Timers(hass)
    hours = [{"datetime": "2026-12-29T12:00:00+00:00"}]

    async def _get(_self, _lat, _lon, model, *_args):
        if model in down:
            raise c.GeoSphereApiError("503")
        return hours

    other = "nowcast-v2"
    _, setup = _setup(
        hass, created, _get, [NOWCAST, other],
        station_id="", enable_warnings=False, enable_air_quality=False,
        enable_precipitation_location=False, enable_location_current=False,
    )
    assert await setup is True
    forecasts = hass.data[DOMAIN]["id"][DATA_FORECASTS]
    assert (forecasts[NOWCAST].last_update_success, forecasts[other].last_update_success) == (
        False, True,
    )
    down.clear()
    with patch.object(c.GeoSphereApi, "get_forecast", _get):
        timers.fire()
        await forecasts[NOWCAST]._pending_retry_task
    assert forecasts[NOWCAST].last_update_success is True
    assert forecasts[NOWCAST].data == hours


@pytest.mark.parametrize("unload", [False, True])
async def test_station_series_ends_with_the_main_fetch(unload):
    """Weder ein Fehler des Hauptabrufs noch das Entladen lässt den Zusatzabruf laufen."""
    hass, cancelled, started = _hass(), [], asyncio.Event()
    _Timers(hass)
    forecast = c.GeoSphereForecastCoordinator(
        hass, 48.2, 16.4, NOWCAST, station_point=lambda: (47.0, 15.0)
    )

    async def _get(lat, *_args):
        if lat == 48.2 and not unload:
            await started.wait()
            raise c.GeoSphereApiError("503")
        if lat != 48.2:
            started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(lat)
            raise

    forecast._api = MagicMock(get_forecast=_get)
    first = asyncio.create_task(forecast.async_first_refresh())
    await started.wait()
    if unload:
        forecast.stop_retries()
    await first
    await asyncio.sleep(0)
    assert sorted(cancelled) == ([47.0, 48.2] if unload else [47.0])
