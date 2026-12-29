"""Wiederholung nach dem ersten Abruf und Aufräumen danach (#162)."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

from homeassistant.core import CoreState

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
    """Ohne Fehler der Plattformen scheitert die Vorhersage (ConfigEntryNotReady)."""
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
        assert str(exc.value) == "first refresh"
    else:
        assert exc.value is error
        assert len(listeners_at_failure) == 1

    assert len(created) == (3 if error is None else 4)
    assert timers.delays == [1] * len(created)
    assert timers.pending == {}
    assert not hass.data.get(DOMAIN)
    for coordinator in created:
        assert coordinator.shut_down
        assert coordinator._listeners == []


async def test_failed_setup_closes_the_history():
    hass, entry = _hass(), _entry([])
    histories = []

    async def _forward(*_args):
        histories.append(hass.data[DOMAIN]["id"]["forecast_history"])
        raise asyncio.CancelledError

    hass.config_entries.async_forward_entry_setups = _forward
    with patch.object(integration, "er"), pytest.raises(asyncio.CancelledError):
        await integration.async_setup_entry(hass, entry)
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
