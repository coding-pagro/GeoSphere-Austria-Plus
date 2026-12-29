"""Tests für die Tagessumme des Niederschlags an den Koordinaten (INCA-Analyse, #97)."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from homeassistant.helpers.update_coordinator import DataUpdateCoordinator as _BaseCoordinator
from homeassistant.helpers.update_coordinator import UpdateFailed as _UpdateFailed

from custom_components.geosphere_austria_plus import _async_refresh_optional, config_flow
from custom_components.geosphere_austria_plus.api import (
    GeoSphereApi, GeoSphereApiError, GeoSphereOutOfDomainError,
)
from custom_components.geosphere_austria_plus.config_flow import (
    GeoSphereAustriaPlusConfigFlow,
    GeoSphereOptionsFlowHandler,
    _parse_user_input,
)
from custom_components.geosphere_austria_plus.const import (
    CONF_ENABLE_PRECIPITATION_LOCATION,
    CONF_FORECAST_MODELS,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_NAME,
    CONF_STATION_ID,
    DATA_PRECIPITATION_LOCATION,
    DOMAIN,
    INCA_MAX_CACHE_AGE,
    INCA_QUERY_LEAD_HOURS,
    INCA_RESET_DEADLINE,
    INCA_UPDATE_INTERVAL,
    inca_location_enabled,
)
from custom_components.geosphere_austria_plus.coordinator import (
    GeoSpherePrecipitationLocationCoordinator,
    GeoSpherePrecipitationTodayCoordinator,
    _monotonic,
)
from custom_components.geosphere_austria_plus.sensor import (
    GeoSpherePrecipitationLocationSensor,
    GeoSpherePrecipitationLocationTotalSensor,
    GeoSpherePrecipitationTodaySensor,
    async_setup_entry,
)
from custom_components.geosphere_austria_plus.runtime import GeoSphereRuntimeData

VIENNA = ZoneInfo("Europe/Vienna")
ENTRY_ID = "abc123entryid"
LAT, LON = 48.21, 16.37
# Lokale Mitternacht 2026-12-07 (MEZ) = 23:00 UTC am Vortag
DAY_START_UTC = datetime(2026, 12, 6, 23, 0, tzinfo=timezone.utc)
DAY_START_LOCAL = datetime(2026, 12, 7, 0, 0, tzinfo=VIENNA)
PREV_START_LOCAL = datetime(2026, 12, 6, 0, 0, tzinfo=VIENNA)
PREV_START_UTC = datetime(2026, 12, 5, 23, 0, tzinfo=timezone.utc)


def _daily(data):
    """Teil der Koordinatordaten für den Tagessensor (ohne Felder des Gesamtzählers)."""
    return {k: v for k, v in data.items() if k not in ("day_sums", "has_rr")}


# ---------------------------------------------------------------------------
# Schalter-Standardwert
# ---------------------------------------------------------------------------

class TestIncaLocationEnabled:
    @pytest.mark.parametrize(
        ("configured", "station_id", "expected"),
        [
            (None, None, True),       # keine Auswahl, keine Station → an
            (None, "", True),
            (None, "11035", False),   # keine Auswahl, Station → aus
            (True, "11035", True),    # ausdrücklich an trotz Station
            (False, None, False),     # ausdrücklich aus ohne Station
            (True, None, True),
            (False, "11035", False),
        ],
    )
    def test_effective_value(self, configured, station_id, expected):
        assert inca_location_enabled(configured, station_id) is expected


# ---------------------------------------------------------------------------
# API: get_precipitation_today_location
# ---------------------------------------------------------------------------

def _inca_payload(timestamps, values, *, include_feature=True, param="tp"):
    """Antwort von inca-v2-1h-1km; v2 nennt die Stundensumme `tp` (v1: `RR`)."""
    if not include_feature:
        return {"timestamps": timestamps, "features": []}
    return {
        "timestamps": timestamps,
        "features": [{
            "geometry": {"type": "Point", "coordinates": [16.374, 48.197]},
            "properties": {"parameters": {param: {
                "name": "total precipitation", "unit": "kg m-2", "data": values,
            }}},
        }],
    }


def _session_for(payload, status=200):
    resp = AsyncMock()
    resp.status = status
    resp.json = AsyncMock(return_value=payload)
    resp.raise_for_status = MagicMock()
    resp.__aenter__ = AsyncMock(return_value=resp)
    resp.__aexit__ = AsyncMock(return_value=False)
    session = MagicMock()
    session.get = MagicMock(return_value=resp)
    return session


class TestGetPrecipitationTodayLocation:
    async def test_url_starts_before_midnight_and_sum_counts_from_midnight(self):
        """Abruf ab 3 h vor Mitternacht; gezählt wird nur start < ts <= end."""
        payload = _inca_payload(
            [
                "2026-12-06T21:00+00:00",
                "2026-12-06T22:00+00:00",
                "2026-12-06T23:00+00:00",  # endet um lokale Mitternacht → Vortag
                "2026-12-07T00:00+00:00",
                "2026-12-07T01:00+00:00",
                "2026-12-07T02:00+00:00",
            ],
            [7.0, 8.0, 9.0, 0.1, 0.2, None],
        )
        session = _session_for(payload)
        api = GeoSphereApi(session)
        end = datetime(2026, 12, 7, 2, 40, tzinfo=timezone.utc)

        result = await api.get_precipitation_today_location(LAT, LON, DAY_START_UTC, end)

        url = session.get.call_args.args[0]
        # INCA v1 wird Ende Dezember 2026 eingestellt; Nachfolger ist v2 mit `tp`
        assert "/timeseries/historical/inca-v2-1h-1km" in url
        assert "parameters=tp" in url
        assert f"lat_lon={LAT},{LON}" in url
        assert INCA_QUERY_LEAD_HOURS == 3
        assert "start=2026-12-06T20:00:00Z" in url
        assert "end=2026-12-07T02:40:00Z" in url
        assert "output_format=geojson" in url
        assert result == {
            "has_rr": True,
            "total": 0.3,
            "last_valid_ts": datetime(2026, 12, 7, 1, 0, tzinfo=timezone.utc),
        }

    async def test_local_start_is_converted_to_utc(self):
        session = _session_for(_inca_payload(["2026-12-06T23:00+00:00"], [1.0]))
        api = GeoSphereApi(session)

        await api.get_precipitation_today_location(
            LAT, LON, DAY_START_LOCAL, datetime(2026, 12, 6, 23, 20, tzinfo=timezone.utc)
        )

        assert "start=2026-12-06T20:00:00Z" in session.get.call_args.args[0]

    async def test_v1_parameter_name_is_not_read(self):
        """Eine Antwort mit `RR` (INCA v1) liefert bei INCA keine Summe; nur `tp` zählt."""
        payload = _inca_payload(["2026-12-07T00:00+00:00"], [1.0], param="RR")
        api = GeoSphereApi(_session_for(payload))

        result = await api.get_precipitation_today_location(
            LAT, LON, DAY_START_UTC, datetime(2026, 12, 7, 0, 40, tzinfo=timezone.utc)
        )

        assert result == {"has_rr": False, "total": None, "last_valid_ts": None}

    async def test_no_hour_published_since_midnight_is_zero(self):
        """00:20 lokal: Nur Stunden des Vortags sind da → 0,0 statt unbekannt."""
        payload = _inca_payload(
            ["2026-12-06T21:00+00:00", "2026-12-06T22:00+00:00", "2026-12-06T23:00+00:00"],
            [1.0, 2.0, 3.0],
        )
        api = GeoSphereApi(_session_for(payload))

        result = await api.get_precipitation_today_location(
            LAT, LON, DAY_START_UTC, datetime(2026, 12, 6, 23, 20, tzinfo=timezone.utc)
        )

        assert result == {"has_rr": True, "total": 0.0, "last_valid_ts": None}

    async def test_previous_start_yields_two_totals_from_one_request(self):
        """Abruf ab 3 h vor der Mitternacht des Vortags; Vortag
        (previous_start < ts <= start) und laufender Tag getrennt summiert (#101)."""
        payload = _inca_payload(
            [
                "2026-12-05T23:00+00:00",  # endet um die Mitternacht des Vortags → Tag davor
                "2026-12-06T00:00+00:00",
                "2026-12-06T22:00+00:00",
                "2026-12-06T23:00+00:00",  # Stunde 23–24 des Vortags
                "2026-12-07T00:00+00:00",
            ],
            [7.0, 1.0, 2.0, 1.2, 0.3],
        )
        session = _session_for(payload)
        api = GeoSphereApi(session)

        result = await api.get_precipitation_today_location(
            LAT, LON, DAY_START_LOCAL,
            datetime(2026, 12, 7, 0, 40, tzinfo=timezone.utc),
            previous_start=PREV_START_LOCAL,
        )

        session.get.assert_called_once()
        url = session.get.call_args.args[0]
        assert "start=2026-12-05T20:00:00Z" in url
        assert "end=2026-12-07T00:40:00Z" in url
        assert result == {
            "has_rr": True,
            "total": 0.3,
            "last_valid_ts": datetime(2026, 12, 7, 0, 0, tzinfo=timezone.utc),
            "previous_total": 4.2,
            "previous_last_valid_ts": DAY_START_UTC,
            "previous_complete": True,
        }

    async def test_zero_rule_applies_to_current_day_only(self):
        """00:20: Stunde 23–24 fehlt noch. Laufender Tag 0,0; der Vortag ist
        unvollständig und seine Summe endet bei der Stunde 22–23."""
        payload = _inca_payload(
            ["2026-12-06T21:00+00:00", "2026-12-06T22:00+00:00"], [1.0, 2.0]
        )
        api = GeoSphereApi(_session_for(payload))

        result = await api.get_precipitation_today_location(
            LAT, LON, DAY_START_UTC,
            datetime(2026, 12, 6, 23, 20, tzinfo=timezone.utc),
            previous_start=PREV_START_UTC,
        )

        assert result == {
            "has_rr": True,
            "total": 0.0,
            "last_valid_ts": None,
            "previous_total": 3.0,
            "previous_last_valid_ts": datetime(2026, 12, 6, 22, 0, tzinfo=timezone.utc),
            "previous_complete": False,
        }

    async def test_null_hour_at_midnight_is_not_complete(self):
        payload = _inca_payload(
            ["2026-12-06T22:00+00:00", "2026-12-06T23:00+00:00"], [2.0, None]
        )
        api = GeoSphereApi(_session_for(payload))

        result = await api.get_precipitation_today_location(
            LAT, LON, DAY_START_UTC,
            datetime(2026, 12, 6, 23, 50, tzinfo=timezone.utc),
            previous_start=PREV_START_UTC,
        )

        assert result["previous_complete"] is False
        assert result["previous_total"] == 2.0

    async def test_published_hours_all_null_stay_unknown(self):
        """Veröffentlichte, aber leere Stunden sind kein Nullniederschlag."""
        payload = _inca_payload(
            ["2026-12-06T23:00+00:00", "2026-12-07T00:00+00:00", "2026-12-07T01:00+00:00"],
            [3.0, None, None],
        )
        api = GeoSphereApi(_session_for(payload))

        result = await api.get_precipitation_today_location(
            LAT, LON, DAY_START_UTC, datetime(2026, 12, 7, 1, 30, tzinfo=timezone.utc)
        )

        assert result == {"has_rr": True, "total": None, "last_valid_ts": None}

    async def test_negative_values_are_ignored(self):
        payload = _inca_payload(
            ["2026-12-07T00:00+00:00", "2026-12-07T01:00+00:00"], [-1.0, 0.4]
        )
        api = GeoSphereApi(_session_for(payload))

        result = await api.get_precipitation_today_location(
            LAT, LON, DAY_START_UTC, datetime(2026, 12, 7, 1, 30, tzinfo=timezone.utc)
        )

        assert result["total"] == 0.4

    async def test_no_feature_means_no_rr(self):
        api = GeoSphereApi(_session_for(_inca_payload([], [], include_feature=False)))

        result = await api.get_precipitation_today_location(
            LAT, LON, DAY_START_UTC, datetime(2026, 12, 7, 1, 30, tzinfo=timezone.utc)
        )

        assert result == {"has_rr": False, "total": None, "last_valid_ts": None}

    async def test_point_outside_domain_raises_with_detail(self):
        session = _session_for(
            {"detail": "Requested point 52.5,13.4 is outside of dataset bounds!"}, status=400
        )
        api = GeoSphereApi(session)

        with pytest.raises(GeoSphereOutOfDomainError, match="outside of dataset bounds"):
            await api.get_precipitation_today_location(
                52.5, 13.4, DAY_START_UTC, datetime(2026, 12, 7, 1, 30, tzinfo=timezone.utc)
            )

    async def test_non_dict_response_raises(self):
        api = GeoSphereApi(_session_for(["unexpected"]))

        with pytest.raises(GeoSphereApiError, match="unerwartetes Antwortformat"):
            await api.get_precipitation_today_location(
                LAT, LON, DAY_START_UTC, datetime(2026, 12, 7, 1, 30, tzinfo=timezone.utc)
            )

    async def test_start_after_end_is_rejected(self):
        api = GeoSphereApi(MagicMock())

        with pytest.raises(ValueError):
            await api.get_precipitation_today_location(
                LAT, LON, DAY_START_UTC, DAY_START_UTC - timedelta(minutes=1)
            )

    def test_has_timestamp_in_window_handles_naive_and_broken_stamps(self):
        end = datetime(2026, 12, 7, 1, 30, tzinfo=timezone.utc)
        assert GeoSphereApi._has_timestamp_in_window(
            {"timestamps": ["kaputt", None, "2026-12-07T01:00"]}, DAY_START_UTC, end
        ) is True
        assert GeoSphereApi._has_timestamp_in_window(
            {"timestamps": ["2026-12-06T23:00+00:00", "2026-12-07T02:00Z"]}, DAY_START_UTC, end
        ) is False
        assert GeoSphereApi._has_timestamp_in_window({}, DAY_START_UTC, end) is False


# ---------------------------------------------------------------------------
# Koordinator
# ---------------------------------------------------------------------------

def _make_coordinator():
    """Koordinator ohne __init__ (wie in test_coordinator.py), API gemockt."""
    coord = GeoSpherePrecipitationLocationCoordinator.__new__(
        GeoSpherePrecipitationLocationCoordinator
    )
    _BaseCoordinator.__init__(coord, hass=MagicMock())
    coord._last_good_data = None
    coord._last_good_time = _monotonic()
    coord._max_cache_age = timedelta(minutes=INCA_MAX_CACHE_AGE)
    coord._serving_cache = False
    coord._expiry_logged = False
    coord._retry_step = 0
    coord._cancel_retry = None
    coord._pending_retry_task = None
    coord._missing_rr_logged = False
    coord._api = MagicMock()
    coord.lat = LAT
    coord.lon = LON
    return coord


class TestIncaDomain:
    @pytest.mark.parametrize("detail", [
        "Requested point -33.87654, 151 is outside of dataset bounds",
        "Requested point 51.5,-0.1 is outside of dataset bounds!",
    ])
    async def test_spatial_error_independent_of_coordinate_format(self, detail):
        client = GeoSphereApi(_session_for({"detail": detail}, status=400))
        with pytest.raises(GeoSphereOutOfDomainError):
            await client.get_precipitation_today_location(LAT, LON, DAY_START_UTC, DAY_START_UTC)

    @pytest.mark.parametrize("detail", [
        "Requested time is outside of dataset bounds!",
        "Invalid parameter", ["outside of dataset bounds"], None, ValueError("not JSON"),
    ])
    async def test_ambiguous_400_remains_retryable(self, detail):
        session = _session_for({"detail": detail}, status=400)
        if isinstance(detail, ValueError):
            session.get.return_value.json.side_effect = detail
        with pytest.raises(GeoSphereApiError) as exc:
            await GeoSphereApi(session).get_precipitation_today_location(
                LAT, LON, DAY_START_UTC, DAY_START_UTC
            )
        assert type(exc.value) is GeoSphereApiError

    async def test_outside_on_setup_warns_once_and_stops_until_reload(self, caplog):
        coord = _make_coordinator()  # ohne __init__
        coord.update_interval = timedelta(minutes=15)
        session = _session_for(
            {"detail": "Requested point 52.0,10.0 is outside of dataset bounds!"}, 400
        )
        coord._api = GeoSphereApi(session)
        with caplog.at_level(logging.WARNING):
            await _async_refresh_optional(coord, "INCA-Tagessumme")
            assert not coord.last_update_success
            assert coord.update_interval is None
            assert coord._out_of_domain is True
            with pytest.raises(_UpdateFailed):
                await coord._async_update_data()
            await coord.async_refresh()
        assert len(caplog.records) == 1
        assert caplog.records[0].levelno == logging.WARNING
        assert "außerhalb" in caplog.text and "INCA" in caplog.text
        session.get.assert_called_once()
        coord.hass.async_call_later.assert_not_called()
        assert _make_coordinator()._out_of_domain is False

    async def test_domain_change_after_outage_notifies_running_total(self):
        coord = _make_coordinator()
        coord.last_update_success = False
        coord._api.get_precipitation_today_location = AsyncMock(
            side_effect=GeoSphereOutOfDomainError("outside")
        )
        listener = MagicMock()
        coord.async_add_listener(listener)
        await coord.async_refresh()
        await coord.async_refresh()
        listener.assert_called_once_with()

    async def test_pending_retry_and_reset_cannot_fetch_or_serve_old_data(self, caplog):
        coord = _make_coordinator()
        coord._cancel_reset_listener = None
        tasks = []

        def schedule(coro, name=None):
            task = asyncio.create_task(coro)
            tasks.append(task)
            return task

        coord.hass.async_create_task.side_effect = schedule
        coord.hass.async_create_background_task.side_effect = schedule
        coord.data = coord._last_good_data = {
            "day_start": PREV_START_LOCAL, "day_sums": {"2026-12-06": 2.0},
            "has_rr": True, "available": True, "value": 2.0, "last_valid_ts": DAY_START_UTC,
        }
        sensor = GeoSpherePrecipitationLocationTotalSensor(coord, ENTRY_ID, "Wien")
        sensor.hass = coord.hass
        sensor._book()
        coord.data["day_sums"]["2026-12-06"] = 3.5
        sensor._book()
        assert sensor.available and sensor.native_value == 1.5
        fetch = coord._api.get_precipitation_today_location = AsyncMock(side_effect=[
            GeoSphereApiError("timeout"), GeoSphereOutOfDomainError("outside"),
        ])
        now = DAY_START_UTC + timedelta(minutes=20)
        with (
            patch("homeassistant.util.dt.utcnow", return_value=now),
            patch("custom_components.geosphere_austria_plus.coordinator.async_track_time_change") as track,
        ):
            await coord.async_refresh()
            assert coord.last_update_success
            retry = coord.hass.async_call_later.call_args.args[1]
            coord.start_reset_listener()
            reset = track.call_args.args[1]
            caplog.clear()
            await coord.async_refresh()
            assert not coord.last_update_success
            assert not coord._serving_cache
            assert not sensor.available and sensor.native_value == 1.5
            for trigger in (retry, reset):
                trigger(now)
                await tasks[-1]
            assert len(tasks) == 2
            assert coord.update_interval is None
            assert fetch.await_count == 2
            coord.hass.async_call_later.assert_called_once()
            assert len(caplog.records) == 1


class TestPrecipitationLocationCoordinator:
    def test_constructor_uses_inca_settings(self):
        coord = GeoSpherePrecipitationLocationCoordinator(MagicMock(), LAT, LON)

        assert isinstance(coord, GeoSpherePrecipitationTodayCoordinator)
        assert (coord.lat, coord.lon) == (LAT, LON)
        assert INCA_UPDATE_INTERVAL == 15
        assert INCA_MAX_CACHE_AGE == 180
        assert coord._max_cache_age == timedelta(minutes=INCA_MAX_CACHE_AGE)
        assert coord._last_good_data is None
        assert coord._cancel_reset_listener is None
        assert INCA_RESET_DEADLINE == 90
        assert coord.reset_deadline_minutes == INCA_RESET_DEADLINE
        assert not hasattr(coord, "station_id")

    async def test_fetches_inca_for_coordinates_since_local_midnight(self):
        coord = _make_coordinator()
        now_utc = datetime(2026, 12, 7, 10, 20, tzinfo=timezone.utc)
        last_ts = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)
        coord._api.get_precipitation_today_location = AsyncMock(
            return_value={"has_rr": True, "total": 4.2, "last_valid_ts": last_ts}
        )

        with patch("homeassistant.util.dt.utcnow", return_value=now_utc):
            result = await coord._async_update_data()

        # Ein Abruf für beide Tage: Er reicht bis zur Mitternacht des Vortags zurück.
        coord._api.get_precipitation_today_location.assert_awaited_once_with(
            LAT, LON, DAY_START_LOCAL, now_utc, previous_start=PREV_START_LOCAL
        )
        assert _daily(result) == {
            "value": 4.2,
            "day_start": DAY_START_LOCAL,
            "available": True,
            "last_valid_ts": last_ts,
        }

    async def test_zero_shortly_after_midnight_is_available(self):
        """00:20 lokal nach abgeschlossener Mitternachtsstunde, noch keine Stunde
        des neuen Tages veröffentlicht → 0,0 und verfügbar (Frische aus 00:00-Stunde)."""
        coord = _make_coordinator()
        now_utc = datetime(2026, 12, 6, 23, 20, tzinfo=timezone.utc)
        coord._api.get_precipitation_today_location = AsyncMock(
            return_value={
                "has_rr": True,
                "total": 0.0,
                "last_valid_ts": None,
                "previous_total": 2.5,
                "previous_last_valid_ts": DAY_START_UTC,
                "previous_complete": True,
            }
        )

        with patch("homeassistant.util.dt.utcnow", return_value=now_utc):
            result = await coord._async_update_data()

        assert result["available"] is True
        assert result["value"] == 0.0
        assert result["day_start"] == DAY_START_LOCAL
        assert result["last_valid_ts"] == DAY_START_UTC

    async def test_nothing_published_three_hours_after_midnight_is_unavailable(self):
        coord = _make_coordinator()
        now_utc = datetime(2026, 12, 7, 2, 10, tzinfo=timezone.utc)  # 03:10 lokal
        coord._api.get_precipitation_today_location = AsyncMock(
            return_value={"has_rr": True, "total": 0.0, "last_valid_ts": None}
        )

        with patch("homeassistant.util.dt.utcnow", return_value=now_utc):
            result = await coord._async_update_data()

        assert result["available"] is False
        assert result["value"] is None

    @pytest.mark.parametrize(
        ("age_min", "available"),
        [(100, True), (180, True), (181, False)],
    )
    async def test_freshness_of_last_published_hour(self, age_min, available):
        """Bis 180 min nach dem letzten Stundenwert gilt die Summe, danach nicht mehr."""
        coord = _make_coordinator()
        now_utc = datetime(2026, 12, 7, 13, 0, tzinfo=timezone.utc)
        coord._api.get_precipitation_today_location = AsyncMock(
            return_value={
                "has_rr": True,
                "total": 2.0,
                "last_valid_ts": now_utc - timedelta(minutes=age_min),
            }
        )

        with patch("homeassistant.util.dt.utcnow", return_value=now_utc):
            result = await coord._async_update_data()

        assert result["available"] is available
        assert result["value"] == (2.0 if available else None)

    async def test_api_error_without_cache_raises_with_own_translation_key(self):
        coord = _make_coordinator()
        coord._api.get_precipitation_today_location = AsyncMock(
            side_effect=GeoSphereApiError("down")
        )

        with patch(
            "homeassistant.util.dt.utcnow",
            return_value=datetime(2026, 12, 7, 10, 20, tzinfo=timezone.utc),
        ):
            with pytest.raises(_UpdateFailed) as exc_info:
                await coord._async_update_data()

        assert exc_info.value.translation_key == "precipitation_location_api_error"

    async def test_api_error_serves_cache_of_same_day(self):
        coord = _make_coordinator()
        now_utc = datetime(2026, 12, 7, 10, 20, tzinfo=timezone.utc)
        cached = {
            "value": 1.5,
            "day_start": DAY_START_LOCAL,
            "available": True,
            "last_valid_ts": datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc),
        }
        coord._last_good_data = cached
        coord._api.get_precipitation_today_location = AsyncMock(
            side_effect=GeoSphereApiError("down")
        )

        with patch("homeassistant.util.dt.utcnow", return_value=now_utc):
            assert await coord._async_update_data() == cached

    async def test_api_error_serves_cache_of_previous_day_until_deadline(self):
        """Der Vortages-Cache ist nach Mitternacht die gehaltene Vortagssumme
        (#101): innerhalb der Frist (01:30) wird er ausgeliefert, danach nicht."""
        coord = _make_coordinator()
        cached = {
            "value": 9.9,
            "day_start": PREV_START_LOCAL,
            "available": True,
            "last_valid_ts": datetime(2026, 12, 6, 22, 0, tzinfo=timezone.utc),
        }
        coord._last_good_data = cached
        coord._api.get_precipitation_today_location = AsyncMock(
            side_effect=GeoSphereApiError("down")
        )

        with patch(
            "homeassistant.util.dt.utcnow",
            return_value=datetime(2026, 12, 6, 23, 20, tzinfo=timezone.utc),  # 00:20
        ):
            assert await coord._async_update_data() == cached

        with patch(
            "homeassistant.util.dt.utcnow",
            return_value=datetime(2026, 12, 7, 0, 30, tzinfo=timezone.utc),  # 01:30
        ):
            with pytest.raises(_UpdateFailed):
                await coord._async_update_data()

    async def test_holds_previous_day_until_hour_ending_at_midnight_is_published(self):
        """00:20: Die Stunde 23–24 fehlt noch → Vortagssumme mit altem day_start,
        nicht 0,0 für den neuen Tag."""
        coord = _make_coordinator()
        prev_ts = datetime(2026, 12, 6, 22, 0, tzinfo=timezone.utc)  # Stunde 22–23
        coord._last_good_data = {
            "value": 9.9, "day_start": PREV_START_LOCAL, "available": True,
            "last_valid_ts": prev_ts,
        }
        coord._api.get_precipitation_today_location = AsyncMock(
            return_value={
                "has_rr": True, "total": 0.0, "last_valid_ts": None,
                "previous_total": 9.9, "previous_last_valid_ts": prev_ts,
                "previous_complete": False,
            }
        )

        with patch(
            "homeassistant.util.dt.utcnow",
            return_value=datetime(2026, 12, 6, 23, 20, tzinfo=timezone.utc),
        ):
            result = await coord._async_update_data()

        assert _daily(result) == {
            "value": 9.9, "day_start": PREV_START_LOCAL, "available": True,
            "last_valid_ts": prev_ts,
        }

    async def test_last_hour_is_reported_before_the_switch(self):
        """00:45: Die Stunde 23–24 (1,2 mm) ist da. Erst wird die vollständige
        Vortagssumme gemeldet, beim nächsten Abruf der neue Tag (0,0)."""
        coord = _make_coordinator()
        coord._last_good_data = {
            "value": 9.9, "day_start": PREV_START_LOCAL, "available": True,
            "last_valid_ts": datetime(2026, 12, 6, 22, 0, tzinfo=timezone.utc),
        }
        coord._api.get_precipitation_today_location = AsyncMock(
            return_value={
                "has_rr": True, "total": 0.0, "last_valid_ts": None,
                "previous_total": 11.1, "previous_last_valid_ts": DAY_START_UTC,
                "previous_complete": True,
            }
        )

        with patch(
            "homeassistant.util.dt.utcnow",
            return_value=datetime(2026, 12, 6, 23, 45, tzinfo=timezone.utc),
        ):
            first = await coord._async_update_data()
        with patch(
            "homeassistant.util.dt.utcnow",
            return_value=datetime(2026, 12, 7, 0, 0, tzinfo=timezone.utc),  # 01:00
        ):
            second = await coord._async_update_data()

        assert first["value"] == 11.1
        assert first["day_start"] == PREV_START_LOCAL
        assert second["value"] == 0.0
        assert second["day_start"] == DAY_START_LOCAL
        assert second["available"] is True

    async def test_deadline_switches_without_hour_ending_at_midnight(self):
        """01:30 ohne die Stunde 23–24 → trotzdem neuer Tag."""
        coord = _make_coordinator()
        prev_ts = datetime(2026, 12, 6, 22, 0, tzinfo=timezone.utc)
        reading = {
            "has_rr": True, "total": 0.0, "last_valid_ts": None,
            "previous_total": 9.9, "previous_last_valid_ts": prev_ts,
            "previous_complete": False,
        }
        coord._api.get_precipitation_today_location = AsyncMock(return_value=reading)

        with patch(
            "homeassistant.util.dt.utcnow",
            return_value=datetime(2026, 12, 7, 0, 29, tzinfo=timezone.utc),  # 01:29
        ):
            held = await coord._async_update_data()
        with patch(
            "homeassistant.util.dt.utcnow",
            return_value=datetime(2026, 12, 7, 0, 30, tzinfo=timezone.utc),  # 01:30
        ):
            result = await coord._async_update_data()

        assert held["day_start"] == PREV_START_LOCAL
        assert result["day_start"] == DAY_START_LOCAL
        assert result["value"] == 0.0

    async def test_request_crossing_midnight_holds_old_day(self):
        coord = _make_coordinator()
        last_ts = datetime(2026, 12, 6, 22, 0, tzinfo=timezone.utc)
        coord._api.get_precipitation_today_location = AsyncMock(
            return_value={"has_rr": True, "total": 9.9, "last_valid_ts": last_ts}
        )
        before = datetime(2026, 12, 6, 22, 59, 59, tzinfo=timezone.utc)
        after = datetime(2026, 12, 6, 23, 0, 2, tzinfo=timezone.utc)

        with patch("homeassistant.util.dt.utcnow", side_effect=[before, after]):
            result = await coord._async_update_data()

        assert result["value"] == 9.9
        assert result["day_start"] == PREV_START_LOCAL

    async def test_stale_previous_day_stays_unavailable_after_midnight(self):
        """00:10 lokal, letzter gültiger INCA-Wert von 20:00 des Vortags (4 h 10 min alt):
        Der Tageswechsel darf den ausgefallenen Feed nicht wieder als 0,0 mm verfügbar melden."""
        coord = _make_coordinator()
        prev_ts = datetime(2026, 12, 6, 19, 0, tzinfo=timezone.utc)  # 20:00 MEZ
        now_utc = datetime(2026, 12, 6, 23, 10, tzinfo=timezone.utc)  # 00:10 MEZ
        coord._api.get_precipitation_today_location = AsyncMock(
            return_value={
                "has_rr": True,
                "total": 0.0,
                "last_valid_ts": None,
                "previous_total": 3.0,
                "previous_last_valid_ts": prev_ts,
                "previous_complete": False,
            }
        )

        with patch("homeassistant.util.dt.utcnow", return_value=now_utc):
            result = await coord._async_update_data()

        assert _daily(result) == {
            "value": None,
            "day_start": DAY_START_LOCAL,
            "available": False,
            "last_valid_ts": prev_ts,
        }

    async def test_previous_day_timestamp_governs_freshness_and_cache_after_deadline(self):
        """Nach der Frist (01:30) zählt für die 3-h-Grenze weiter der letzte
        Messzeitpunkt des Vortags (23:00 MEZ → Ablauf ab 02:01, nicht erst 03:01)."""
        coord = _make_coordinator()
        prev_ts = datetime(2026, 12, 6, 22, 0, tzinfo=timezone.utc)  # 23:00 MEZ
        reading = {
            "has_rr": True,
            "total": 0.0,
            "last_valid_ts": None,
            "previous_total": 9.9,
            "previous_last_valid_ts": prev_ts,
            "previous_complete": False,
        }
        coord._api.get_precipitation_today_location = AsyncMock(return_value=reading)

        # 01:30 MEZ: 150 min seit 23:00 MEZ → noch frisch
        with patch(
            "homeassistant.util.dt.utcnow",
            return_value=datetime(2026, 12, 7, 0, 30, tzinfo=timezone.utc),
        ):
            fresh = await coord._async_update_data()
        assert _daily(fresh) == {
            "value": 0.0,
            "day_start": DAY_START_LOCAL,
            "available": True,
            "last_valid_ts": prev_ts,
        }

        # 02:01 MEZ: 181 min seit 23:00 MEZ → auch bei API-Ausfall kein Cache mehr
        coord._api.get_precipitation_today_location = AsyncMock(
            side_effect=GeoSphereApiError("down")
        )
        with patch(
            "homeassistant.util.dt.utcnow",
            return_value=datetime(2026, 12, 7, 1, 1, tzinfo=timezone.utc),
        ):
            with pytest.raises(_UpdateFailed):
                await coord._async_update_data()

        # Und bei erfolgreicher API-Antwort ohne neue Stunde: unavailable
        coord._api.get_precipitation_today_location = AsyncMock(return_value=reading)
        with patch(
            "homeassistant.util.dt.utcnow",
            return_value=datetime(2026, 12, 7, 1, 1, tzinfo=timezone.utc),
        ):
            stale = await coord._async_update_data()
        assert stale["available"] is False
        assert stale["value"] is None
        assert stale["last_valid_ts"] == prev_ts

    async def test_request_crossing_midnight_with_stale_data_is_unavailable(self):
        """Request kreuzt Mitternacht, letzter Wert war schon 4 h alt → unavailable."""
        coord = _make_coordinator()
        stale_ts = datetime(2026, 12, 6, 19, 0, tzinfo=timezone.utc)  # 20:00 MEZ
        coord._api.get_precipitation_today_location = AsyncMock(
            return_value={"has_rr": True, "total": 9.9, "last_valid_ts": stale_ts}
        )
        before = datetime(2026, 12, 6, 22, 59, 59, tzinfo=timezone.utc)
        after = datetime(2026, 12, 6, 23, 0, 2, tzinfo=timezone.utc)

        with patch("homeassistant.util.dt.utcnow", side_effect=[before, after]):
            result = await coord._async_update_data()

        assert result["available"] is False
        assert result["value"] is None
        assert result["day_start"] == DAY_START_LOCAL
        assert result["last_valid_ts"] == stale_ts

    async def test_long_outage_over_24h_stays_unavailable_after_midnight(self):
        """Ausfall > 24 h (letzter Wert 05.12. 23:00 → in beiden Tagesfenstern kein
        gültiger Zeitstempel): am 06.12. 23:50 und 07.12. 00:10 durchgehend unavailable."""
        coord = _make_coordinator()
        empty_reading = {
            "has_rr": True,
            "total": 0.0,
            "last_valid_ts": None,
            "previous_total": None,
            "previous_last_valid_ts": None,
            "previous_complete": False,
        }
        coord._api.get_precipitation_today_location = AsyncMock(return_value=empty_reading)

        with patch(
            "homeassistant.util.dt.utcnow",
            return_value=datetime(2026, 12, 6, 22, 50, tzinfo=timezone.utc),  # 23:50 MEZ
        ):
            before_midnight = await coord._async_update_data()
        with patch(
            "homeassistant.util.dt.utcnow",
            return_value=datetime(2026, 12, 6, 23, 10, tzinfo=timezone.utc),  # 00:10 MEZ
        ):
            after_midnight = await coord._async_update_data()

        assert before_midnight["available"] is False
        assert before_midnight["value"] is None
        assert _daily(after_midnight) == {
            "value": None,
            "day_start": DAY_START_LOCAL,
            "available": False,
            "last_valid_ts": None,
        }

    async def test_request_crossing_midnight_preserves_previous_last_valid_ts(self):
        """Mitternachtsrequest ohne heutigen Messwert behält einen nur in
        previous_last_valid_ts vorhandenen Zeitstempel für die Frischeprüfung."""
        coord = _make_coordinator()
        two_days_ago_ts = datetime(2026, 12, 5, 22, 0, tzinfo=timezone.utc)
        coord._api.get_precipitation_today_location = AsyncMock(
            return_value={
                "has_rr": True,
                "total": 0.0,
                "last_valid_ts": None,
                "previous_total": 1.2,
                "previous_last_valid_ts": two_days_ago_ts,
                "previous_complete": False,
            }
        )
        before = datetime(2026, 12, 6, 22, 59, 59, tzinfo=timezone.utc)
        after = datetime(2026, 12, 6, 23, 0, 2, tzinfo=timezone.utc)

        with patch("homeassistant.util.dt.utcnow", side_effect=[before, after]):
            result = await coord._async_update_data()

        assert _daily(result) == {
            "value": None,
            "day_start": DAY_START_LOCAL,
            "available": False,
            "last_valid_ts": two_days_ago_ts,
        }

    async def test_missing_rr_is_unavailable_and_logged_once_for_location(self):
        coord = _make_coordinator()
        coord._api.get_precipitation_today_location = AsyncMock(
            return_value={"has_rr": False, "total": None, "last_valid_ts": None}
        )

        with (
            patch(
                "homeassistant.util.dt.utcnow",
                return_value=datetime(2026, 12, 7, 10, 20, tzinfo=timezone.utc),
            ),
            patch(
                "custom_components.geosphere_austria_plus.coordinator._LOGGER"
            ) as mock_logger,
        ):
            first = await coord._async_update_data()
            await coord._async_update_data()

        assert first["available"] is False
        assert first["value"] is None
        mock_logger.info.assert_called_once()
        message, *args = mock_logger.info.call_args.args
        assert "INCA" in message
        assert args == [LAT, LON, "tp"]


# ---------------------------------------------------------------------------
# Sensor
# ---------------------------------------------------------------------------

def _sensor_coordinator(data=None):
    coord = MagicMock()
    coord.data = data
    coord.last_update_success = True
    coord.reset_deadline_minutes = INCA_RESET_DEADLINE
    return coord


class TestPrecipitationLocationSensor:
    def test_metadata_differs_from_station_sensor_only_in_identity(self):
        from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass

        sensor = GeoSpherePrecipitationLocationSensor(_sensor_coordinator(), ENTRY_ID, "Wien")
        station = GeoSpherePrecipitationTodaySensor(_sensor_coordinator(), ENTRY_ID, "Wien")

        assert sensor.unique_id == f"geosphere_plus_{ENTRY_ID}_precipitation_today_location"
        assert sensor.unique_id != station.unique_id
        assert sensor._attr_translation_key == "precipitation_today_location"
        assert sensor._attr_device_class == SensorDeviceClass.PRECIPITATION
        assert sensor._attr_native_unit_of_measurement == "mm"
        assert sensor._attr_state_class == SensorStateClass.TOTAL
        assert sensor._attr_device_info["identifiers"] == {(DOMAIN, ENTRY_ID)}

    def test_value_and_last_reset(self):
        sensor = GeoSpherePrecipitationLocationSensor(
            _sensor_coordinator({
                "value": 3.7,
                "day_start": DAY_START_LOCAL,
                "available": True,
                "last_valid_ts": datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc),
            }),
            ENTRY_ID,
            "Wien",
        )

        with patch(
            "homeassistant.util.dt.utcnow",
            return_value=datetime(2026, 12, 7, 10, 20, tzinfo=timezone.utc),
        ):
            assert sensor.available is True
            assert sensor.native_value == 3.7
            assert sensor.last_reset == DAY_START_LOCAL

    def test_previous_day_total_is_held_after_midnight_until_deadline(self):
        """Die Vortagssumme bleibt bis zur INCA-Frist (01:30) stehen (#101)."""
        sensor = GeoSpherePrecipitationLocationSensor(
            _sensor_coordinator({
                "value": 12.0,
                "day_start": PREV_START_LOCAL,
                "available": True,
                "last_valid_ts": datetime(2026, 12, 6, 22, 0, tzinfo=timezone.utc),
            }),
            ENTRY_ID,
            "Wien",
        )

        for held_at in (
            datetime(2026, 12, 6, 23, 0, 1, tzinfo=timezone.utc),    # 00:00:01
            datetime(2026, 12, 7, 0, 29, 59, tzinfo=timezone.utc),   # 01:29:59
        ):
            with patch("homeassistant.util.dt.utcnow", return_value=held_at):
                assert sensor.native_value == 12.0
                assert sensor.last_reset == PREV_START_LOCAL

        with patch(
            "homeassistant.util.dt.utcnow",
            return_value=datetime(2026, 12, 7, 0, 30, tzinfo=timezone.utc),  # 01:30
        ):
            assert sensor.native_value is None
            assert sensor.last_reset is None

    @staticmethod
    def _platform_setup(coordinators):
        hass = MagicMock()
        entry = MagicMock()
        entry.runtime_data = GeoSphereRuntimeData(**coordinators)
        entry.entry_id = ENTRY_ID
        entry.options = {}
        entry.data = {CONF_NAME: "Wien"}
        return hass, entry

    async def test_platform_creates_sensor_when_coordinator_present(self):
        coordinators = {DATA_PRECIPITATION_LOCATION: _sensor_coordinator()}
        hass, entry = self._platform_setup(coordinators)
        add_entities = MagicMock()

        await async_setup_entry(hass, entry, add_entities)

        entities = add_entities.call_args.args[0]
        assert [type(e) for e in entities] == [
            GeoSpherePrecipitationLocationSensor,
            GeoSpherePrecipitationLocationTotalSensor,
        ]
        assert entry.runtime_data.active_unique_ids == {
            f"geosphere_plus_{ENTRY_ID}_precipitation_today_location",
            f"geosphere_plus_{ENTRY_ID}_precipitation_total_location",
        }

    async def test_platform_creates_no_sensor_without_coordinator(self):
        hass, entry = self._platform_setup({})
        add_entities = MagicMock()

        await async_setup_entry(hass, entry, add_entities)

        assert add_entities.call_args.args[0] == []


# ---------------------------------------------------------------------------
# Config- und Options-Flow
# ---------------------------------------------------------------------------

_USER_INPUT = {
    CONF_NAME: "Zuhause",
    CONF_LATITUDE: LAT,
    CONF_LONGITUDE: LON,
    CONF_STATION_ID: "",
    CONF_FORECAST_MODELS: ["nwp-v2-1h-1km"],
}


class _FakeOptionsFlow:
    _stations: list[dict] = []

    def __init__(self, options=None, data=None):
        self.hass = MagicMock()
        self.config_entry = MagicMock()
        self.config_entry.title = "Zuhause"
        self.config_entry.options = options or {}
        self.config_entry.data = data or {}
        self.schema_kwargs: dict = {}

    def async_create_entry(self, title, data):
        return {"type": "create_entry", "data": data}

    def async_show_form(self, step_id, data_schema=None, errors=None):
        return {"type": "form", "step_id": step_id}

    def _build_schema(self, *args, **kwargs):
        self.schema_kwargs = kwargs
        return MagicMock()


class TestParseUserInput:
    def test_first_setup_stores_no_choice(self):
        """Ohne Feld im Formular bleibt der Schlüssel weg → stationsabhängiger Standard."""
        assert CONF_ENABLE_PRECIPITATION_LOCATION not in _parse_user_input(_USER_INPUT, "x")

    @pytest.mark.parametrize("value", [True, False])
    def test_reconfigure_stores_choice(self, value):
        data = _parse_user_input(
            {**_USER_INPUT, CONF_ENABLE_PRECIPITATION_LOCATION: value}, "x"
        )
        assert data[CONF_ENABLE_PRECIPITATION_LOCATION] is value


class TestOptionsFlow:
    @pytest.mark.parametrize(
        ("extra_input", "expected"),
        [
            ({}, True),                                               # keine Station
            ({CONF_STATION_ID: "11035"}, False),                      # Station
            ({CONF_STATION_ID: "11035", CONF_ENABLE_PRECIPITATION_LOCATION: True}, True),
            ({CONF_ENABLE_PRECIPITATION_LOCATION: False}, False),
        ],
    )
    async def test_submit_stores_effective_value(self, extra_input, expected):
        with patch.object(GeoSphereApi, "get_precipitation_today_location"):
            result = await GeoSphereOptionsFlowHandler.async_step_init(
                _FakeOptionsFlow(), {**_USER_INPUT, **extra_input}
            )
        assert result["data"][CONF_ENABLE_PRECIPITATION_LOCATION] is expected

    @pytest.mark.parametrize(
        ("options", "data", "expected"),
        [
            ({}, {}, True),                                            # keine Station
            ({}, {CONF_STATION_ID: "11035"}, False),                   # Station aus data
            ({CONF_STATION_ID: "11035"}, {}, False),                   # Station aus options
            ({}, {CONF_STATION_ID: "11035", CONF_ENABLE_PRECIPITATION_LOCATION: True}, True),
            (
                {CONF_ENABLE_PRECIPITATION_LOCATION: False},
                {CONF_ENABLE_PRECIPITATION_LOCATION: True},
                False,                                                 # options vor data
            ),
        ],
    )
    async def test_form_shows_effective_value(self, options, data, expected):
        fake = _FakeOptionsFlow(options=options, data=data)

        await GeoSphereOptionsFlowHandler.async_step_init(fake, None)

        assert fake.schema_kwargs["enable_precipitation_location"] is expected


def _schema_keys(build):
    """Schlüssel eines Schemas einsammeln (voluptuous ist in den Tests gemockt)."""
    fake_vol = MagicMock()
    fake_vol.Required.side_effect = lambda key, **_kw: key
    fake_vol.Optional.side_effect = lambda key, **_kw: key
    fake_vol.Schema.side_effect = lambda mapping: mapping
    with patch.object(config_flow, "vol", fake_vol):
        return list(build())


def _real_flow():
    flow = GeoSphereAustriaPlusConfigFlow()
    flow.hass.config.location_name = "Zuhause"
    flow.hass.config.latitude = LAT
    flow.hass.config.longitude = LON
    flow._stations = []
    return flow


class TestSchemas:
    def test_first_setup_has_no_switch(self):
        flow = _real_flow()
        assert CONF_ENABLE_PRECIPITATION_LOCATION not in _schema_keys(flow._build_schema)

    @pytest.mark.parametrize(
        ("data", "expected_default"),
        [({}, True), ({CONF_STATION_ID: "11035"}, False)],
    )
    def test_reconfigure_has_switch_with_station_dependent_default(self, data, expected_default):
        flow = _real_flow()
        entry = MagicMock()
        entry.title = "Zuhause"
        entry.data = {CONF_LATITUDE: LAT, CONF_LONGITUDE: LON, **data}
        entry.options = {}
        captured = {}

        def _optional(key, **kwargs):
            captured[key] = kwargs.get("default")
            return key

        fake_vol = MagicMock()
        fake_vol.Required.side_effect = lambda key, **_kw: key
        fake_vol.Optional.side_effect = _optional
        fake_vol.Schema.side_effect = lambda mapping: mapping
        with patch.object(config_flow, "vol", fake_vol):
            keys = list(flow._build_schema_with_defaults(entry))

        assert CONF_ENABLE_PRECIPITATION_LOCATION in keys
        assert captured[CONF_ENABLE_PRECIPITATION_LOCATION] is expected_default

    def test_options_schema_has_switch(self):
        handler = GeoSphereOptionsFlowHandler()
        handler._stations = []
        keys = _schema_keys(
            lambda: handler._build_schema(
                "Zuhause", LAT, LON, "", [], enable_precipitation_location=True
            )
        )
        assert CONF_ENABLE_PRECIPITATION_LOCATION in keys
