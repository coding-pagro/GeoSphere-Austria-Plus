"""Istwerte an den Koordinaten aus der INCA-Analyse (#113): API, Koordinator, Sensor."""
from __future__ import annotations

import asyncio
import logging
import math
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import aiohttp
import pytest
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator as _BaseCoordinator
from homeassistant.helpers.update_coordinator import UpdateFailed as _UpdateFailed

from custom_components.geosphere_austria_plus.api import (
    GeoSphereApi,
    GeoSphereApiError,
    GeoSphereOutOfDomainError,
)
from custom_components.geosphere_austria_plus.const import (
    INCA_MAX_CACHE_AGE,
    INCA_UPDATE_INTERVAL,
)
from custom_components.geosphere_austria_plus.coordinator import (
    GeoSphereLocationCurrentCoordinator,
)
from custom_components.geosphere_austria_plus.sensor import SENSORS, TawesSensor

LAT, LON = 48.2486, 16.3564
NOW = datetime(2026, 12, 19, 12, 6, 37, tzinfo=timezone.utc)
H9, H10, H11 = (datetime(2026, 12, 19, h, tzinfo=timezone.utc) for h in (9, 10, 11))
EMPTY = {"analysis_time": None, "record": {}}


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

def _payload(timestamps=None, **overrides):
    """Antwort wie von der API am 2026-12-19; `overrides` ersetzt ganze Reihen."""
    series = {
        "2t": [10.2, 10.4, 11.04],
        "2r": [72.64, 73.24, 71.09],
        "2d": [5.5, 5.9, 6.0],
        "10u": [1.0, 1.5, 3.0],
        "10v": [3.9, 4.3, 4.0],
        "msl": [100320.0, 100280.0, 100234.0],
        "ssrd": [34.0, 47.0, 77.4],
    }
    series.update({("10" + k[-1] if k in ("u", "v") else k): v for k, v in overrides.items()})
    return {
        "timestamps": timestamps if timestamps is not None else [
            "2026-12-19T09:00+00:00", "2026-12-19T10:00+00:00", "2026-12-19T11:00+00:00",
        ],
        "features": [{"properties": {"parameters": {
            key: {"data": values} for key, values in series.items()
        }}}],
    }


def _single(**values):
    """Antwort mit einer einzigen Stunde; Schlüssel u/v stehen für 10u/10v."""
    row = {"2t": 10.0, "2r": 70.0, "2d": 5.0, "u": 3.0, "v": 4.0, "msl": 100000.0, "ssrd": 10.0}
    row.update(values)
    return _payload(["2026-12-19T11:00+00:00"], **{k: [v] for k, v in row.items()})


def _session(payload, status=200):
    resp = AsyncMock()
    resp.status = status
    resp.json = AsyncMock(return_value=payload)
    resp.raise_for_status = MagicMock()
    resp.__aenter__ = AsyncMock(return_value=resp)
    resp.__aexit__ = AsyncMock(return_value=False)
    session = MagicMock()
    session.get = MagicMock(return_value=resp)
    return session


async def _fetch(payload, now=NOW, status=200):
    return await GeoSphereApi(_session(payload, status)).get_current_location(LAT, LON, now)


async def _record(**values):
    return (await _fetch(_single(**values)))["record"]


class TestRequest:
    @pytest.mark.parametrize("now", [NOW, NOW.astimezone(timezone(timedelta(hours=1)))])
    async def test_url(self, now):
        session = _session(_payload())
        await GeoSphereApi(session).get_current_location(LAT, LON, now)
        url = urlsplit(session.get.call_args.args[0])
        assert url.path.endswith("/timeseries/historical/inca-v2-1h-1km")
        assert parse_qs(url.query) == {
            "parameters": ["2t,2r,2d,10u,10v,msl,ssrd"],
            "lat_lon": [f"{LAT},{LON}"],
            "start": ["2026-12-19T08:06:37Z"],
            "end": ["2026-12-19T12:06:37Z"],
            "output_format": ["geojson"],
        }

    async def test_outside_domain(self):
        with pytest.raises(GeoSphereOutOfDomainError):
            await _fetch(
                {"detail": "Requested point 52.0,10.0 is outside of dataset bounds!"}, status=400
            )

    @pytest.mark.parametrize("body", [{"detail": "Invalid parameter"}, {}, ["x"]])
    async def test_other_400(self, body):
        with pytest.raises(GeoSphereApiError) as exc:
            await _fetch(body, status=400)
        assert type(exc.value) is GeoSphereApiError

    @pytest.mark.parametrize("error", [asyncio.TimeoutError(), aiohttp.ClientError("down")])
    async def test_transport_error(self, error):
        session = MagicMock()
        session.get = MagicMock(side_effect=error)
        with pytest.raises(GeoSphereApiError):
            await GeoSphereApi(session).get_current_location(LAT, LON, NOW)

    @pytest.mark.parametrize("payload", [
        [],
        {},
        {"timestamps": []},
        {"timestamps": [], "features": None},
        {"timestamps": None, "features": []},
        {"timestamps": "2026-12-19T11:00+00:00", "features": []},
        {"timestamps": ["2026-12-19T11:00+00:00"]},
        {"timestamps": ["2026-12-19T11:00+00:00"], "features": []},
        {"timestamps": ["2026-12-19T11:00+00:00"], "features": [None]},
        {"timestamps": ["2026-12-19T11:00+00:00"],
         "features": [{"properties": {"parameters": {"2r": {"data": [70.0]}}}}]},
        {"timestamps": ["2026-12-19T11:00+00:00"],
         "features": [{"properties": {"parameters": {"2t": {"data": None}}}}]},
    ])
    async def test_malformed_answer_is_an_error_not_an_empty_window(self, payload):
        with pytest.raises(GeoSphereApiError):
            await _fetch(payload)


class TestHourSelection:
    async def test_newest_hour(self):
        assert await _fetch(_payload()) == {
            "analysis_time": H11,
            "record": {
                "TL": 11.0, "RF": 71, "TP": 6.0, "FF": 5.0, "DD": 217,
                "PRED": 1002.3, "GLOW": 77,
            },
        }

    @pytest.mark.parametrize("missing", [None, float("nan"), float("inf"), True, "11"])
    async def test_invalid_temperature_falls_back_to_the_whole_previous_hour(self, missing):
        result = await _fetch(_payload(**{"2t": [10.2, 10.4, missing]}))
        assert result["analysis_time"] == H10
        assert result["record"]["TL"] == 10.4
        assert result["record"]["RF"] == 73
        assert result["record"]["GLOW"] == 47

    async def test_short_temperature_series(self):
        assert (await _fetch(_payload(**{"2t": [10.2]})))["analysis_time"] == H9

    async def test_order_of_timestamps_does_not_matter(self):
        result = await _fetch(_payload([
            "2026-12-19T11:00+00:00", "2026-12-19T09:00+00:00", "2026-12-19T10:00+00:00",
        ]))
        assert result["analysis_time"] == H11
        assert result["record"]["TL"] == 10.2

    @pytest.mark.parametrize("payload", [
        {"timestamps": [], "features": []},
        _payload([], **{k: [] for k in ("2t", "2r", "2d", "u", "v", "msl", "ssrd")}),
        _payload(**{"2t": [None, None, None]}),
    ])
    async def test_no_data(self, payload):
        assert await _fetch(payload) == EMPTY

    async def test_window_bounds_are_inclusive(self):
        hour = _single()
        assert (await _fetch(hour, H11))["analysis_time"] == H11
        assert (await _fetch(hour, H11 + timedelta(hours=4)))["analysis_time"] == H11
        assert await _fetch(hour, H11 - timedelta(seconds=1)) == EMPTY
        assert await _fetch(hour, H11 + timedelta(hours=4, seconds=1)) == EMPTY

    @pytest.mark.parametrize("bad", ["kaputt", None, 5, "0001-01-01T00:00:00+01:00"])
    async def test_unreadable_timestamp_is_skipped(self, bad):
        result = await _fetch(_payload(
            ["2026-12-19T09:00+00:00", "2026-12-19T10:00+00:00", bad]
        ))
        assert result["analysis_time"] == H10

    async def test_only_unreadable_timestamps_are_an_error(self):
        """Ein geändertes Zeitformat ist kein leeres Fenster."""
        with pytest.raises(GeoSphereApiError):
            await _fetch(_payload(["kaputt", None, 5]))

    @pytest.mark.parametrize("stamp", [
        "2026-12-19T11:00", "2026-12-19T11:00:00Z", "2026-12-19T12:00+01:00",
    ])
    async def test_timestamp_is_normalised_to_utc(self, stamp):
        payload = _single()
        payload["timestamps"] = [stamp]
        result = await _fetch(payload)
        assert result["analysis_time"] == H11
        assert result["analysis_time"].utcoffset() == timedelta(0)


class TestConversion:
    @pytest.mark.parametrize(("raw", "expected"), [
        (0.0, 0), (-0.3, None), (99.6, 100), (100.4, 100), (105.0, 100), (105.4, None),
        (71.6, 72), (None, None),
    ])
    async def test_humidity(self, raw, expected):
        assert (await _record(**{"2r": raw}))["RF"] == expected

    @pytest.mark.parametrize(("raw", "expected"), [
        (-5.0, 0), (-5.4, None), (-0.2, 0), (0.0, 0), (0.6, 1), (850.4, 850), (None, None),
    ])
    async def test_radiation(self, raw, expected):
        assert (await _record(ssrd=raw))["GLOW"] == expected

    async def test_pressure_and_temperatures(self):
        record = await _record(**{"2t": -0.04, "2d": -3.26, "msl": 101325.0})
        assert (record["TL"], record["TP"], record["PRED"]) == (0.0, -3.3, 1013.2)
        assert math.copysign(1.0, record["TL"]) == 1.0  # 0.0, nicht -0.0

    @pytest.mark.parametrize(("u", "v", "speed", "direction"), [
        (0.0, 0.0, 0.0, None),            # Windstille
        (0.0, 5.0, 5.0, 180),             # nur eine Komponente ist 0
        (5.0, 0.0, 5.0, 270),
        (0.0, -0.01, 0.0, 0),             # schwach, aber keine Windstille
        (0.0349, -5.0, 5.0, 0),           # 359,6° wird 0, nicht 360
        (None, 4.0, None, None),
        (3.0, None, None, None),
        (None, None, None, None),
    ])
    async def test_wind(self, u, v, speed, direction):
        record = await _record(u=u, v=v)
        assert (record["FF"], record["DD"]) == (speed, direction)

    async def test_null_affects_only_its_own_value(self):
        record = await _record(msl=None)
        assert record["PRED"] is None
        assert record["TL"] == 10.0

    @pytest.mark.parametrize("broken", [None, {}, {"data": None}, {"data": []}])
    async def test_missing_parameter_stays_in_the_record_as_none(self, broken):
        payload = _single()
        payload["features"][0]["properties"]["parameters"]["2r"] = broken
        record = (await _fetch(payload))["record"]
        assert set(record) == {"TL", "RF", "TP", "FF", "DD", "PRED", "GLOW"}
        assert record["RF"] is None

    @pytest.mark.parametrize("value", [1e200, 10**400])
    async def test_overflow_is_an_api_error(self, value):
        with pytest.raises(GeoSphereApiError):
            await _fetch(_single(u=value))

    async def test_infinite_speed_is_none(self):
        """Beide Quadrate sind endlich, erst ihre Summe läuft über."""
        assert (await _record(u=1e154, v=1e154))["FF"] is None


# ---------------------------------------------------------------------------
# Koordinator
# ---------------------------------------------------------------------------

RECORD = {"TL": 11.0, "RF": 71, "TP": 6.0, "FF": 5.0, "DD": 217, "PRED": 1002.3, "GLOW": None}
LIMIT = timedelta(minutes=INCA_MAX_CACHE_AGE)


def _make_coordinator():
    """Koordinator ohne __init__: analysis_time und Warn-Flag sind Klassenattribute."""
    coord = GeoSphereLocationCurrentCoordinator.__new__(GeoSphereLocationCurrentCoordinator)
    _BaseCoordinator.__init__(coord, hass=MagicMock())
    coord._last_good_data = None
    coord._retry_init(INCA_MAX_CACHE_AGE)
    coord._api = MagicMock()
    coord.lat, coord.lon = LAT, LON
    return coord


def _reading(analysis_time, record=None):
    return {"analysis_time": analysis_time, "record": RECORD if record is None else record}


async def _run(coord, result, now=NOW):
    """Ein Abruf mit diesem API-Ergebnis (oder Fehler) zur Zeit `now`."""
    coord._api.get_current_location = AsyncMock(
        **({"side_effect": result} if isinstance(result, Exception) else {"return_value": result})
    )
    with patch("homeassistant.util.dt.utcnow", return_value=now):
        return await coord._async_update_data()


def _warnings(caplog):
    return [r for r in caplog.records if r.levelno == logging.WARNING]


DOWN = GeoSphereApiError("down")


class TestCoordinator:
    def test_constructor(self):
        coord = GeoSphereLocationCurrentCoordinator(MagicMock(), LAT, LON)
        assert coord._max_cache_age == LIMIT
        assert coord.analysis_time is None
        assert coord.out_of_domain is False
        assert coord.data_age is None
        assert INCA_UPDATE_INTERVAL == 15

    async def test_fresh(self):
        coord = _make_coordinator()
        assert await _run(coord, _reading(H11)) == RECORD
        coord._api.get_current_location.assert_awaited_once_with(LAT, LON, NOW)
        assert coord.analysis_time == H11
        assert coord._last_good_data == RECORD

    async def test_limit_counts_from_the_analysis(self):
        coord = _make_coordinator()
        assert await _run(coord, _reading(H9), H9 + LIMIT) == RECORD
        assert await _run(coord, _reading(H9), H9 + LIMIT + timedelta(seconds=1)) == {}

    @pytest.mark.parametrize("stale", [_reading(H9), EMPTY])
    async def test_stale_resets_the_retry_state(self, stale):
        now = H9 + LIMIT + timedelta(minutes=1)
        coord = _make_coordinator()
        await _run(coord, _reading(H10), H10 + timedelta(minutes=40))
        assert await _run(coord, DOWN, H10 + timedelta(minutes=50)) == RECORD
        cancel = coord._cancel_retry = MagicMock()
        assert coord._serving_cache is True and coord._retry_step == 1

        assert await _run(coord, stale, now) == {}

        cancel.assert_called_once_with()
        assert coord._cancel_retry is None
        assert coord._last_good_data is None
        assert coord._retry_step == 0
        assert coord._serving_cache is False
        assert coord._expiry_logged is False
        # Abrufalter, nicht Alter der Analyse: Die API hat gerade geantwortet.
        assert coord.data_age < timedelta(minutes=1)

    async def test_empty_window_is_stale_even_while_the_last_analysis_is_young(self):
        coord = _make_coordinator()
        await _run(coord, _reading(H11))
        assert await _run(coord, EMPTY) == {}
        assert coord.analysis_time == H11

    @pytest.mark.parametrize(("reading", "reason"), [
        (EMPTY, "Antwort ohne Analyse"),
        (_reading(H9), "Analyse von 2026-12-19 09:00:00+00:00 ist älter als 180 min"),
    ])
    async def test_warning_names_the_reason(self, caplog, reading, reason):
        coord = _make_coordinator()
        await _run(coord, _reading(H11))
        with caplog.at_level(logging.WARNING):
            await _run(coord, reading, H9 + LIMIT + timedelta(minutes=1))
        assert [reason in r.getMessage() for r in _warnings(caplog)] == [True]

    async def test_one_warning_per_stale_period(self, caplog):
        coord = _make_coordinator()
        with caplog.at_level(logging.WARNING):
            await _run(coord, EMPTY)
            await _run(coord, _reading(H9), H9 + timedelta(hours=4))
            with pytest.raises(_UpdateFailed):
                await _run(coord, DOWN)
            await _run(coord, EMPTY)
            assert len(_warnings(caplog)) == 1
            await _run(coord, _reading(H11))
            await _run(coord, EMPTY)
            assert len(_warnings(caplog)) == 2

    async def test_failure_after_stale_schedules_no_retry(self):
        coord = _make_coordinator()
        await _run(coord, _reading(H11))
        await _run(coord, EMPTY)
        with pytest.raises(_UpdateFailed) as exc:
            await _run(coord, DOWN)
        assert exc.value.translation_key == "location_current_api_error"
        coord.hass.async_call_later.assert_not_called()
        assert coord._serving_cache is False
        assert coord.analysis_time == H11

    async def test_first_failure_schedules_no_retry(self):
        coord = _make_coordinator()
        with pytest.raises(_UpdateFailed):
            await _run(coord, DOWN)
        coord.hass.async_call_later.assert_not_called()
        assert coord.analysis_time is None

    async def test_failure_serves_the_cache_until_the_analysis_expires(self):
        """Der Abruf ist immer jung; nur das Alter der Analyse entscheidet."""
        coord = _make_coordinator()
        await _run(coord, _reading(H11))
        assert await _run(coord, DOWN, H11 + LIMIT) == RECORD
        assert coord._serving_cache is True
        with pytest.raises(_UpdateFailed):
            await _run(coord, DOWN, H11 + LIMIT + timedelta(seconds=1))
        assert coord._serving_cache is False
        assert coord._retry_step == 2
        assert coord.hass.async_call_later.call_count == 2
        assert coord.analysis_time == H11

    async def test_expired_cache_then_stale_then_failure(self):
        coord = _make_coordinator()
        await _run(coord, _reading(H11))
        late = H11 + LIMIT + timedelta(minutes=5)
        with pytest.raises(_UpdateFailed):
            await _run(coord, DOWN, late)
        assert coord._expiry_logged is True
        assert await _run(coord, _reading(H11), late) == {}
        assert (coord._retry_step, coord._expiry_logged) == (0, False)
        with pytest.raises(_UpdateFailed):
            await _run(coord, DOWN, late)
        coord.hass.async_call_later.assert_called_once()

    async def test_malformed_answer_keeps_cache_and_retries(self):
        coord = _make_coordinator()
        await _run(coord, _reading(H11))
        coord._api = GeoSphereApi(_session({}))
        with patch("homeassistant.util.dt.utcnow", return_value=NOW):
            assert await coord._async_update_data() == RECORD
        coord.hass.async_call_later.assert_called_once()

    async def test_older_analysis_replaces_values_and_stamp_together(self):
        coord = _make_coordinator()
        await _run(coord, _reading(H11))
        older = {**RECORD, "TL": 10.4}
        assert await _run(coord, _reading(H10, older)) == older
        assert coord.analysis_time == H10

    async def test_out_of_domain_stops_polling_and_drops_the_pending_retry(self):
        coord = _make_coordinator()
        coord.update_interval = timedelta(minutes=15)
        await _run(coord, _reading(H11))
        await _run(coord, DOWN)
        cancel = coord._cancel_retry = MagicMock()
        with pytest.raises(_UpdateFailed):
            await _run(coord, GeoSphereOutOfDomainError("outside"))
        assert coord.out_of_domain is True
        assert coord.update_interval is None
        assert coord._serving_cache is False
        cancel.assert_called_once_with()
        with pytest.raises(_UpdateFailed):
            await _run(coord, _reading(H11))
        coord._api.get_current_location.assert_not_awaited()

    @pytest.mark.parametrize("late", [
        _reading(H11), DOWN, GeoSphereOutOfDomainError("outside"),
    ])
    async def test_late_parallel_result_is_dropped_after_out_of_domain(self, caplog, late):
        """Ältere HA-Versionen (2024.11) sperren parallele Abrufe nicht."""
        coord = _make_coordinator()
        await _run(coord, _reading(H11))
        started, release = asyncio.Event(), asyncio.Event()

        async def slow(*_args):
            started.set()
            await release.wait()
            if isinstance(late, Exception):
                raise late
            return late

        with patch("homeassistant.util.dt.utcnow", return_value=NOW):
            coord._api.get_current_location = slow
            running = asyncio.create_task(coord._async_update_data())
            await started.wait()
            coord._api.get_current_location = AsyncMock(
                side_effect=GeoSphereOutOfDomainError("outside")
            )
            with caplog.at_level(logging.WARNING):
                with pytest.raises(_UpdateFailed):
                    await coord._async_update_data()
                release.set()
                with pytest.raises(_UpdateFailed):
                    await running
        coord.hass.async_call_later.assert_not_called()
        assert coord._serving_cache is False
        assert len(_warnings(caplog)) == 1


# ---------------------------------------------------------------------------
# Sensorklasse mit dem INCA-Koordinator
# ---------------------------------------------------------------------------

class TestSensorWithLocationCoordinator:
    def _sensor(self, key, data):
        coord = _make_coordinator()
        coord.data = data
        coord.last_update_success = True
        return TawesSensor(coord, next(d for d in SENSORS if d.key == key), "entry", "Wien")

    def test_value(self):
        sensor = self._sensor("temperature", RECORD)
        assert sensor.available and sensor.native_value == 11.0

    def test_none_is_unknown(self):
        sensor = self._sensor("global_radiation", RECORD)
        assert sensor.available and sensor.native_value is None

    def test_stale_record_is_unavailable(self):
        assert not self._sensor("temperature", {}).available
