"""Aktuelle Werte nur aus dem laufenden Zeitschritt, Bewölkung nie erfunden (#155)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from custom_components.geosphere_austria_plus import weather as weather_module
from custom_components.geosphere_austria_plus.api import GeoSphereApi
from custom_components.geosphere_austria_plus.weather import (
    GeoSphereWeatherEntity,
    _running_step,
)

NWP, ENSEMBLE, NOWCAST = "nwp-v2-1h-1km", "ensemble-v2-1h-1km", "nowcast-v1-15min-1km"
MODELS = [NWP, ENSEMBLE, NOWCAST]
MICROSECOND = timedelta(microseconds=1)


def _at(hour, minute=0, second=0, day=15):
    return datetime(2026, 6, day, hour, minute, second, tzinfo=timezone.utc)


NOON = _at(10, 40)  # Tag, Sonne hoch genug für die Sonnenscheindauer
NIGHT = _at(22, 40)


class _Clock(datetime):
    """Feste Uhr, je Test verstellbar."""

    current = NOON

    @classmethod
    def now(cls, tz=None):
        return cls.current


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    monkeypatch.setattr(_Clock, "current", NOON)
    with patch.object(weather_module, "datetime", _Clock):
        yield lambda moment: monkeypatch.setattr(_Clock, "current", moment)


def _coord(data, ok=True):
    coord = MagicMock(data=data, last_update_success=ok)
    coord.station_forecast = None
    return coord


def _step(stamp, **values):
    """Trockener Schritt mit den Feldern, die alle Modelle liefern."""
    return {
        "datetime": stamp.isoformat().replace("+00:00", "Z"),
        "t2m": 20.0, "rh2m": 60.0, "rain_acc": 0.0, "snow_acc": 0.0,
        "u10m": 1.0, "v10m": 0.0, "wind_gust_speed": 3.0, "tcc": None,
        **values,
    }


def _quarters(first, count=12, **values):
    return [_step(first + i * timedelta(minutes=15), **values) for i in range(count)]


def _hours(first, cloud_cover):
    """NWP-Stunden ab first mit der angegebenen Bewölkung."""
    return [_step(first + i * timedelta(hours=1), tcc=tcc) for i, tcc in enumerate(cloud_cover)]


def _entity(model, data, *, nwp=None, ensemble=None, station=None):
    own = _coord(data)
    coordinators = {model: own}
    if nwp is not None:
        coordinators[NWP] = nwp
    if ensemble is not None:
        coordinators[ENSEMBLE] = ensemble
    return GeoSphereWeatherEntity(
        current_coordinator=station,
        forecast_coordinator=own,
        entry_id="e",
        model=model,
        location_name="Test",
        lon=16.37,
        lat=48.2,
        all_forecast_coordinators=coordinators,
    )


def _nowcast(*, first=None, nwp=None, **kwargs):
    """Nowcast-Entität mit trockenen Schritten rund um die feste Uhr."""
    first = first or _Clock.current.replace(minute=0, second=0)
    return _entity(NOWCAST, _quarters(first), nwp=nwp, **kwargs)


# ---------------------------------------------------------------------------
# Auswahl des laufenden Schritts
# ---------------------------------------------------------------------------

class TestRunningStep:
    @pytest.mark.parametrize(("nowcast", "now", "expected"), [
        # NWP/Ensemble: Stunde ab dem Zeitstempel
        (False, _at(10) - MICROSECOND, _at(9)),
        (False, _at(10), _at(10)),
        (False, _at(10) + MICROSECOND, _at(10)),
        (False, _at(10, 59, 59), _at(10)),
        # Nowcast: 15 Minuten bis zum Zeitstempel, an der Grenze gilt der neue Schritt
        (True, _at(10, 15) - MICROSECOND, _at(10, 15)),
        (True, _at(10, 15), _at(10, 30)),
        (True, _at(10, 15) + MICROSECOND, _at(10, 30)),
        (True, _at(10, 29, 59), _at(10, 30)),
    ])
    def test_boundaries(self, nowcast, now, expected):
        entries = _quarters(_at(9), 12) if nowcast else _hours(_at(8), [0.0] * 5)
        for order in (entries, entries[::-1]):
            step = _running_step(order, now, nowcast=nowcast)
            assert step["datetime"] == _step(expected)["datetime"]

    @pytest.mark.parametrize("nowcast", [False, True])
    def test_no_neighbour_replaces_a_missing_step(self, nowcast):
        entries = [_step(_at(9)), _step(_at(12))]
        assert _running_step(entries, NOON, nowcast=nowcast) is None
        assert _running_step(entries[:1], NOON, nowcast=nowcast) is None
        assert _running_step(entries[1:], NOON, nowcast=nowcast) is None
        assert _running_step([], NOON, nowcast=nowcast) is None

    def test_broken_timestamps_are_skipped(self):
        good = _step(_at(10))
        broken = [{}, {"datetime": None}, {"datetime": "kaputt"}, {"datetime": "2026-06-15T10:00"}]
        assert _running_step([*broken, good, *broken], NOON, nowcast=False) is good

    def test_first_of_several_entries_counts(self):
        first, second = _step(_at(10), t2m=1.0), _step(_at(10), t2m=2.0)
        assert _running_step([first, second], NOON, nowcast=False) is first


class TestCurrentValues:
    """Werte aus dem Modell kommen aus dem laufenden Schritt."""

    @pytest.mark.parametrize(("model", "running"), [
        (NWP, _at(10)), (ENSEMBLE, _at(10)), (NOWCAST, _at(10, 45)),
    ])
    def test_values_of_the_running_step(self, model, running):
        length = timedelta(minutes=15) if model == NOWCAST else timedelta(hours=1)
        entity = _entity(model, [
            _step(running - length, t2m=1.0, rh2m=11.0, u10m=9.0, wind_gust_speed=19.0, rain_acc=1.0),
            _step(running, t2m=2.0, rh2m=22.0, u10m=4.0, v10m=3.0, wind_gust_speed=8.0,
                  rain_acc=0.5, pressure=1002.0),
            _step(running + length, t2m=3.0, rh2m=33.0, u10m=9.0, wind_gust_speed=19.0, rain_acc=3.0),
        ])
        assert entity.native_temperature == 2.0
        assert entity.humidity == 22.0
        assert entity.native_wind_speed == pytest.approx(5.0)
        assert entity.wind_bearing == pytest.approx(233.13, abs=0.01)
        assert entity.native_wind_gust_speed == 8.0
        assert entity.native_precipitation == 0.5
        assert entity.native_pressure == 1002.0

    @pytest.mark.parametrize("model", MODELS)
    def test_without_a_running_step_everything_is_unknown(self, model):
        entity = _entity(model, [_step(_at(8), rain_acc=2.0), _step(_at(13), rain_acc=2.0)])
        assert entity.condition is None
        assert entity.native_temperature is None
        assert entity.humidity is None
        assert entity.native_wind_speed is None
        assert entity.wind_bearing is None
        assert entity.native_wind_gust_speed is None
        assert entity.native_precipitation is None
        assert entity.native_pressure is None


# ---------------------------------------------------------------------------
# Aktuelle Bedingung ohne gültige Station
# ---------------------------------------------------------------------------

class TestNowcastCondition:
    @pytest.mark.parametrize(("ended_minutes_ago", "condition"), [
        (55, "cloudy"),   # war bis 1 h nach dem Ende der erste Eintrag
        (10, "cloudy"),   # der eben beendete Schritt
        (-5, "rainy"),    # läuft noch
    ])
    def test_only_running_rain_counts(self, ended_minutes_ago, condition):
        end = NOON - timedelta(minutes=ended_minutes_ago)
        steps = _quarters(_at(9))
        for step in steps:
            if datetime.fromisoformat(step["datetime"]) == end:
                step.update(rain_acc=0.8, pt=1)
        assert sum(step["rain_acc"] for step in steps) == 0.8
        assert _entity(NOWCAST, steps, nwp=_coord(_hours(_at(9), [1.0] * 4))).condition == condition

    @pytest.mark.parametrize(("now", "tcc", "condition"), [
        (NOON, 1.0, "cloudy"), (NIGHT, 1.0, "cloudy"),
        (NOON, 0.7, "partlycloudy"), (NIGHT, 0.7, "partlycloudy"),
        (NOON, 0.1, "sunny"), (NIGHT, 0.1, "clear-night"),
        (NOON, 0.0, "sunny"),
    ])
    def test_cloud_cover_comes_from_nwp(self, clock, now, tcc, condition):
        clock(now)
        nwp = _coord(_hours(now.replace(minute=0), [tcc, 0.4]))
        assert _nowcast(nwp=nwp).condition == condition

    @pytest.mark.parametrize(("now", "condition"), [
        (_at(10, 0), "cloudy"),
        (_at(10, 40), "cloudy"),  # näher an der nächsten Stunde, trotzdem Stunde 10
        (_at(11, 0) - MICROSECOND, "cloudy"),
        (_at(11, 0), "sunny"),
    ])
    @pytest.mark.parametrize("order", [1, -1])
    def test_running_nwp_hour_counts(self, clock, now, condition, order):
        clock(now)
        nwp = _coord(_hours(_at(9), [0.0, 1.0, 0.0, 1.0])[::order])
        assert _entity(NOWCAST, _quarters(_at(9)), nwp=nwp).condition == condition

    def test_one_broken_nwp_timestamp_does_not_hide_the_cloud_cover(self):
        nwp = _coord([{"datetime": None, "tcc": 0.0}, {"tcc": 0.0}, *_hours(_at(10), [1.0])])
        assert _nowcast(nwp=nwp).condition == "cloudy"

    @pytest.fixture(params=["not_selected", "failed", "no_value", "gap", "ensemble_only"])
    def no_cloud_cover(self, request):
        """Fälle, in denen NWP für jetzt keine Bewölkung liefert."""
        return {
            "not_selected": {},
            "failed": {"nwp": _coord(_hours(_at(10), [1.0]), ok=False)},
            "no_value": {"nwp": _coord(_hours(_at(10), [None, 1.0]))},
            "gap": {"nwp": _coord([*_hours(_at(9), [0.0]), *_hours(_at(11), [0.0])])},
            "ensemble_only": {"ensemble": _coord(_hours(_at(10), [1.0]))},  # #158
        }[request.param]

    def test_dry_without_cloud_cover_is_unknown(self, no_cloud_cover):
        assert _nowcast(**no_cloud_cover).condition is None

    @pytest.mark.parametrize(("values", "condition"), [
        ({"rain_acc": 0.5, "pt": 1}, "rainy"),
        ({"rain_acc": 6.0, "pt": 1}, "pouring"),
        ({"snow_acc": 0.5, "pt": 5}, "snowy"),
        ({"rain_acc": 0.5, "snow_acc": 0.5, "pt": 7}, "snowy-rainy"),
        ({"rain_acc": 0.5, "pt": 3}, "snowy-rainy"),
        ({"u10m": 10.5}, "windy"),
        ({"u10m": 10.0}, None),
    ])
    def test_precipitation_and_wind_stay_visible(self, no_cloud_cover, values, condition):
        entity = _entity(NOWCAST, _quarters(_at(10), **values), **no_cloud_cover)
        assert entity.condition == condition

    @pytest.mark.parametrize("dd", [217.0, None])
    @pytest.mark.parametrize(("ff", "condition"), [(9.9, None), (10.1, "windy")])
    def test_wind_from_the_raw_api_fields(self, ff, dd, condition):
        """Die API liefert ff und dd; der Wind zählt auch ohne Windrichtung."""
        entity = _entity(NOWCAST, GeoSphereApi._normalize_nowcast_params([
            {"datetime": _at(10, 45).isoformat(), "rr": 0.0, "pt": 255, "ff": ff, "dd": dd},
        ]))
        assert entity.condition == condition
        assert entity._build_hourly_forecasts()[0].condition == condition

    def test_unknown_at_night_too(self, clock):
        clock(NIGHT)
        assert _nowcast().condition is None

    @pytest.mark.parametrize("station", [
        pytest.param(_coord(None, ok=False), id="never_loaded"),
        pytest.param(_coord({"RR": 0.0, "SO": 600, "TL": 20.0}, ok=False), id="failed"),
        pytest.param(_coord({}), id="empty"),
    ])
    def test_failed_station_is_like_no_station(self, station):
        assert _nowcast(station=station).condition is None
        nwp = _coord(_hours(_at(10), [1.0]))
        assert _nowcast(station=station, nwp=nwp).condition == "cloudy"


class TestOtherModels:
    @pytest.mark.parametrize("model", [NWP, ENSEMBLE])
    @pytest.mark.parametrize(("tcc", "condition"), [(1.0, "cloudy"), (0.0, "sunny"), (None, None)])
    def test_own_cloud_cover(self, model, tcc, condition):
        assert _entity(model, _hours(_at(9), [0.7, tcc, 0.7])).condition == condition

    def test_symbol_counts_without_cloud_cover(self):
        assert _entity(NWP, [_step(_at(10), sy=6)]).condition == "fog"

    def test_symbol_counts_for_nwp_only(self):
        assert _entity(ENSEMBLE, [_step(_at(10), sy=6, tcc=1.0)]).condition == "cloudy"


# ---------------------------------------------------------------------------
# Mit gültiger Station (unbekannte Bewölkung dort: #158)
# ---------------------------------------------------------------------------

def _station(**values):
    return _coord({"RR": 0.0, "RF": 60.0, "FF": 2.0, "TL": 20.0, **values})


class TestWithStation:
    def test_sunshine_duration_goes_first(self):
        nwp = _coord(_hours(_at(10), [1.0]))
        assert _nowcast(station=_station(SO=600), nwp=nwp).condition == "sunny"

    @pytest.mark.parametrize("model", MODELS)
    def test_low_sun_takes_the_running_hour(self, clock, model):
        clock(NIGHT)
        hours = _hours(_at(21), [0.0, 1.0, 0.0])
        station = _station(SO=0)
        if model == NOWCAST:
            entity = _nowcast(station=station, nwp=_coord(hours))
        else:
            entity = _entity(model, hours, station=station)
        assert entity.condition == "cloudy"

    def test_unknown_cloud_cover_is_unchanged(self, clock):
        clock(NIGHT)
        assert _nowcast(station=_station(SO=0)).condition == "clear-night"


# ---------------------------------------------------------------------------
# Einträge der stündlichen Vorhersage
# ---------------------------------------------------------------------------

class TestHourlyForecast:
    def test_dry_entries_without_cloud_cover_have_no_condition(self):
        steps = _quarters(_at(10, 45), 4)
        steps[0].update(rain_acc=0.8, pt=1)
        entity = _entity(NOWCAST, steps)
        assert entity.condition == "rainy"
        rows = entity._build_hourly_forecasts()
        assert [row.condition for row in rows] == ["rainy", None, None, None]
        assert [row.cloud_coverage for row in rows] == [None] * 4

    def test_wind_and_precipitation_stay_visible(self):
        entity = _entity(NOWCAST, [
            _step(_at(10, 45), u10m=10.5),
            _step(_at(11, 0), snow_acc=0.5, pt=5),
            _step(_at(11, 15), rain_acc=0.5, pt=3),
        ])
        conditions = [row.condition for row in entity._build_hourly_forecasts()]
        assert conditions == ["windy", "snowy", "snowy-rainy"]

    def test_entries_take_the_nwp_hour_they_lie_in(self, clock):
        clock(_at(10, 1))
        nwp = _coord([{"datetime": None, "tcc": 0.5}, *_hours(_at(9), [0.0, 1.0, 0.2])])
        rows = _entity(NOWCAST, _quarters(_at(10, 15), 9), nwp=nwp)._build_hourly_forecasts()
        # 10:15 bis 11:00 gehören zur Stunde 10, 11:15 bis 12:00 zur Stunde 11, 12:15 fehlt
        assert [row.cloud_coverage for row in rows] == [100] * 4 + [20] * 4 + [None]
        assert rows[-1].condition is None

    @pytest.mark.parametrize(("model", "now", "first"), [
        (NOWCAST, _at(11, 0) - MICROSECOND, "11:00"),
        (NOWCAST, _at(11, 0), "11:15"),
        (NOWCAST, _at(11, 5), "11:15"),
        (NWP, _at(11, 0) - MICROSECOND, "10:00"),
        (NWP, _at(11, 0), "11:00"),
        (ENSEMBLE, _at(11, 5), "11:00"),
    ])
    def test_starts_with_the_running_step(self, clock, model, now, first):
        clock(now)
        entity = _entity(model, _quarters(_at(9)) if model == NOWCAST else _hours(_at(8), [0.0] * 6))
        assert entity._build_hourly_forecasts()[0].datetime[11:16] == first

    def test_first_entry_has_a_condition_right_after_the_hour(self, clock):
        """NWP beginnt in der API mit der laufenden Stunde, der Nowcast mit dem beendeten Schritt."""
        clock(_at(11, 5))
        nwp = _coord(_hours(_at(11), [1.0] * 4))
        rows = _entity(NOWCAST, _quarters(_at(11)), nwp=nwp)._build_hourly_forecasts()
        assert {row.condition for row in rows} == {"cloudy"}

    def test_blend_with_the_station_still_uses_the_timestamp(self, clock):
        clock(_at(10, 0))
        nwp = _coord(_hours(_at(9), [1.0, 0.0, 1.0, 1.0]))
        station = _station(SO=0)  # voll bewölkt
        rows = _nowcast(station=station, nwp=nwp, first=_at(10, 45))._build_hourly_forecasts()
        # 10:45 liegt 45 von 180 Minuten voraus: 75 % Station (1.0), 25 % NWP-Stunde 10 (0.0)
        assert rows[0].cloud_coverage == 75
        # 11:15 liegt in der Stunde 11 (1.0)
        assert rows[2].cloud_coverage == 100

    def test_station_at_night_without_nwp(self, clock):
        clock(NIGHT)
        rows = _nowcast(station=_station(SO=0))._build_hourly_forecasts()
        assert rows
        assert {row.condition for row in rows} == {None}


class TestDailyForecastWithoutCloudCover:
    TOMORROW = _at(0, day=16)

    def _day(self, model, **values):
        steps = [_step(self.TOMORROW + timedelta(hours=h), **values) for h in range(24)]
        return _entity(model, steps)._build_daily_forecasts()[0]

    @pytest.mark.parametrize(("sy", "condition"), [
        (1, "sunny"), (3, "partlycloudy"), (4, "cloudy"), (6, "fog"),
        (9, "rainy"), (27, "lightning-rainy"),
    ])
    def test_nwp_uses_the_symbol(self, sy, condition):
        day = self._day(NWP, sy=sy)
        assert day.condition == condition
        assert day.cloud_coverage is None

    def test_known_cloud_cover_still_beats_the_cloud_symbol(self):
        assert self._day(NWP, sy=4, tcc=0.2).condition == "sunny"

    @pytest.mark.parametrize(("values", "condition"), [
        ({}, None),
        ({"u10m": 10.5}, "windy"),
        ({"rain_acc": 0.05}, None),
        ({"rain_acc": 0.09}, "rainy"),   # Tagessumme 2,16 mm
        ({"rain_acc": 0.5}, "pouring"),  # Tagessumme 12 mm
        ({"snow_acc": 0.5}, "snowy"),
    ])
    def test_ensemble(self, values, condition):
        assert self._day(ENSEMBLE, **values).condition == condition

    def test_mean_precipitation_counts_below_the_daily_total(self):
        """Wenige Einträge mit je 0,2 mm: Summe unter 2 mm, Durchschnitt über 0,1 mm."""
        steps = [_step(self.TOMORROW + timedelta(hours=h), rain_acc=0.2) for h in range(6)]
        assert _entity(ENSEMBLE, steps)._build_daily_forecasts()[0].condition == "rainy"


# ---------------------------------------------------------------------------
# Zeitgeber
# ---------------------------------------------------------------------------

class TestStepBoundaryTimer:
    async def _added(self, model, **kwargs):
        entity = _entity(model, [], **kwargs)
        entity.hass = MagicMock()
        entity.async_write_ha_state = MagicMock()
        entity._push_forecast_listeners = MagicMock()
        removers = []
        entity.async_on_remove = removers.append
        with patch.object(weather_module, "async_track_utc_time_change") as track:
            await entity.async_added_to_hass()
        return entity, track, removers

    @pytest.mark.parametrize("station", [None, _coord({})])
    @pytest.mark.parametrize(("model", "minute"), [
        (NWP, 0), (ENSEMBLE, 0), (NOWCAST, [0, 15, 30, 45]),
    ])
    async def test_fires_at_every_step(self, model, minute, station):
        entity, track, removers = await self._added(model, station=station)
        track.assert_called_once_with(
            entity.hass, entity._handle_step_boundary, minute=minute, second=0
        )
        assert track.return_value in removers

    async def test_writes_the_state_and_pushes_the_forecast(self):
        entity, track, _ = await self._added(NOWCAST)
        action = track.call_args.args[1]
        # Ohne @callback liefe der Zeitgeber im Executor-Thread (#53)
        assert getattr(action, "_hass_callback", False) is True
        action(NOON)
        entity.async_write_ha_state.assert_called_once_with()
        entity._push_forecast_listeners.assert_called_once_with()

    def test_state_and_forecast_change_at_the_boundary_without_new_data(self, clock):
        steps = _quarters(_at(10, 45), 4)
        steps[0].update(rain_acc=0.8, pt=1)
        entity = _entity(NOWCAST, steps, nwp=_coord(_hours(_at(10), [1.0])))
        assert entity.condition == "rainy"
        assert entity._build_hourly_forecasts()[0].condition == "rainy"
        clock(_at(10, 45) + timedelta(milliseconds=50))
        assert entity.condition == "cloudy"
        assert entity._build_hourly_forecasts()[0].condition == "cloudy"
