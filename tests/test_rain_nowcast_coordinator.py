"""Abruf und Coordinator des Regen-Nowcasts (#131)."""
from __future__ import annotations

import asyncio
import copy
import logging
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
    RAIN_NOWCAST_MAX_CACHE_AGE,
    RAIN_NOWCAST_UPDATE_INTERVAL,
)
from custom_components.geosphere_austria_plus.coordinator import GeoSphereRainNowcastCoordinator
from custom_components.geosphere_austria_plus.rain_nowcast import RainOutlook, RainStep

LAT, LON = 47.8, 13.0
# Unveränderte Antwort der API vom 28.12.2026, 14:46 UTC
RESPONSE = {
    "reference_time": "2026-12-28T14:30+00:00",
    "media_type": "application/json",
    "type": "FeatureCollection",
    "version": "v1",
    "timestamps": [
        "2026-12-28T14:45+00:00", "2026-12-28T15:00+00:00", "2026-12-28T15:15+00:00",
        "2026-12-28T15:30+00:00", "2026-12-28T15:45+00:00", "2026-12-28T16:00+00:00",
        "2026-12-28T16:15+00:00", "2026-12-28T16:30+00:00", "2026-12-28T16:45+00:00",
        "2026-12-28T17:00+00:00", "2026-12-28T17:15+00:00", "2026-12-28T17:30+00:00",
    ],
    "features": [{
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [12.998771667480469, 47.795894622802734]},
        "properties": {"parameters": {"rr": {
            "name": "precipitation sum",
            "unit": "kg m-2",
            "data": [0.0, 0.01, 0.04, 0.03, 0.01, 0.01, 0.0, 0.0, 0.01, 0.01, 0.01, 0.02],
        }}},
    }],
    "datapoints": 12,
}


def at(hour, minute=0):
    return datetime(2026, 12, 28, hour, minute, tzinfo=timezone.utc)


NOW = at(14, 46)


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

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


async def _fetch(payload, status=200, now=NOW):
    return await GeoSphereApi(_session(payload, status)).get_rain_nowcast(LAT, LON, now)


def _changed(**top):
    return {**copy.deepcopy(RESPONSE), **top}


def _with_series(series):
    payload = copy.deepcopy(RESPONSE)
    payload["features"][0]["properties"]["parameters"] = series
    return payload


class TestApi:
    async def test_url(self):
        session = _session(RESPONSE)
        await GeoSphereApi(session).get_rain_nowcast(LAT, LON, NOW)
        url = urlsplit(session.get.call_args.args[0])
        assert url.path.endswith("/timeseries/forecast/nowcast-v1-15min-1km")
        assert parse_qs(url.query) == {
            "parameters": ["rr"], "lat_lon": ["47.8,13.0"], "output_format": ["geojson"],
        }

    async def test_real_response(self):
        reading = await _fetch(RESPONSE)
        assert reading["reference_time"] == at(14, 30)
        assert len(reading["steps"]) == 12
        assert reading["steps"][0] == RainStep(at(14, 45), 0.0)
        assert reading["steps"][-1] == RainStep(at(17, 30), 0.02)

    @pytest.mark.parametrize("bad", [None, -0.1, float("nan"), float("inf"), "0.5", True])
    async def test_unusable_value_is_missing_not_dry(self, bad):
        values = [0.0, bad, *[0.2] * 10]
        steps = (await _fetch(_with_series({"rr": {"data": values}})))["steps"]
        assert [s.rr for s in steps[:3]] == [0.0, None, 0.2]

    async def test_short_series(self):
        steps = (await _fetch(_with_series({"rr": {"data": [0.5]}})))["steps"]
        assert [s.rr for s in steps] == [0.5, *[None] * 11]

    @pytest.mark.parametrize("bad", ["kaputt", None, 5])
    async def test_unreadable_timestamp_leaves_a_gap(self, bad):
        stamps = [RESPONSE["timestamps"][0], bad, *RESPONSE["timestamps"][2:]]
        steps = (await _fetch(_changed(timestamps=stamps)))["steps"]
        assert [s.timestamp for s in steps[:2]] == [at(14, 45), at(15, 15)]
        assert steps[1].rr == 0.04

    @pytest.mark.parametrize("payload", [
        [],
        {},
        {k: v for k, v in RESPONSE.items() if k != "reference_time"},
        _changed(reference_time=None),
        _changed(reference_time="kaputt"),
        _changed(timestamps=None),
        _changed(timestamps="2026-12-28T14:45+00:00"),
        _changed(timestamps=[]),
        _changed(timestamps=["kaputt", None]),
        _changed(features=[]),
        _changed(features=None),
        _with_series({}),
        _with_series({"rr": None}),
        _with_series({"rr": {}}),
        _with_series({"rr": {"data": None}}),
        _with_series({"rr": {"data": [10**400, *[0.0] * 11]}}),
    ])
    async def test_malformed_response(self, payload):
        with pytest.raises(GeoSphereApiError):
            await _fetch(payload)

    @pytest.mark.parametrize(("reference_time", "ok"), [
        ("2026-12-28T15:00+00:00", True),    # 14 min voraus: Uhr geht nach
        ("2026-12-28T15:15+00:00", False),
        ("2027-12-28T14:30+00:00", False),
        ("2026-12-28T14:32+00:00", False),   # nicht auf dem Raster
        ("2026-12-28T15:30+01:00", True),
        ("2026-12-28T14:30", True),
    ])
    async def test_implausible_run(self, reference_time, ok):
        payload = _changed(reference_time=reference_time)
        if ok:
            assert (await _fetch(payload))["reference_time"].utcoffset() == timedelta(0)
        else:
            with pytest.raises(GeoSphereApiError, match="unplausible Laufzeit"):
                await _fetch(payload)

    @pytest.mark.parametrize(("now", "ok"), [
        (at(14, 45), True),
        (at(14, 45) - timedelta(microseconds=1), False),
    ])
    def test_future_limit(self, now, ok):
        """Genau 15 min voraus ist noch erlaubt."""
        payload = _changed(reference_time="2026-12-28T15:00+00:00")
        if ok:
            assert GeoSphereApi._parse_rain_nowcast(payload, now)["reference_time"] == at(15)
        else:
            with pytest.raises(ValueError, match="unplausible Laufzeit"):
                GeoSphereApi._parse_rain_nowcast(payload, now)

    async def test_outside_domain(self):
        detail = {"detail": "Requested point 52.5,13.4 is outside of dataset bounds!"}
        with pytest.raises(GeoSphereOutOfDomainError):
            await _fetch(detail, status=400)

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
            await GeoSphereApi(session).get_rain_nowcast(LAT, LON, NOW)


# ---------------------------------------------------------------------------
# Coordinator
# ---------------------------------------------------------------------------

DOWN = GeoSphereApiError("down")
LIMIT = timedelta(minutes=RAIN_NOWCAST_MAX_CACHE_AGE)


def _make_coordinator():
    """Ohne __init__: reference_time und Warn-Flag sind Klassenattribute."""
    coord = GeoSphereRainNowcastCoordinator.__new__(GeoSphereRainNowcastCoordinator)
    _BaseCoordinator.__init__(coord, hass=MagicMock())
    coord._last_good_data = None
    coord._retry_init(RAIN_NOWCAST_MAX_CACHE_AGE)
    coord._api = MagicMock()
    coord.lat, coord.lon = LAT, LON
    return coord


def _run_of(reference_time, rr=0.0):
    """Lauf mit zwölf gleichen Schritten; rr macht ihn unterscheidbar."""
    return {
        "reference_time": reference_time,
        "steps": [
            RainStep(reference_time + timedelta(minutes=15 * i), rr) for i in range(1, 13)
        ],
    }


async def _update(coord, result, now):
    """Ein Abruf mit diesem API-Ergebnis (oder Fehler) zur Zeit `now`."""
    coord._api.get_rain_nowcast = AsyncMock(
        **({"side_effect": result} if isinstance(result, Exception) else {"return_value": result})
    )
    with patch("homeassistant.util.dt.utcnow", return_value=now):
        coord.data = await coord._async_update_data()
    return coord.data


def _usable(coord, now):
    with patch("homeassistant.util.dt.utcnow", return_value=now):
        return coord.usable


def _warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


class TestCoordinator:
    def test_constructor(self):
        coord = GeoSphereRainNowcastCoordinator(MagicMock(), LAT, LON)
        assert coord._max_cache_age == LIMIT == timedelta(minutes=90)
        assert RAIN_NOWCAST_UPDATE_INTERVAL == 15
        assert coord.reference_time is None
        assert coord.usable is False

    async def test_fresh(self):
        coord = _make_coordinator()
        run = _run_of(at(12), 0.2)
        assert await _update(coord, run, at(12, 31)) == run["steps"]
        coord._api.get_rain_nowcast.assert_awaited_once_with(LAT, LON, at(12, 31))
        assert coord.reference_time == at(12)
        assert _usable(coord, at(12, 31))
        with patch("homeassistant.util.dt.utcnow", return_value=at(12, 31)):
            assert coord.outlook == RainOutlook(None, None, 0.8, True)

    @pytest.mark.parametrize(("minutes", "fresh"), [(89, True), (90, False), (91, False)])
    async def test_limit_counts_from_the_run(self, minutes, fresh):
        now = at(12) + timedelta(minutes=minutes)
        coord = _make_coordinator()
        assert bool(await _update(coord, _run_of(at(12)), now)) is fresh
        assert _usable(coord, now) is fresh

    @pytest.mark.parametrize(("minutes", "served"), [(89, True), (90, False), (91, False)])
    async def test_cache_on_error_until_the_limit(self, minutes, served):
        coord = _make_coordinator()
        run = _run_of(at(12))
        await _update(coord, run, at(12, 31))
        now = at(12) + timedelta(minutes=minutes)
        if served:
            assert await _update(coord, DOWN, now) == run["steps"]
            assert coord._serving_cache is True
        else:
            with pytest.raises(_UpdateFailed) as exc:
                await _update(coord, DOWN, now)
            assert exc.value.translation_key == "rain_nowcast_api_error"
        coord.hass.async_call_later.assert_called_once()

    async def test_run_expires_between_two_fetches(self):
        coord = _make_coordinator()
        await _update(coord, _run_of(at(12)), at(13, 20))
        assert _usable(coord, at(13, 29)) and not _usable(coord, at(13, 30))

    async def test_first_failure_schedules_a_retry(self):
        coord = _make_coordinator()
        with pytest.raises(_UpdateFailed):
            await _update(coord, DOWN, at(12))
        coord.hass.async_call_later.assert_called_once()

    async def test_only_a_failure_after_stale_schedules_a_retry(self):
        coord = _make_coordinator()
        await _update(coord, _run_of(at(12)), at(12, 31))
        assert await _update(coord, _run_of(at(12)), at(13, 31)) == []
        coord.hass.async_call_later.assert_not_called()
        with pytest.raises(_UpdateFailed):
            await _update(coord, DOWN, at(13, 46))
        assert coord.hass.async_call_later.call_args.args[0] == 60
        assert coord._serving_cache is False

    async def test_stale_ends_the_error_phase_and_warns_once(self, caplog):
        coord = _make_coordinator()
        await _update(coord, _run_of(at(12)), at(12, 31))
        await _update(coord, DOWN, at(12, 46))
        cancel = coord._cancel_retry = MagicMock()
        fetched = coord._last_good_time
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            assert await _update(coord, _run_of(at(12)), at(13, 30)) == []
            assert await _update(coord, _run_of(at(12)), at(13, 45)) == []
            assert len(_warnings(caplog)) == 1
            assert "Lauf von 2026-12-28 12:00:00+00:00 ist mindestens 90 min alt" in _warnings(caplog)[0]
            await _update(coord, _run_of(at(13, 45)), at(14, 15))
            await _update(coord, _run_of(at(13, 45)), at(15, 15))
            assert len(_warnings(caplog)) == 2
        cancel.assert_called_once_with()
        assert (coord._retry_step, coord._serving_cache, coord._last_good_data) == (0, False, None)
        assert coord._last_good_time != fetched  # nur durch den frischen Lauf dazwischen

    async def test_stale_first_run_has_no_data_age(self):
        coord = _make_coordinator()
        assert await _update(coord, _run_of(at(10)), at(12)) == []
        assert coord.data_age is None


class TestOlderRun:
    """Ein älterer Lauf verdrängt den neueren nicht."""

    async def _with_newest(self):
        coord = _make_coordinator()
        self.newest = _run_of(at(12), 0.5)
        await _update(coord, self.newest, at(12, 20))
        self.fetched = coord._last_good_time
        return coord

    async def _assert_newest_kept(self, coord, older, now):
        assert await _update(coord, older, now) == self.newest["steps"]
        assert coord.reference_time == at(12)
        assert coord._last_good_time == self.fetched
        assert _usable(coord, now)

    async def test_lower_runs_never_lower_the_mark(self):
        """12:00 → 11:30 → 11:45: Auch der dritte Lauf ist älter als der höchste."""
        coord = await self._with_newest()
        await self._assert_newest_kept(coord, _run_of(at(11, 30)), at(12, 35))
        await self._assert_newest_kept(coord, _run_of(at(11, 45)), at(12, 50))

    async def test_run_that_is_itself_stale(self, caplog):
        """Der neuere Lauf bleibt gültig, obwohl die Antwort selbst zu alt ist."""
        coord = await self._with_newest()
        with caplog.at_level(logging.WARNING):
            await self._assert_newest_kept(coord, _run_of(at(10, 30)), at(12, 35))
        assert _warnings(caplog) == []

    async def test_older_run_ends_an_error_phase(self):
        coord = await self._with_newest()
        await _update(coord, DOWN, at(12, 35))
        await self._assert_newest_kept(coord, _run_of(at(11, 45)), at(12, 36))
        assert (coord._serving_cache, coord._retry_step) == (False, 0)

    async def _assert_expired(self, coord, older, now):
        assert await _update(coord, older, now) == []
        assert not _usable(coord, now)
        assert coord.reference_time == at(12)
        assert coord._last_good_time == self.fetched
        assert coord._last_good_data is None

    async def test_older_run_does_not_rescue_an_expired_one(self):
        """Der Vergleichswert übersteht die veraltete Phase."""
        coord = await self._with_newest()
        await self._assert_expired(coord, _run_of(at(11, 45)), at(13, 30))
        await self._assert_expired(coord, _run_of(at(11, 45)), at(13, 31))
        fresh = _run_of(at(13, 15), 0.1)
        assert await _update(coord, fresh, at(13, 45)) == fresh["steps"]

    async def test_run_accepted_as_stale_sets_the_mark(self):
        coord = _make_coordinator()
        for run, now in ((at(12), at(13, 30)), (at(11, 45), at(13, 31))):
            assert await _update(coord, _run_of(run), now) == []
            assert coord.reference_time == at(12)

    async def test_same_run_with_new_values_is_accepted(self):
        coord = await self._with_newest()
        again = _run_of(at(12), 0.7)
        assert await _update(coord, again, at(12, 35)) == again["steps"]

    @staticmethod
    async def _fetch_payload(coord, payload, now):
        """Abruf über den echten Client und Parser."""
        coord._api = GeoSphereApi(_session(payload))
        with patch("homeassistant.util.dt.utcnow", return_value=now):
            return await coord._async_update_data()

    async def test_future_run_leaves_the_valid_run_alone(self):
        """Mitten im Betrieb: Der Cache gilt weiter, ein neuerer Lauf kommt danach an."""
        future = _changed(reference_time="2027-12-28T14:30+00:00")
        coord = await self._with_newest()
        for minute in (35, 50):  # auch in der schon laufenden Fehlerphase
            assert await self._fetch_payload(coord, future, at(12, minute)) == self.newest["steps"]
            assert coord.reference_time == at(12)
            assert coord._last_good_time == self.fetched
            assert coord._serving_cache is True
        assert len(await self._fetch_payload(coord, RESPONSE, NOW)) == 12
        assert coord.reference_time == at(14, 30)

    async def test_future_run_in_the_stale_phase(self):
        future = _changed(reference_time="2027-12-28T14:30+00:00")
        coord = await self._with_newest()
        await self._assert_expired(coord, _run_of(at(11, 45)), at(13, 30))
        with pytest.raises(_UpdateFailed):
            await self._fetch_payload(coord, future, at(13, 45))
        assert coord.reference_time == at(12)
        assert len(await self._fetch_payload(coord, RESPONSE, NOW)) == 12

    async def test_future_run_does_not_block_the_next_correct_one(self):
        """Über den echten Client: Der unplausible Lauf setzt keinen Vergleichswert."""
        coord = _make_coordinator()
        for payload, fails in ((_changed(reference_time="2027-12-28T14:30+00:00"), True), (RESPONSE, False)):
            coord._api = GeoSphereApi(_session(payload))
            with patch("homeassistant.util.dt.utcnow", return_value=NOW):
                if fails:
                    with pytest.raises(_UpdateFailed):
                        await coord._async_update_data()
                    assert coord.reference_time is None
                else:
                    assert len(await coord._async_update_data()) == 12
        assert coord.reference_time == at(14, 30)


async def test_outside_the_domain_polling_stops(caplog):
    coord = _make_coordinator()
    coord.update_interval = timedelta(minutes=15)
    coord._api.get_rain_nowcast = AsyncMock(side_effect=GeoSphereOutOfDomainError("outside"))
    with caplog.at_level(logging.WARNING):
        await coord.async_refresh()
        await coord.async_refresh()
    coord._api.get_rain_nowcast.assert_awaited_once()
    assert coord.update_interval is None
    assert coord.last_update_success is False
    assert coord.out_of_domain is True and coord.usable is False
    assert len(_warnings(caplog)) == 1
    assert "außerhalb des Nowcast-Gebiets" in _warnings(caplog)[0]
