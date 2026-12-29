"""Wechsel der Warnsensoren zum Beginn und Ende einer Warnung (#138).

Echter Koordinator mit steuerbarer Uhr; `Timers` ersetzt
`async_track_point_in_utc_time`.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.geosphere_austria_plus import coordinator as coordinator_module
from custom_components.geosphere_austria_plus.api import GeoSphereApiError
from custom_components.geosphere_austria_plus.coordinator import GeoSphereWarningsCoordinator
from custom_components.geosphere_austria_plus.sensor import (
    GeoSphereCurrentWarningSensor,
    GeoSphereUpcomingWarningSensor,
    GeoSphereWarningSensor,
)

T0 = 1_800_000_000
HOUR = 3600


def _warning(level, begin, end, type_id=1):
    return {
        "id": 1, "type_id": type_id, "level": level, "begin": begin, "end": end,
        "text": f"Stufe {level}", "effects": "", "recommendations": "",
    }


class Clock:
    """Wanduhr und monotone Uhr laufen gemeinsam."""

    def __init__(self):
        self.now = float(T0)

    def utcnow(self):
        return datetime.fromtimestamp(self.now, timezone.utc)

    def monotonic(self):
        return self.now


class Timers:
    """Nimmt Einmal-Timer auf und löst sie auf Wunsch aus."""

    def __init__(self, clock):
        self.clock = clock
        self.active = []

    def track(self, _hass, action, point):
        timer = (action, point.timestamp())
        self.active.append(timer)

        def _cancel():
            if timer in self.active:
                self.active.remove(timer)

        return _cancel

    @property
    def points(self):
        return [point for _, point in self.active]

    def run_due(self):
        """Wie die Ereignisschleife: Fällige Timer laufen, auch vergangene."""
        for timer in [t for t in self.active if t[1] <= self.clock.now]:
            if timer in self.active:
                self.active.remove(timer)
                timer[0](self.clock.utcnow())

    def advance_to(self, moment):
        self.clock.now = float(moment)
        self.run_due()


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(coordinator_module.dt_util, "utcnow", clock.utcnow)
    monkeypatch.setattr(coordinator_module, "_monotonic", clock.monotonic)
    return clock


@pytest.fixture
def timers(clock, monkeypatch):
    timers = Timers(clock)
    monkeypatch.setattr(coordinator_module, "async_track_point_in_utc_time", timers.track)
    return timers


@pytest.fixture
def coordinator(timers):
    coordinator = GeoSphereWarningsCoordinator(MagicMock(), 48.2, 16.4)
    coordinator._api = MagicMock()
    coordinator._api.get_warnings = AsyncMock(return_value=[])
    return coordinator


class Board:
    """Hält wie die Zustandsmaschine fest, was die drei Sensoren zuletzt meldeten."""

    def __init__(self, coordinator):
        self.states = {}
        self.sensors = {
            "all": GeoSphereWarningSensor(coordinator, "e", "Wien"),
            "now": GeoSphereCurrentWarningSensor(coordinator, "e", "Wien"),
            "later": GeoSphereUpcomingWarningSensor(coordinator, "e", "Wien"),
        }
        for name, sensor in self.sensors.items():
            coordinator.async_add_listener(lambda n=name, s=sensor: self._write(n, s))

    def _write(self, name, sensor):
        value = sensor.native_value
        self.between()
        levels = [w["level"] for w in sensor.extra_state_attributes["warnings"]]
        self.states[name] = (value, levels)

    def between(self):
        """Läuft zwischen Wert und Attributen eines Sensors."""

    @property
    def values(self):
        return tuple(self.states[name][0] for name in ("all", "now", "later"))

    @property
    def attributes(self):
        return tuple(self.states[name][1] for name in ("all", "now", "later"))


async def _load(coordinator, *warnings):
    coordinator._api.get_warnings.return_value = list(warnings)
    coordinator._api.get_warnings.side_effect = None
    await coordinator.async_refresh()


# ---------------------------------------------------------------------------
# Nächste Grenze
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(("warnings", "expected"), [
    ([], None),
    ([_warning(1, T0 + 2 * HOUR, T0 + 5 * HOUR)], T0 + 2 * HOUR),
    ([_warning(1, T0 - HOUR, T0 + 5 * HOUR)], T0 + 5 * HOUR),
    ([_warning(1, T0 + 3 * HOUR, None), _warning(2, None, T0 + HOUR)], T0 + HOUR),
    ([_warning(1, None, None)], None),
    ([_warning(1, T0 - HOUR, None)], None),
    ([_warning(1, T0, T0 + HOUR)], T0 + HOUR),            # Beginn genau jetzt
    ([_warning(1, T0 - 2 * HOUR, T0)], None),             # Ende genau jetzt
    ([_warning(1, T0 + HOUR, T0 - HOUR)], None),          # ungültig: Ende vor Beginn, vorbei
])
async def test_timer_is_set_to_the_next_boundary(coordinator, timers, warnings, expected):
    await _load(coordinator, *warnings)
    coordinator.start_boundary_listener()
    assert timers.points == ([] if expected is None else [expected])


async def test_start_without_data_waits_for_the_first_success(coordinator, timers):
    coordinator._api.get_warnings.side_effect = GeoSphereApiError("down")
    await coordinator.async_refresh()
    assert coordinator.data is None
    coordinator.start_boundary_listener()
    assert timers.points == []

    await _load(coordinator, _warning(2, T0 + HOUR, None))
    assert timers.points == [T0 + HOUR]


async def test_no_timer_before_the_start(coordinator, timers):
    await _load(coordinator, _warning(2, T0 + HOUR, None))
    assert timers.points == []


async def test_boundary_between_first_fetch_and_start(coordinator, timers, clock):
    """Der Start rechnet neu, sonst fehlte der Wechsel bis zum nächsten Abruf."""
    board = Board(coordinator)
    await _load(coordinator, _warning(2, T0 + 5, T0 + HOUR))
    assert board.values == (2, 0, 2)
    clock.now += 10
    coordinator.start_boundary_listener()
    assert board.values == (2, 2, 0)
    assert timers.points == [T0 + HOUR]


async def test_start_is_idempotent_and_restartable(coordinator, timers):
    await _load(coordinator, _warning(2, T0 + HOUR, None))
    listener = MagicMock()
    coordinator.async_add_listener(listener)
    coordinator.start_boundary_listener()
    coordinator.start_boundary_listener()
    listener.assert_called_once_with()
    assert timers.points == [T0 + HOUR]
    coordinator.cancel_boundary_listener()
    assert timers.points == []
    coordinator.start_boundary_listener()
    assert timers.points == [T0 + HOUR]


# ---------------------------------------------------------------------------
# Wechsel ohne Abruf
# ---------------------------------------------------------------------------

async def test_switches_at_begin_and_end_without_a_request(coordinator, timers):
    board = Board(coordinator)
    await _load(coordinator, _warning(3, T0 + HOUR, T0 + 3 * HOUR))
    coordinator.start_boundary_listener()
    coordinator._api.get_warnings.reset_mock()
    assert board.values == (3, 0, 3)
    assert board.attributes == ([3], [], [3])

    timers.advance_to(T0 + HOUR)
    assert board.values == (3, 3, 0)
    assert board.attributes == ([3], [3], [])

    timers.advance_to(T0 + 3 * HOUR)
    assert board.values == (0, 0, 0)
    assert timers.points == []
    coordinator._api.get_warnings.assert_not_called()
    coordinator.hass.async_create_task.assert_not_called()


async def test_end_and_begin_at_the_same_moment(coordinator, timers):
    board = Board(coordinator)
    await _load(
        coordinator,
        _warning(1, None, T0 + HOUR), _warning(3, T0 + HOUR, T0 + 2 * HOUR),
    )
    coordinator.start_boundary_listener()
    assert board.values == (3, 1, 3)
    timers.advance_to(T0 + HOUR)
    assert board.values == (3, 3, 0)
    assert board.attributes == ([3], [3], [])
    assert timers.points == [T0 + 2 * HOUR]


async def test_falls_back_to_a_lower_running_warning(coordinator, timers):
    board = Board(coordinator)
    await _load(coordinator, _warning(3, None, T0 + HOUR), _warning(1, None, None))
    coordinator.start_boundary_listener()
    assert board.values == (3, 3, 0)
    timers.advance_to(T0 + HOUR)
    assert board.values == (1, 1, 0)


async def test_new_data_replaces_the_timer(coordinator, timers):
    board = Board(coordinator)
    await _load(coordinator, _warning(2, None, None), _warning(1, T0 + HOUR, None))
    coordinator.start_boundary_listener()
    assert timers.points == [T0 + HOUR]
    await _load(coordinator, _warning(1, T0 + 2 * HOUR, None))
    assert timers.points == [T0 + 2 * HOUR]
    # Die Warnung ohne Ende ist mit der neuen Antwort verschwunden
    assert board.values == (1, 0, 1)


async def test_callbacks_run_in_the_event_loop(coordinator, timers):
    """Ohne @callback liefe der Timer im Executor-Thread (#53)."""
    await _load(coordinator, _warning(2, T0 + HOUR, None))
    coordinator.start_boundary_listener()
    assert timers.active[0][0]._hass_callback is True
    assert GeoSphereWarningsCoordinator.async_update_listeners._hass_callback is True


# ---------------------------------------------------------------------------
# Uhr springt während der Benachrichtigung über eine Grenze
# ---------------------------------------------------------------------------

async def test_boundary_during_a_notification_is_not_lost(coordinator, timers, clock):
    board = Board(coordinator)
    await _load(coordinator, _warning(3, T0 + 1, T0 + HOUR))
    coordinator.start_boundary_listener()

    def tick():
        clock.now += 1

    board.between = tick
    coordinator.async_update_listeners()
    assert clock.now > T0 + 1
    # Alle Werte und Attribute zeigen gemeinsam noch den Stand vor der Grenze
    assert board.values == (3, 0, 3)
    assert board.attributes == ([3], [], [3])
    assert timers.points == [T0 + 1]

    board.between = lambda: None
    timers.run_due()
    assert board.values == (3, 3, 0)
    assert board.attributes == ([3], [3], [])
    assert timers.points == [T0 + HOUR]


async def test_evaluation_time_follows_the_clock_outside_a_notification(coordinator, clock):
    assert coordinator.evaluation_time == T0
    clock.now += 60
    assert coordinator.evaluation_time == T0 + 60


@pytest.mark.parametrize("trigger", ["update", "timer"])
async def test_failing_listener_does_not_stop_the_timer(coordinator, timers, trigger):
    """HA 2024.11 reicht die Ausnahme durch; die nächste Grenze bleibt geplant."""
    board = Board(coordinator)
    await _load(coordinator, _warning(2, T0 + HOUR, T0 + 2 * HOUR))
    coordinator.start_boundary_listener()

    def fail():
        raise RuntimeError("Listener")

    board.between = fail
    if trigger == "update":
        with pytest.raises(RuntimeError):
            coordinator.async_update_listeners()
        expected = T0 + HOUR
    else:
        with pytest.raises(RuntimeError):
            timers.advance_to(T0 + HOUR)
        expected = T0 + 2 * HOUR
    assert timers.points == [expected]
    assert coordinator._evaluation_time is None

    board.between = lambda: None
    timers.advance_to(expected)
    assert board.values == ((2, 2, 0) if trigger == "update" else (0, 0, 0))


# ---------------------------------------------------------------------------
# Ausfall der API
# ---------------------------------------------------------------------------

async def test_switches_while_the_api_is_down(coordinator, timers, clock):
    board = Board(coordinator)
    late = _warning(1, T0 + 10 * HOUR, T0 + 12 * HOUR)
    await _load(coordinator, _warning(3, T0 + 600, T0 + 1800), late)
    coordinator.start_boundary_listener()

    coordinator._api.get_warnings.side_effect = GeoSphereApiError("down")
    clock.now += 300
    await coordinator.async_refresh()
    assert coordinator.last_update_success is True
    coordinator._api.get_warnings.reset_mock()

    timers.advance_to(T0 + 600)
    assert board.values == (3, 3, 1)
    timers.advance_to(T0 + 1800)
    assert board.values == (1, 0, 1)
    coordinator._api.get_warnings.assert_not_called()
    assert timers.points == [T0 + 10 * HOUR]

    # Cache abgelaufen: Sensoren nicht verfügbar, kein Timer für alte Daten
    clock.now = T0 + 3 * HOUR
    await coordinator.async_refresh()
    assert coordinator.last_update_success is False
    assert [s.available for s in board.sensors.values()] == [False] * 3
    assert timers.points == []

    await _load(coordinator, late)
    assert [s.available for s in board.sensors.values()] == [True] * 3
    assert timers.points == [T0 + 10 * HOUR]


# ---------------------------------------------------------------------------
# Entladen
# ---------------------------------------------------------------------------

async def test_running_request_sets_no_timer_after_unload(coordinator, timers):
    await _load(coordinator, _warning(2, T0 + HOUR, None))
    coordinator.start_boundary_listener()
    release = asyncio.Event()

    async def blocked(*_args):
        await release.wait()
        return [_warning(3, T0 + 2 * HOUR, None)]

    coordinator._api.get_warnings.side_effect = blocked
    request = asyncio.ensure_future(coordinator.async_refresh())
    await asyncio.sleep(0)
    coordinator.cancel_boundary_listener()
    assert timers.points == []

    release.set()
    await request
    assert coordinator.data[0]["level"] == 3
    assert timers.points == []
    coordinator.cancel_boundary_listener()
