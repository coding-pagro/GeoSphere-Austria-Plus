"""Quelle der aktuellen Werte der Wetterentität: Station, INCA-Analyse oder Modell (#128)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator as _BaseCoordinator

from custom_components.geosphere_austria_plus.api import (
    GeoSphereApiError,
    GeoSphereOutOfDomainError,
)
from custom_components.geosphere_austria_plus.const import (
    CONF_FORECAST_MODELS,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    DATA_CURRENT,
    DATA_FORECASTS,
    DATA_LOCATION_CURRENT,
    INCA_MAX_CACHE_AGE,
)
from custom_components.geosphere_austria_plus.coordinator import (
    GeoSphereLocationCurrentCoordinator,
)
from custom_components.geosphere_austria_plus.weather import (
    GeoSphereWeatherEntity,
    async_setup_entry,
)
from custom_components.geosphere_austria_plus.runtime import GeoSphereRuntimeData

NWP, ENSEMBLE, NOWCAST = "nwp-v2-1h-1km", "ensemble-v2-1h-1km", "nowcast-v1-15min-1km"
MODELS = [NWP, ENSEMBLE, NOWCAST]
NOW = datetime(2026, 12, 19, 12, 6, 37, tzinfo=timezone.utc)
H10, H11 = (datetime(2026, 12, 19, h, tzinfo=timezone.utc) for h in (10, 11))

INCA = {"TL": -1.5, "RF": 99, "TP": -1.7, "FF": 0.5, "DD": 270, "PRED": 1021.4, "GLOW": 12}
# Station und INCA unterscheiden sich in jedem Wert
TAWES = {
    "TL": 4.0, "RF": 70, "TP": -1.0, "FF": 2.0, "DD": 90, "PRED": 1010.0, "P": 980.0,
    "FFX": 6.0, "RR": 0.4, "SO": 600,
}
# Property -> Schlüssel im Datensatz
FIELDS = {
    "native_temperature": "TL",
    "native_dew_point": "TP",
    "humidity": "RF",
    "native_pressure": "PRED",
    "wind_bearing": "DD",
    "native_wind_speed": "FF",
}
MODEL_ONLY = ("native_wind_gust_speed", "native_precipitation")


def _step(model, hours_ahead):
    """Vorhersageschritt mit den Feldern, die api.py für das Modell liefert.

    Schritt 0 läuft gerade: NWP und Ensemble stempeln den Beginn, der Nowcast das Ende.
    """
    offset = timedelta(hours=hours_ahead, minutes=10 if model == NOWCAST else -30)
    step = {
        "datetime": (datetime.now(timezone.utc) + offset).isoformat(),
        "t2m": 6.0, "rh2m": 55.0, "u10m": 3.0, "v10m": 4.0,
        "rain_acc": 0.3, "snow_acc": 0.0, "wind_gust_speed": 9.0,
    }
    if model == NOWCAST:
        return {**step, "ff": 5.0, "dd": 217.0, "pt": 1}
    return {**step, "pressure": 1001.0, "tcc": 0.2, **({"sy": 3.0} if model == NWP else {})}


def _coord(data, ok=True):
    coord = MagicMock(data=data, last_update_success=ok)
    coord.station_forecast = None
    return coord


def _location(record=INCA, ok=True, analysis_time=H11):
    coord = _coord(record, ok)
    coord.analysis_time = analysis_time
    return coord


def _entity(model=NWP, *, station=None, location=None, **kwargs):
    ent = GeoSphereWeatherEntity(
        current_coordinator=station,
        forecast_coordinator=_coord([_step(model, h) for h in range(60)]),
        entry_id="e",
        model=model,
        location_name="Test",
        lon=16.37,
        lat=48.2,
        location_coordinator=location,
        **kwargs,
    )
    ent.hass = MagicMock()
    return ent


def _values(ent):
    return {name: getattr(ent, name) for name in (*FIELDS, *MODEL_ONLY)}


class TestValuesWithoutStation:
    @pytest.mark.parametrize("model", MODELS)
    def test_fresh_record(self, model):
        plain = _values(_entity(model))
        # Auch wenn INCA einmal Böen oder Niederschlag lieferte: beides bleibt beim Modell
        location = _location({**INCA, "FFX": 33.0, "RR": 7.0})
        values = _values(_entity(model, location=location))
        assert {name: values[name] for name in FIELDS} == {
            name: INCA[key] for name, key in FIELDS.items()
        }
        assert [values[name] for name in MODEL_ONLY] == [plain[name] for name in MODEL_ONLY]
        assert plain["native_wind_gust_speed"] == 9.0
        assert plain["native_precipitation"] == pytest.approx(0.3)

    @pytest.mark.parametrize("model", MODELS)
    @pytest.mark.parametrize("name", FIELDS)
    def test_single_null_field_falls_back_alone(self, model, name):
        plain = _values(_entity(model))
        full = _values(_entity(model, location=_location()))
        values = _values(_entity(model, location=_location({**INCA, FIELDS[name]: None})))
        assert values == {**full, name: plain[name]}

    def test_fields_without_a_model_value_stay_empty(self):
        location = _location({**INCA, "TP": None, "PRED": None})
        assert _entity(NWP, location=location).native_dew_point is None
        assert _entity(NOWCAST, location=location).native_pressure is None

    def test_zero_is_a_value(self):
        zero = {**INCA, "TL": 0.0, "TP": 0.0, "RF": 0, "FF": 0.0, "DD": 0}
        values = _values(_entity(location=_location(zero)))
        assert [values[n] for n in FIELDS if n != "native_pressure"] == [0, 0, 0, 0, 0]

    @pytest.mark.parametrize("model", MODELS)
    @pytest.mark.parametrize("location", [
        pytest.param(None, id="option_off"),
        pytest.param(_location({}), id="stale"),
        pytest.param(_location(None, ok=False, analysis_time=None), id="never_loaded"),
        pytest.param(_location(INCA, ok=False), id="failed_with_old_data"),
    ])
    def test_without_fresh_record_everything_comes_from_the_model(self, model, location):
        ent = _entity(model, location=location)
        assert _values(ent) == _values(_entity(model))
        assert ent.native_temperature == 6.0
        assert ent.native_dew_point is None
        assert ent.extra_state_attributes == {"current_source": "model"}


class TestSourceAttributes:
    def test_inca(self):
        assert _entity(location=_location()).extra_state_attributes == {
            "current_source": "inca",
            "current_analysis_time": "2026-12-19T11:00:00+00:00",
        }

    def test_tawes(self):
        assert _entity(station=_coord(TAWES)).extra_state_attributes == {
            "current_source": "tawes"
        }


class TestWithStation:
    """INCA springt nicht für die Station ein, auch nicht bei einem Ausfall."""

    @pytest.mark.parametrize("model", MODELS)
    @pytest.mark.parametrize(("data", "ok", "source"), [
        (TAWES, True, "tawes"),
        ({**TAWES, "TL": None}, True, "tawes"),
        ({}, True, "model"),
        (None, False, "model"),
        (TAWES, False, "model"),
    ])
    def test_location_record_changes_nothing(self, model, data, ok, source):
        station = _coord(data, ok)
        without = _entity(model, station=station)
        ent = _entity(model, station=station, location=_location())
        assert _values(ent) == _values(without)
        assert ent.condition == without.condition
        assert ent.native_temperature == (4.0 if source == "tawes" and data["TL"] else 6.0)
        assert ent.extra_state_attributes == {"current_source": source}

    async def test_no_listener_on_the_location(self):
        location = _location()
        await _entity(station=_coord(TAWES), location=location).async_added_to_hass()
        location.async_add_listener.assert_not_called()


class TestConditionAndForecast:
    @pytest.mark.parametrize("model", MODELS)
    def test_condition_never_takes_the_station_path(self, model):
        # Feuchte 99 % bei 0,5 m/s wäre auf dem Stationspfad Nebel
        ent = _entity(model, location=_location())
        with patch.object(ent, "_condition_from_tawes") as from_tawes:
            assert ent.condition == _entity(model).condition
        from_tawes.assert_not_called()
        assert ent.condition not in (None, "fog")

    @pytest.mark.parametrize("model", MODELS)
    @pytest.mark.parametrize("alignment", [False, True])
    def test_forecast_is_unchanged(self, model, alignment):
        ent = _entity(model, location=_location(), alignment_enabled=alignment)
        plain = _entity(model, alignment_enabled=alignment)
        plain.coordinator = ent.coordinator
        hourly = ent._build_hourly_forecasts()
        assert hourly and hourly == plain._build_hourly_forecasts()
        assert ent._build_daily_forecasts() == plain._build_daily_forecasts()
        assert ent.current_alignment() is None


def _real_location():
    """Echter Koordinator ohne __init__, wie in test_location_current."""
    coord = GeoSphereLocationCurrentCoordinator.__new__(GeoSphereLocationCurrentCoordinator)
    _BaseCoordinator.__init__(coord, hass=MagicMock())
    coord._last_good_data = None
    coord._retry_init(INCA_MAX_CACHE_AGE)
    coord._api = MagicMock()
    coord.lat, coord.lon = 48.2, 16.37
    return coord


async def _refresh(coord, result, now=NOW):
    """Ein Lauf; benachrichtigt wird nur, wenn auch Home Assistant es täte (conftest)."""
    coord._api.get_current_location = AsyncMock(
        **({"side_effect": result} if isinstance(result, Exception) else {"return_value": result})
    )
    with patch("homeassistant.util.dt.utcnow", return_value=now):
        await coord.async_refresh()


def _reading(analysis_time):
    return {"analysis_time": analysis_time, "record": INCA}


INCA_H10 = (-1.5, "inca", "2026-12-19T10:00:00+00:00")
INCA_H11 = (-1.5, "inca", "2026-12-19T11:00:00+00:00")
MODEL = (6.0, "model", None)


class TestUpdates:
    async def _tracked(self, coord):
        """Entität, die jeden geschriebenen Zustand und ihre Abmeldungen festhält."""
        ent = _entity(location=coord)
        written, removers = [], []
        ent.async_write_ha_state = lambda: written.append((
            ent.native_temperature,
            ent.extra_state_attributes["current_source"],
            ent.extra_state_attributes.get("current_analysis_time"),
        ))
        ent.async_on_remove = removers.append
        ent._push_forecast_listeners = MagicMock()
        await ent.async_added_to_hass()
        return ent, written, removers

    async def test_one_listener_without_forecast_push(self):
        coord = _real_location()
        ent, written, removers = await self._tracked(coord)
        await _refresh(coord, _reading(H11))
        assert written == [INCA_H11]
        ent._push_forecast_listeners.assert_not_called()
        for remove in removers:
            remove()
        await _refresh(coord, _reading(H11))
        assert len(written) == 1

    async def test_new_analysis_with_equal_values_updates_the_time(self):
        coord = _real_location()
        _, written, _ = await self._tracked(coord)
        await _refresh(coord, _reading(H10))
        await _refresh(coord, _reading(H11))
        assert written == [INCA_H10, INCA_H11]

    @pytest.mark.parametrize("result", [
        pytest.param({"analysis_time": None, "record": {}}, id="empty_window"),
        pytest.param(_reading(NOW - timedelta(hours=6)), id="too_old"),
    ])
    async def test_fresh_stale_fresh(self, result):
        coord = _real_location()
        _, written, _ = await self._tracked(coord)
        for step in (_reading(H11), result, _reading(H11)):
            await _refresh(coord, step)
        assert written == [INCA_H11, MODEL, INCA_H11]

    async def test_failure_serves_the_cache_then_the_model_then_recovers(self):
        coord = _real_location()
        _, written, _ = await self._tracked(coord)
        await _refresh(coord, _reading(H11))
        down = GeoSphereApiError("down")
        await _refresh(coord, down, NOW + timedelta(minutes=15))
        later = NOW + timedelta(hours=4)
        await _refresh(coord, down, later)
        assert coord.data == INCA  # alte Daten stehen noch im Koordinator
        await _refresh(coord, _reading(H11 + timedelta(hours=4)), later)
        assert written == [
            INCA_H11, INCA_H11, MODEL, (-1.5, "inca", "2026-12-19T15:00:00+00:00"),
        ]

    async def test_outside_the_domain(self):
        coord = _real_location()
        _, written, _ = await self._tracked(coord)
        await _refresh(coord, _reading(H11))
        await _refresh(coord, GeoSphereOutOfDomainError("outside"))
        assert coord.data == INCA
        assert written == [INCA_H11, MODEL]


class TestSetup:
    @staticmethod
    async def _setup(coordinators):
        coordinators[DATA_FORECASTS] = {
            model: _coord([_step(model, 0)]) for model in MODELS
        }
        hass = MagicMock()
        entry = MagicMock(entry_id="e", title="Wien", options={}, data={
            CONF_LATITUDE: 48.2, CONF_LONGITUDE: 16.37, CONF_FORECAST_MODELS: MODELS,
        })
        entry.runtime_data = GeoSphereRuntimeData(**coordinators)
        add_entities = MagicMock()
        await async_setup_entry(hass, entry, add_entities)
        return add_entities.call_args[0][0]

    async def test_every_entity_uses_the_location(self):
        entities = await self._setup({DATA_LOCATION_CURRENT: _location()})
        assert [e._model for e in entities] == MODELS
        assert {e.native_temperature for e in entities} == {-1.5}
        assert {e.extra_state_attributes["current_source"] for e in entities} == {"inca"}

    async def test_station_wins(self):
        entities = await self._setup(
            {DATA_CURRENT: _coord(TAWES), DATA_LOCATION_CURRENT: _location()}
        )
        assert {e.native_temperature for e in entities} == {4.0}

    async def test_without_location_coordinator(self):
        entities = await self._setup({})
        assert {e.extra_state_attributes["current_source"] for e in entities} == {"model"}
