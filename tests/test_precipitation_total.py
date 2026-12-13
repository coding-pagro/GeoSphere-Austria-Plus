"""Tests für den fortlaufenden Niederschlagszähler (#116)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from custom_components.geosphere_austria_plus.const import CURRENT_MAX_CACHE_AGE
from custom_components.geosphere_austria_plus.coordinator import (
    GeoSpherePrecipitationLocationCoordinator,
    GeoSpherePrecipitationTodayCoordinator,
)
from custom_components.geosphere_austria_plus.precipitation_total import (
    PrecipitationTotal,
)
from custom_components.geosphere_austria_plus.sensor import (
    GeoSpherePrecipitationLocationTotalSensor,
    GeoSpherePrecipitationTotalSensor,
)

VIENNA = ZoneInfo("Europe/Vienna")
MON, TUE, WED = "2026-12-07", "2026-12-08", "2026-12-09"
SOURCE = "tawes:11035@Europe/Vienna"


def _counter(**booked: float | None) -> PrecipitationTotal:
    return PrecipitationTotal(total=10.0, source_key=SOURCE, booked=dict(booked))


class TestBooking:
    def test_first_update_sets_baseline_without_counting(self):
        counter = PrecipitationTotal()
        counter.update(SOURCE, {MON: 4.0, TUE: 1.0})
        assert counter.total == 0.0
        assert counter.booked == {MON: 4.0, TUE: 1.0}

    def test_baseline_waits_for_a_sum(self):
        counter = PrecipitationTotal()
        counter.update(SOURCE, {MON: None, TUE: None})
        assert counter.booked == {}
        assert counter.source_key == ""

    def test_missing_sum_at_baseline_is_adopted_not_counted(self):
        counter = PrecipitationTotal()
        counter.update(SOURCE, {MON: 4.0, TUE: None})
        counter.update(SOURCE, {MON: 4.0, TUE: 2.0})
        assert counter.total == 0.0
        counter.update(SOURCE, {MON: 4.0, TUE: 2.5})
        assert counter.total == 0.5

    def test_adds_increases_only_once(self):
        counter = _counter(**{MON: 0.0, TUE: 1.0})
        for _ in range(3):  # wiederholte Antwort (Cache)
            counter.update(SOURCE, {MON: 0.0, TUE: 1.6})
        assert counter.total == 10.6

    def test_downward_correction_is_ignored(self):
        counter = _counter(**{MON: 0.0, TUE: 5.0})
        counter.update(SOURCE, {MON: 0.0, TUE: 3.0})
        counter.update(SOURCE, {MON: 0.0, TUE: 5.5})
        assert counter.total == 10.5
        assert counter.booked[TUE] == 5.5

    def test_late_interval_of_previous_day_after_day_change(self):
        """Der neue Tag ist schon gebucht, der Vortag wächst noch nach."""
        counter = _counter(**{MON: 0.0, TUE: 8.0})
        counter.update(SOURCE, {TUE: 8.0, WED: 0.2})
        counter.update(SOURCE, {TUE: 8.4, WED: 0.2})
        assert counter.total == 10.6
        assert counter.booked == {TUE: 8.4, WED: 0.2}

    def test_new_day_counts_from_zero(self):
        counter = _counter(**{MON: 4.0, TUE: 8.0})
        counter.update(SOURCE, {TUE: 8.0, WED: 1.5})
        assert counter.total == 11.5

    def test_day_first_seen_without_sum_is_counted_later(self):
        counter = _counter(**{MON: 4.0, TUE: 8.0})
        counter.update(SOURCE, {TUE: 8.0, WED: None})
        counter.update(SOURCE, {TUE: 8.0, WED: 0.7})
        assert counter.total == 10.7

    def test_outage_books_both_requested_days(self):
        """Ausfall seit Montag: Dienstag und Mittwoch liegen im Abruf."""
        counter = _counter(**{"2026-12-06": 1.0, MON: 4.0})
        counter.update(SOURCE, {TUE: 6.0, WED: 1.0})
        assert counter.total == 17.0
        assert counter.booked == {TUE: 6.0, WED: 1.0}

    def test_older_date_is_ignored(self):
        counter = _counter(**{TUE: 1.0, WED: 2.0})
        counter.update(SOURCE, {MON: 9.0, TUE: 1.0})
        assert counter.total == 10.0
        assert MON not in counter.booked

    def test_source_change_keeps_total_and_sets_new_baseline(self):
        counter = _counter(**{MON: 0.0, TUE: 1.0})
        counter.update("tawes:99@Europe/Vienna", {MON: 7.0, TUE: 9.0})
        assert counter.total == 10.0
        counter.update("tawes:99@Europe/Vienna", {MON: 7.0, TUE: 9.3})
        assert counter.total == 10.3

    def test_source_change_without_sums_waits(self):
        counter = _counter(**{MON: 0.0, TUE: 1.0})
        counter.update("tawes:99@Europe/Vienna", {MON: None, TUE: None})
        assert counter.source_key == SOURCE


class TestStoredState:
    def test_round_trip(self):
        counter = _counter(**{MON: 4.0, TUE: None})
        assert PrecipitationTotal.from_dict(counter.as_dict()) == counter

    @pytest.mark.parametrize(
        "change",
        [
            {"total": -1.0},
            {"total": "3"},
            {"total": float("nan")},
            {"total": True},
            {"source_key": None},
            {"booked": []},
            {"booked": {"gestern": 1.0}},
            {"booked": {MON: -0.1}},
            {"booked": {1: 1.0}},
        ],
    )
    def test_rejects_invalid_values(self, change):
        data = {**_counter(**{MON: 4.0}).as_dict(), **change}
        with pytest.raises(ValueError):
            PrecipitationTotal.from_dict(data)

    def test_rejects_missing_key(self):
        with pytest.raises(ValueError):
            PrecipitationTotal.from_dict({"total": 1.0})


# ---------------------------------------------------------------------------
# Koordinator: Rohsummen
# ---------------------------------------------------------------------------

def _coordinator(cls=GeoSpherePrecipitationTodayCoordinator, **attrs):
    coord = cls.__new__(cls)
    coord._api = MagicMock()
    coord.hass = MagicMock()
    coord.data = None
    coord.last_update_success = True
    coord._last_good_data = None
    coord._missing_rr_logged = False
    coord.station_id = "11035"
    coord.lat = 48.2
    coord.lon = 16.4
    coord._retry_init(CURRENT_MAX_CACHE_AGE)
    for key, value in attrs.items():
        setattr(coord, key, value)
    return coord


async def _fetch(coord, now_utc, reading):
    coord._api.get_precipitation_today = AsyncMock(return_value=reading)
    coord._api.get_precipitation_today_location = AsyncMock(return_value=reading)
    with patch("homeassistant.util.dt.utcnow", return_value=now_utc):
        coord.data = await coord._async_update_data()
    return coord.data


_NOON = datetime(2026, 12, 8, 11, 0, tzinfo=timezone.utc)
_MIDNIGHT = datetime(2026, 12, 7, 23, 0, tzinfo=timezone.utc)  # 08.12. 00:00 MEZ


def _reading(total, last_ts, previous_total, previous_ts, complete=True):
    return {
        "has_rr": True,
        "total": total,
        "last_valid_ts": last_ts,
        "previous_total": previous_total,
        "previous_last_valid_ts": previous_ts,
        "previous_complete": complete,
    }


class TestCoordinatorDaySums:
    @pytest.mark.asyncio
    async def test_both_days_keyed_by_local_date(self):
        data = await _fetch(
            _coordinator(), _NOON, _reading(1.5, _NOON, 8.4, _MIDNIGHT)
        )
        assert data["day_sums"] == {MON: 8.4, TUE: 1.5}
        assert data["has_rr"] is True

    @pytest.mark.asyncio
    async def test_held_previous_day_still_delivers_today(self):
        """Der Tagessensor zeigt noch den Vortag, der Zähler bekommt beide Tage."""
        now = _MIDNIGHT + timedelta(minutes=15)
        coord = _coordinator(
            _last_good_data={
                "value": 8.0,
                "day_start": datetime(2026, 12, 7, tzinfo=VIENNA),
                "available": True,
                "last_valid_ts": _MIDNIGHT - timedelta(minutes=10),
            }
        )
        data = await _fetch(coord, now, _reading(0.3, now, 8.4, _MIDNIGHT))
        assert data["value"] == 8.4
        assert data["day_sums"] == {MON: 8.4, TUE: 0.3}

    @pytest.mark.asyncio
    async def test_total_without_measurement_is_not_a_sum(self):
        """INCA setzt kurz nach Mitternacht 0,0 ohne veröffentlichten Wert."""
        now = _MIDNIGHT + timedelta(minutes=5)
        coord = _coordinator(GeoSpherePrecipitationLocationCoordinator)
        data = await _fetch(
            coord, now, _reading(0.0, None, 8.4, _MIDNIGHT - timedelta(hours=1), False)
        )
        assert data["day_sums"] == {MON: 8.4, TUE: None}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "cls",
        [
            GeoSpherePrecipitationTodayCoordinator,
            GeoSpherePrecipitationLocationCoordinator,
        ],
    )
    async def test_request_crossing_midnight_shifts_the_dates(self, cls):
        """Start um 23:59:59, Antwort um 00:00:02: Die Tagessumme der Antwort
        gehört jetzt zum Vortag, der neue Tag hat noch keine."""
        reading = _reading(
            9.8, _MIDNIGHT - timedelta(minutes=10),
            4.0, _MIDNIGHT - timedelta(days=1),
        )
        coord = _coordinator(cls)
        coord._api.get_precipitation_today = AsyncMock(return_value=reading)
        coord._api.get_precipitation_today_location = AsyncMock(return_value=reading)
        clock = [_MIDNIGHT - timedelta(seconds=1), _MIDNIGHT + timedelta(seconds=2)]

        with patch("homeassistant.util.dt.utcnow", side_effect=clock):
            data = await coord._async_update_data()

        assert data["day_sums"] == {MON: 9.8, TUE: None}

    @pytest.mark.asyncio
    async def test_source_without_rr(self):
        data = await _fetch(
            _coordinator(), _NOON,
            {"has_rr": False, "total": None, "last_valid_ts": None},
        )
        assert data["has_rr"] is False
        assert data["day_sums"] == {}

    def test_source_ids(self):
        assert _coordinator().source_id == "tawes:11035"
        assert (
            _coordinator(GeoSpherePrecipitationLocationCoordinator).source_id
            == "inca:48.2,16.4"
        )


# ---------------------------------------------------------------------------
# Sensoren
# ---------------------------------------------------------------------------

def _data(day_sums, has_rr=True):
    return {
        "value": None,
        "day_start": datetime(2026, 12, 8, tzinfo=VIENNA),
        "available": True,
        "last_valid_ts": _NOON,
        "day_sums": day_sums,
        "has_rr": has_rr,
    }


def _sensor(data, stored=None, cls=GeoSpherePrecipitationTotalSensor, success=True):
    coord = MagicMock()
    coord.data = data
    coord.last_update_success = success
    coord.source_id = "tawes:11035"
    sensor = cls(coord, "entry", "Wien")
    sensor.hass = MagicMock()
    sensor.hass.config.time_zone = "Europe/Vienna"
    sensor.entity_id = "sensor.wien_niederschlag_gesamt"
    if stored is not None:
        extra = MagicMock()
        extra.as_dict.return_value = stored
        sensor.async_get_last_extra_data = AsyncMock(return_value=extra)
    return sensor


class TestTotalSensor:
    def test_identity(self):
        station = _sensor(None)
        location = _sensor(None, cls=GeoSpherePrecipitationLocationTotalSensor)
        assert station.unique_id == "geosphere_plus_entry_precipitation_total"
        assert location.unique_id == "geosphere_plus_entry_precipitation_total_location"
        assert station._attr_state_class == "total_increasing"

    @pytest.mark.asyncio
    async def test_restored_total_is_shown_only_after_sums_are_booked(self):
        """Nach einem Absturz kann der gespeicherte Stand zu klein sein."""
        stored = _counter(**{MON: 0.0, TUE: 1.0}).as_dict()
        sensor = _sensor(None, stored)

        await sensor.async_added_to_hass()
        assert sensor.available is False

        sensor.coordinator.data = _data({MON: 0.0, TUE: 3.0})
        sensor._handle_coordinator_update()
        assert sensor.available is True
        assert sensor.native_value == 12.0

    @pytest.mark.asyncio
    async def test_books_present_data_when_added(self):
        stored = _counter(**{MON: 0.0, TUE: 1.0}).as_dict()
        sensor = _sensor(_data({MON: 0.0, TUE: 3.0}), stored)

        await sensor.async_added_to_hass()

        assert sensor.available is True
        assert sensor.native_value == 12.0

    @pytest.mark.asyncio
    async def test_stays_available_during_outage(self):
        sensor = _sensor(_data({MON: 0.0, TUE: 1.0}))
        await sensor.async_added_to_hass()

        sensor.coordinator.last_update_success = False
        sensor.coordinator.data = _data({MON: 0.0, TUE: 9.0})
        sensor._handle_coordinator_update()

        assert sensor.available is True
        assert sensor.native_value == 0.0  # alte Daten werden nicht gebucht

    @pytest.mark.asyncio
    async def test_unavailable_without_any_sum(self):
        sensor = _sensor(_data({MON: None, TUE: None}))
        await sensor.async_added_to_hass()
        assert sensor.available is False

    @pytest.mark.asyncio
    async def test_unavailable_when_source_loses_rr(self):
        sensor = _sensor(_data({MON: 0.0, TUE: 1.0}))
        await sensor.async_added_to_hass()

        sensor.coordinator.data = _data({}, has_rr=False)
        sensor._handle_coordinator_update()

        assert sensor.available is False

    @pytest.mark.asyncio
    async def test_invalid_stored_state_starts_over(self, caplog):
        sensor = _sensor(_data({MON: 0.0, TUE: 1.0}), {"total": "kaputt"})

        with caplog.at_level("WARNING"):
            await sensor.async_added_to_hass()

        assert sensor.native_value == 0.0
        assert "nicht lesbar" in caplog.text

    @pytest.mark.asyncio
    async def test_saves_state(self):
        sensor = _sensor(_data({MON: 0.0, TUE: 1.0}))
        await sensor.async_added_to_hass()

        assert sensor.extra_restore_state_data.as_dict() == {
            "total": 0.0,
            "source_key": SOURCE,
            "booked": {MON: 0.0, TUE: 1.0},
        }
