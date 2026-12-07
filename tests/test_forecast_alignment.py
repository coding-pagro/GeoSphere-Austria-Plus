"""Tests für die experimentelle Angleichung der Temperaturvorhersage (#92)."""
import math
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.geosphere_austria_plus import weather as weather_module
from custom_components.geosphere_austria_plus.api import GeoSphereApiError
from custom_components.geosphere_austria_plus.config_flow import (
    GeoSphereOptionsFlowHandler,
    _parse_user_input,
)
from custom_components.geosphere_austria_plus.const import (
    ALIGNMENT_MAX_OFFSET,
    ALIGNMENT_PUSH_INTERVAL,
    ALIGNMENT_TAU_HOURS,
    ALIGNMENT_TAWES_HOLD,
    CONF_FORECAST_ALIGNMENT,
    CONF_FORECAST_MODELS,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_NAME,
    CONF_REFERENCE_SENSOR,
    CONF_STATION_ID,
    DOMAIN,
)
from custom_components.geosphere_austria_plus.coordinator import (
    GeoSphereForecastCoordinator,
)
from custom_components.geosphere_austria_plus.forecast_alignment import (
    Alignment,
    apply_alignment,
    compute_alignment,
    decay_weight,
    interpolate,
    parse_time,
    temperature_series,
)
from custom_components.geosphere_austria_plus.weather import GeoSphereWeatherEntity

T0 = datetime(2026, 12, 5, 6, 0, tzinfo=timezone.utc)
_SENSOR = "sensor.aussen"


def _iso(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def _hourly(start: datetime, temps: list[float]) -> list[dict]:
    return [
        {"datetime": _iso(start + timedelta(hours=i)), "t2m": t, "rain_acc": 0.0,
         "snow_acc": 0.0, "tcc": 0.0, "u10m": 0.0, "v10m": 0.0}
        for i, t in enumerate(temps)
    ]


# ---------------------------------------------------------------------------
# Reine Funktionen
# ---------------------------------------------------------------------------

class TestPureFunctions:
    def test_parse_time_accepts_z_and_rejects_naive(self):
        assert parse_time("2026-12-05T06:00Z") == T0
        assert parse_time("2026-12-05T06:00") is None
        assert parse_time("kaputt") is None
        assert parse_time(None) is None

    def test_temperature_series_sorts_and_skips_invalid(self):
        entries = [
            {"datetime": _iso(T0 + timedelta(hours=1)), "t2m": 2.0},
            {"datetime": _iso(T0), "t2m": 1.0},
            {"datetime": _iso(T0 + timedelta(hours=2)), "t2m": None},
            {"t2m": 5.0},
        ]
        assert temperature_series(entries) == [
            (T0, 1.0), (T0 + timedelta(hours=1), 2.0)
        ]
        assert temperature_series(None) == []

    def test_interpolate_linear_and_outside(self):
        series = [(T0, 0.0), (T0 + timedelta(hours=1), 6.0)]
        assert interpolate(series, T0 + timedelta(minutes=30)) == pytest.approx(3.0)
        assert interpolate(series, T0) == 0.0
        assert interpolate(series, T0 + timedelta(hours=1)) == 6.0
        assert interpolate(series, T0 - timedelta(minutes=1)) is None
        assert interpolate(series, T0 + timedelta(hours=2)) is None
        assert interpolate([], T0) is None

    def test_interpolate_edge_tolerance_uses_edge_value(self):
        series = [(T0, 0.0), (T0 + timedelta(hours=1), 6.0)]
        tol = timedelta(minutes=60)
        assert interpolate(series, T0 - timedelta(minutes=20), tol) == 0.0
        assert interpolate(series, T0 + timedelta(minutes=90), tol) == 6.0
        assert interpolate(series, T0 - timedelta(minutes=61), tol) is None

    def test_interpolate_single_point_and_duplicate_timestamp(self):
        assert interpolate([(T0, 4.0)], T0) == 4.0
        # Doppelter Zeitstempel: kein Teilen durch null, der erste Wert gilt
        assert interpolate([(T0, 1.0), (T0, 3.0)], T0) == 1.0

    def test_apply_alignment_passes_invalid_entries_through(self):
        broken = {"datetime": "kaputt", "t2m": 1.0}
        no_temp = {"datetime": _iso(T0), "t2m": None}
        al = Alignment(offset=2.0, measured=2.0, model=0.0, reference_time=T0, source="sensor")
        out = apply_alignment([broken, no_temp, *_hourly(T0, [0.0])], al, 12.0)
        assert out[0] is broken and out[1] is no_temp
        assert out[2]["t2m"] == 2.0

    @pytest.mark.parametrize("measured, expected", [(-0.9, 7.5), (-10.4, -2.0)])
    def test_compute_alignment_positive_and_negative(self, measured, expected):
        series = [(T0, -8.4), (T0 + timedelta(hours=1), -8.0)]
        al = compute_alignment(measured, T0, series, "sensor", ALIGNMENT_MAX_OFFSET)
        assert al is not None
        assert al.offset == pytest.approx(expected)
        assert al.model == pytest.approx(-8.4)
        assert al.source == "sensor"

    def test_compute_alignment_clamps_offset(self):
        series = [(T0, -20.0), (T0 + timedelta(hours=1), -20.0)]
        al = compute_alignment(5.0, T0, series, "tawes", ALIGNMENT_MAX_OFFSET)
        assert al is not None and al.offset == ALIGNMENT_MAX_OFFSET

    def test_compute_alignment_none_when_not_covered(self):
        series = [(T0, 0.0)]
        assert compute_alignment(1.0, T0 + timedelta(hours=3), series, "x", 10) is None

    def test_decay_weight(self):
        assert decay_weight(timedelta(0), 12) == 1.0
        assert decay_weight(timedelta(hours=-2), 12) == 1.0
        assert decay_weight(timedelta(hours=12), 12) == pytest.approx(math.exp(-1))
        assert decay_weight(timedelta(hours=1), 0) == 0.0

    def test_apply_alignment_decays_with_lead(self):
        entries = _hourly(T0, [0.0] * 25)
        al = Alignment(offset=6.0, measured=6.0, model=0.0, reference_time=T0, source="sensor")
        out = apply_alignment(entries, al, 12.0)
        assert out[0]["t2m"] == 6.0
        assert out[12]["t2m"] == round(6.0 * math.exp(-1), 1)
        assert out[24]["t2m"] == round(6.0 * math.exp(-2), 1)
        # Original bleibt unverändert
        assert entries[0]["t2m"] == 0.0

    def test_apply_alignment_without_alignment_returns_same_list(self):
        entries = _hourly(T0, [1.0, 2.0])
        assert apply_alignment(entries, None, 12.0) is entries
        zero = Alignment(0.0, 1.0, 1.0, T0, "tawes")
        assert apply_alignment(entries, zero, 12.0) is entries


# ---------------------------------------------------------------------------
# Wetterentität
# ---------------------------------------------------------------------------

# Feste Uhr für die Entitätstests: Sonst rechnen Test und Code über einen
# Stunden- oder Tageswechsel hinweg mit verschiedenen Zeiten.
_NOW = datetime(2026, 12, 5, 10, 20, tzinfo=timezone.utc)


class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return _NOW if tz is not None else _NOW.replace(tzinfo=None)


@pytest.fixture(autouse=True)
def _frozen_clock():
    with patch.object(weather_module, "datetime", _FrozenDatetime):
        yield


def _now_hour() -> datetime:
    return _NOW.replace(minute=0, second=0, microsecond=0)


def _coord(data, station_forecast=None):
    coord = MagicMock()
    coord.data = data
    coord.last_update_success = True
    coord.station_forecast = station_forecast
    return coord


def _sensor_state(value, unit="°C", age_min=5.0):
    reported = _NOW - timedelta(minutes=age_min)
    return SimpleNamespace(
        state=str(value),
        attributes={"unit_of_measurement": unit},
        last_reported=reported,
        last_updated=reported,
    )


def _entity(
    forecast_data,
    *,
    current=None,
    station_forecast=None,
    sensor_state=None,
    enabled=True,
    sensor=_SENSOR,
    model="nwp-v2-1h-1km",
):
    current_coord = _coord(current) if current is not None else None
    ent = GeoSphereWeatherEntity(
        current_coordinator=current_coord,
        forecast_coordinator=_coord(forecast_data, station_forecast),
        entry_id="e",
        model=model,
        location_name="Test",
        lon=15.6,
        lat=48.2,
        alignment_enabled=enabled,
        reference_sensor=sensor,
    )
    ent.hass = MagicMock()
    ent.hass.states.get.side_effect = (
        lambda eid: sensor_state if eid == _SENSOR else None
    )
    return ent


def _tawes(tl, minutes_ago=10.0):
    t = _NOW - timedelta(minutes=minutes_ago)
    return {"TL": tl, "_time": _iso(t), "_lat": 48.2, "_lon": 15.6}


class TestEntityReferenceSelection:
    def test_sensor_only(self):
        start = _now_hour() - timedelta(hours=1)
        ent = _entity(_hourly(start, [-8.0] * 30), sensor_state=_sensor_state(-1.0))
        al = ent.current_alignment()
        assert al is not None and al.source == "sensor"
        assert al.offset == pytest.approx(7.0)

    def test_tawes_only_uses_station_point_series(self):
        start = _now_hour() - timedelta(hours=1)
        home = _hourly(start, [-8.0] * 30)
        station = _hourly(start, [-6.0] * 30)
        ent = _entity(home, current=_tawes(-2.0), station_forecast=station, sensor=None)
        al = ent.current_alignment()
        assert al is not None and al.source == "tawes"
        # Versatz am Stationspunkt (−2 − (−6)), nicht am Standort
        assert al.offset == pytest.approx(4.0)
        hourly = ent._build_hourly_forecasts()
        assert hourly[0]["native_temperature"] == pytest.approx(-4.0, abs=0.2)

    def test_both_sensor_wins(self):
        start = _now_hour() - timedelta(hours=1)
        ent = _entity(
            _hourly(start, [-8.0] * 30),
            current=_tawes(-2.0),
            station_forecast=_hourly(start, [-6.0] * 30),
            sensor_state=_sensor_state(-1.0),
        )
        assert ent.current_alignment().source == "sensor"

    @pytest.mark.parametrize(
        "state",
        [
            SimpleNamespace(state="unavailable", attributes={}, last_reported=None),
            SimpleNamespace(state="unknown", attributes={}, last_reported=None),
            _sensor_state(-1.0, age_min=150),
            _sensor_state(80.0),
            _sensor_state("abc"),
            _sensor_state(-1.0, unit="%"),
            None,
        ],
        ids=["unavailable", "unknown", "stale", "implausible", "not-a-number", "wrong-unit", "missing"],
    )
    def test_invalid_sensor_falls_back_to_tawes(self, state):
        start = _now_hour() - timedelta(hours=1)
        ent = _entity(
            _hourly(start, [-8.0] * 30),
            current=_tawes(-2.0),
            station_forecast=_hourly(start, [-6.0] * 30),
            sensor_state=state,
        )
        al = ent.current_alignment()
        assert al is not None and al.source == "tawes"

    def test_unchanged_sensor_stays_valid_and_refers_to_now(self):
        """Sensor meldet nur bei Änderung: 45 min alter Stand gilt, Bezug ist jetzt."""
        start = _now_hour() - timedelta(hours=3)
        ent = _entity(
            _hourly(start, [-8.0] * 30),
            current=_tawes(-2.0),
            station_forecast=_hourly(start, [-6.0] * 30),
            sensor_state=_sensor_state(-1.0, age_min=45),
        )
        al = ent.current_alignment()
        assert al is not None and al.source == "sensor"
        assert al.reference_time == _NOW

    def test_tawes_gap_holds_last_alignment(self):
        """Ein Zyklus ohne TL: der letzte Versatz gilt weiter."""
        start = _now_hour() - timedelta(hours=1)
        ent = _entity(
            _hourly(start, [-8.0] * 30),
            current=_tawes(-2.0),
            station_forecast=_hourly(start, [-6.0] * 30),
            sensor=None,
        )
        first = ent.current_alignment()
        assert first is not None and first.offset == pytest.approx(4.0)
        ent._current_coordinator.data = {**_tawes(None, minutes_ago=0.0)}
        assert ent.current_alignment() is first

    def test_tawes_hold_expires(self):
        start = _now_hour() - timedelta(hours=1)
        ent = _entity(
            _hourly(start, [-8.0] * 30),
            current=_tawes(None),
            station_forecast=_hourly(start, [-6.0] * 30),
            sensor=None,
        )
        ent._last_tawes_alignment = Alignment(
            offset=4.0, measured=-2.0, model=-6.0, source="tawes",
            reference_time=_NOW - timedelta(minutes=ALIGNMENT_TAWES_HOLD + 1),
        )
        assert ent.current_alignment() is None
        assert ent._last_tawes_alignment is None

    def test_tawes_hold_dropped_when_coordinator_failed(self):
        start = _now_hour() - timedelta(hours=1)
        ent = _entity(
            _hourly(start, [-8.0] * 30),
            current=_tawes(-2.0),
            station_forecast=_hourly(start, [-6.0] * 30),
            sensor=None,
        )
        assert ent.current_alignment() is not None
        ent._current_coordinator.last_update_success = False
        assert ent.current_alignment() is None

    def test_fahrenheit_sensor_converted(self):
        start = _now_hour() - timedelta(hours=1)
        ent = _entity(_hourly(start, [-8.0] * 30), sensor_state=_sensor_state(30.2, unit="°F"))
        al = ent.current_alignment()
        assert al.measured == pytest.approx(-1.0)
        assert al.offset == pytest.approx(7.0)

    def test_kelvin_sensor_converted(self):
        start = _now_hour() - timedelta(hours=1)
        ent = _entity(_hourly(start, [-8.0] * 30), sensor_state=_sensor_state(272.15, unit="K"))
        assert ent.current_alignment().measured == pytest.approx(-1.0)

    def test_sensor_without_timestamp_ignored(self):
        start = _now_hour() - timedelta(hours=1)
        state = SimpleNamespace(
            state="-1.0", attributes={"unit_of_measurement": "°C"},
            last_reported=None, last_updated=None,
        )
        ent = _entity(_hourly(start, [-8.0] * 30), sensor_state=state)
        assert ent.current_alignment() is None

    def test_no_reference_leaves_forecast_unchanged(self):
        start = _now_hour() - timedelta(hours=1)
        data = _hourly(start, [-8.0] * 30)
        ent = _entity(data, sensor=None)
        assert ent.current_alignment() is None
        assert ent._aligned_forecast() is data

    def test_disabled_ignores_sensor(self):
        start = _now_hour() - timedelta(hours=1)
        data = _hourly(start, [-8.0] * 30)
        ent = _entity(data, sensor_state=_sensor_state(-1.0), enabled=False)
        assert ent.current_alignment() is None
        assert ent._aligned_forecast() is data

    def test_stale_tawes_ignored(self):
        """TAWES-Koordinator fehlgeschlagen → _valid_data liefert nichts → keine Angleichung."""
        start = _now_hour() - timedelta(hours=1)
        ent = _entity(
            _hourly(start, [-8.0] * 30),
            current=_tawes(-2.0),
            station_forecast=_hourly(start, [-6.0] * 30),
            sensor=None,
        )
        ent._current_coordinator.last_update_success = False
        assert ent.current_alignment() is None

    def test_tawes_without_time_or_station_series_ignored(self):
        start = _now_hour() - timedelta(hours=1)
        tawes = _tawes(-2.0)
        del tawes["_time"]
        ent = _entity(_hourly(start, [-8.0] * 30), current=tawes,
                      station_forecast=_hourly(start, [-6.0] * 30), sensor=None)
        assert ent.current_alignment() is None
        ent2 = _entity(_hourly(start, [-8.0] * 30), current=_tawes(-2.0),
                       station_forecast=None, sensor=None)
        assert ent2.current_alignment() is None


class TestEntityForecasts:
    def test_hourly_offset_decays(self):
        start = _now_hour() - timedelta(hours=1)
        ent = _entity(_hourly(start, [-8.0] * 40), sensor_state=_sensor_state(-2.0))
        hourly = ent._build_hourly_forecasts()
        temps = [f["native_temperature"] for f in hourly]
        # Erste Stunde fast voll angeglichen, danach abklingend Richtung Modell
        assert temps[0] > -3.0
        assert temps == sorted(temps, reverse=True)
        assert temps[-1] < -6.5

    def test_daily_extremes_use_aligned_hours(self):
        start = _now_hour() - timedelta(hours=1)
        raw = _hourly(start, [-8.0] * 60)
        ent = _entity(raw, sensor_state=_sensor_state(-2.0))
        ent_raw = _entity(raw, sensor_state=_sensor_state(-2.0), enabled=False)
        daily = ent._build_daily_forecasts()
        daily_raw = ent_raw._build_daily_forecasts()
        assert daily[0]["native_temperature"] > daily_raw[0]["native_temperature"]
        assert daily_raw[0]["native_temperature"] == -8.0

    def test_diagnostics_snapshot(self):
        start = _now_hour() - timedelta(hours=1)
        ent = _entity(_hourly(start, [-8.0] * 30), sensor_state=_sensor_state(-1.0))
        diag = ent.alignment_diagnostics()
        assert diag["enabled"] is True
        assert diag["source"] == "sensor"
        assert diag["offset"] == pytest.approx(7.0)
        assert diag["model"] == pytest.approx(-8.0)
        assert diag["tau_hours"] == ALIGNMENT_TAU_HOURS
        assert "reference_time" in diag

    def test_diagnostics_without_reference(self):
        ent = _entity([], sensor=None)
        assert ent.alignment_diagnostics() == {
            "enabled": True,
            "reference_sensor_configured": False,
            "source": None,
        }


class TestEntityListeners:
    @pytest.mark.asyncio
    async def test_tawes_update_pushes_forecast_when_enabled(self):
        ent = _entity([], current=_tawes(-2.0), sensor=None)
        await ent.async_added_to_hass()
        ent._current_coordinator.async_add_listener.assert_called_once_with(
            ent._handle_secondary_update
        )

    @pytest.mark.asyncio
    async def test_reference_sensor_is_tracked(self):
        ent = _entity([])
        with patch.object(weather_module, "async_track_state_change_event") as track:
            await ent.async_added_to_hass()
        track.assert_called_once_with(
            ent.hass, [_SENSOR], ent._handle_reference_sensor_change
        )

    @pytest.mark.asyncio
    async def test_no_tracking_when_disabled(self):
        ent = _entity([], enabled=False)
        with patch.object(weather_module, "async_track_state_change_event") as track:
            await ent.async_added_to_hass()
        track.assert_not_called()

    def test_sensor_push_throttled(self):
        ent = _entity([])
        ent._push_forecast_listeners = MagicMock()
        with patch.object(weather_module, "async_call_later") as later:
            later.return_value = MagicMock()
            ent._handle_reference_sensor_change(MagicMock())
            ent._handle_reference_sensor_change(MagicMock())
            ent._handle_reference_sensor_change(MagicMock())
        # Erste Änderung sofort, die weiteren als eine nachlaufende Aktualisierung
        ent._push_forecast_listeners.assert_called_once()
        later.assert_called_once()
        delay = later.call_args.args[1]
        assert 0 < delay <= ALIGNMENT_PUSH_INTERVAL * 60
        # Nachlaufender Push feuert und gibt die Drossel wieder frei
        later.call_args.args[2](None)
        assert ent._push_forecast_listeners.call_count == 2
        assert ent._cancel_alignment_push is None

    def test_pending_push_cancelled_on_removal(self):
        ent = _entity([])
        ent._cancel_pending_alignment_push()  # ohne geplanten Push: kein Fehler
        cancel = MagicMock()
        ent._cancel_alignment_push = cancel
        ent._cancel_pending_alignment_push()
        cancel.assert_called_once()
        assert ent._cancel_alignment_push is None


# ---------------------------------------------------------------------------
# Koordinator: Vorhersage am Stationspunkt
# ---------------------------------------------------------------------------

def _forecast_coord(station_point):
    from custom_components.geosphere_austria_plus.coordinator import (
        DataUpdateCoordinator,
    )
    coord = GeoSphereForecastCoordinator.__new__(GeoSphereForecastCoordinator)
    DataUpdateCoordinator.__init__(coord, hass=MagicMock())
    coord.lat, coord.lon, coord.model = 48.2, 15.6, "nwp-v2-1h-1km"
    coord._station_point = station_point
    coord.station_forecast = None
    coord._api = MagicMock()
    return coord


class TestStationForecast:
    @pytest.mark.asyncio
    async def test_fetches_station_point(self):
        coord = _forecast_coord(lambda: (48.3, 15.7))
        station = [{"t2m": -6.0}]
        coord._api.get_forecast = AsyncMock(return_value=station)
        await coord._update_station_forecast([{"t2m": -8.0}])
        coord._api.get_forecast.assert_awaited_once_with(48.3, 15.7, "nwp-v2-1h-1km")
        assert coord.station_forecast == station

    @pytest.mark.asyncio
    async def test_same_point_reuses_home_forecast(self):
        coord = _forecast_coord(lambda: (48.201, 15.601))
        coord._api.get_forecast = AsyncMock()
        home = [{"t2m": -8.0}]
        await coord._update_station_forecast(home)
        coord._api.get_forecast.assert_not_awaited()
        assert coord.station_forecast is home

    @pytest.mark.asyncio
    async def test_failure_keeps_previous_series(self):
        coord = _forecast_coord(lambda: (48.3, 15.7))
        coord.station_forecast = [{"t2m": -5.0}]
        coord._api.get_forecast = AsyncMock(side_effect=GeoSphereApiError("500"))
        await coord._update_station_forecast([])
        assert coord.station_forecast == [{"t2m": -5.0}]

    @pytest.mark.asyncio
    async def test_update_fetches_home_and_station_together(self):
        """Der Hauptabruf holt beide Punkte in einem Lauf, ohne zweiten Abruf danach."""
        coord = _forecast_coord(lambda: (48.3, 15.7))
        coord._retry_on_success = MagicMock()
        home, station = [{"t2m": -8.0}], [{"t2m": -6.0}]
        coord._api.get_forecast = AsyncMock(
            side_effect=lambda lat, lon, model: home if lat == 48.2 else station
        )
        assert await coord._async_update_data() is home
        assert coord.station_forecast is station
        assert coord._api.get_forecast.await_count == 2

    @pytest.mark.asyncio
    async def test_update_survives_station_failure(self):
        coord = _forecast_coord(lambda: (48.3, 15.7))
        coord._retry_on_success = MagicMock()
        home = [{"t2m": -8.0}]

        async def _get(lat, lon, model):
            if lat == 48.2:
                return home
            raise TypeError("kaputt")

        coord._api.get_forecast = _get
        assert await coord._async_update_data() is home
        assert coord.station_forecast is None
        assert coord._station_forecast_stale is True

    @pytest.mark.asyncio
    async def test_unexpected_error_does_not_propagate(self):
        """Auch eine unerwartete Antwortform lässt die Hauptvorhersage gültig."""
        coord = _forecast_coord(lambda: (48.3, 15.7))
        coord.station_forecast = [{"t2m": -5.0}]
        coord._api.get_forecast = AsyncMock(side_effect=TypeError("kaputt"))
        await coord._update_station_forecast([])
        assert coord.station_forecast == [{"t2m": -5.0}]
        assert coord._station_forecast_stale is True

    @pytest.mark.asyncio
    async def test_no_station_point_clears_series(self):
        coord = _forecast_coord(lambda: None)
        coord.station_forecast = [{"t2m": -5.0}]
        await coord._update_station_forecast([])
        assert coord.station_forecast is None
        assert coord._station_forecast_stale is True

    @pytest.mark.asyncio
    async def test_retry_fetches_missing_series_and_notifies(self):
        """TAWES hatte beim Start keine Daten: Reihe wird nachgeholt."""
        point: list = [None]
        coord = _forecast_coord(lambda: point[0])
        home = [{"t2m": -8.0}]
        coord.data, coord.last_update_success = home, True
        coord.async_update_listeners = MagicMock()
        station = [{"t2m": -6.0}]
        coord._api.get_forecast = AsyncMock(return_value=station)
        await coord._update_station_forecast(home)
        assert coord._station_forecast_stale is True

        point[0] = (48.3, 15.7)
        await coord.async_retry_station_forecast()
        assert coord.station_forecast == station
        assert coord._station_forecast_stale is False
        coord.async_update_listeners.assert_called_once()

        # Aktuelle Reihe: kein weiterer Abruf
        await coord.async_retry_station_forecast()
        coord._api.get_forecast.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_retry_after_failed_fetch(self):
        coord = _forecast_coord(lambda: (48.3, 15.7))
        coord.data, coord.last_update_success = [{"t2m": -8.0}], True
        coord.async_update_listeners = MagicMock()
        coord._api.get_forecast = AsyncMock(side_effect=GeoSphereApiError("500"))
        await coord._update_station_forecast(coord.data)
        await coord.async_retry_station_forecast()
        coord.async_update_listeners.assert_not_called()
        coord._api.get_forecast = AsyncMock(return_value=[{"t2m": -6.0}])
        await coord.async_retry_station_forecast()
        assert coord.station_forecast == [{"t2m": -6.0}]
        coord.async_update_listeners.assert_called_once()

    @pytest.mark.asyncio
    async def test_retry_skipped_while_main_forecast_failed(self):
        coord = _forecast_coord(lambda: (48.3, 15.7))
        coord.data, coord.last_update_success = [{"t2m": -8.0}], False
        coord._station_forecast_stale = True
        coord._api.get_forecast = AsyncMock()
        await coord.async_retry_station_forecast()
        coord._api.get_forecast.assert_not_awaited()

    def test_tawes_listener_retries_only_stale_coordinators(self):
        from custom_components.geosphere_austria_plus import _station_forecast_retrier
        stale, fresh = MagicMock(), MagicMock()
        stale._station_forecast_stale = True
        stale.async_retry_station_forecast = MagicMock(return_value="coro")
        fresh._station_forecast_stale = False
        hass = MagicMock()
        _station_forecast_retrier(hass, {"a": stale, "b": fresh})()
        hass.async_create_task.assert_called_once_with("coro")
        fresh.async_retry_station_forecast.assert_not_called()

    @pytest.mark.asyncio
    async def test_without_getter_no_station_series(self):
        coord = _forecast_coord(None)
        coord._api.get_forecast = AsyncMock()
        await coord._update_station_forecast([])
        coord._api.get_forecast.assert_not_awaited()
        assert coord.station_forecast is None


# ---------------------------------------------------------------------------
# Konfiguration
# ---------------------------------------------------------------------------

_BASE_INPUT = {
    CONF_NAME: "Zuhause",
    CONF_LATITUDE: 48.2,
    CONF_LONGITUDE: 15.6,
    CONF_STATION_ID: "",
    CONF_FORECAST_MODELS: ["nwp-v2-1h-1km"],
}


class TestConfigInput:
    def test_defaults_off_without_sensor(self):
        data = _parse_user_input(dict(_BASE_INPUT), "x")
        assert data[CONF_FORECAST_ALIGNMENT] is False
        assert data[CONF_REFERENCE_SENSOR] is None

    def test_stores_sensor_and_toggle(self):
        data = _parse_user_input(
            {**_BASE_INPUT, CONF_FORECAST_ALIGNMENT: True, CONF_REFERENCE_SENSOR: _SENSOR},
            "x",
        )
        assert data[CONF_FORECAST_ALIGNMENT] is True
        assert data[CONF_REFERENCE_SENSOR] == _SENSOR

    @pytest.mark.asyncio
    async def test_options_flow_stores_alignment(self):
        fake = MagicMock()
        fake._stations = []
        fake.config_entry.title = "Zuhause"
        fake.async_create_entry = lambda title, data: {"type": "create_entry", "data": data}
        result = await GeoSphereOptionsFlowHandler.async_step_init(
            fake,
            {**_BASE_INPUT, CONF_FORECAST_ALIGNMENT: True, CONF_REFERENCE_SENSOR: ""},
        )
        assert result["data"][CONF_FORECAST_ALIGNMENT] is True
        assert result["data"][CONF_REFERENCE_SENSOR] is None


class TestSetupEntryPassesOptions:
    @pytest.mark.asyncio
    async def test_entities_receive_alignment_settings(self):
        fc = _coord([])
        coordinators = {"forecasts": {"nwp-v2-1h-1km": fc}}
        hass = MagicMock()
        hass.data = {DOMAIN: {"e": coordinators}}
        entry = MagicMock()
        entry.entry_id = "e"
        entry.title = "Zuhause"
        entry.data = {CONF_FORECAST_MODELS: ["nwp-v2-1h-1km"]}
        entry.options = {CONF_FORECAST_ALIGNMENT: True, CONF_REFERENCE_SENSOR: _SENSOR}
        added = []
        await weather_module.async_setup_entry(hass, entry, added.extend)
        assert added[0]._alignment_enabled is True
        assert added[0]._reference_sensor == _SENSOR
        assert coordinators["_weather_entities"] == added


# ---------------------------------------------------------------------------
# API, Setup und Diagnose
# ---------------------------------------------------------------------------

class TestTawesTimestamp:
    def test_last_timestamp_becomes_measurement_time(self):
        from custom_components.geosphere_austria_plus.api import GeoSphereApi
        api = GeoSphereApi(MagicMock())
        data = {
            "timestamps": ["2026-12-05T05:50+00:00", "2026-12-05T06:00+00:00"],
            "features": [{
                "geometry": {"coordinates": [15.6, 48.2, 270.0]},
                "properties": {"parameters": {"TL": {"data": [-2.3, -2.4]}}},
            }],
        }
        result = api._parse_station_geojson(data, "11389")
        assert result["_time"] == "2026-12-05T06:00+00:00"

    def test_no_timestamps_no_time_key(self):
        from custom_components.geosphere_austria_plus.api import GeoSphereApi
        api = GeoSphereApi(MagicMock())
        data = {"features": [{
            "geometry": {"coordinates": [15.6, 48.2, 270.0]},
            "properties": {"parameters": {}},
        }]}
        assert "_time" not in api._parse_station_geojson(data, "11389")


class TestStationPointGetter:
    def test_reads_station_coordinates(self):
        from custom_components.geosphere_austria_plus import _station_point_getter
        current = MagicMock()
        current.data = {"_lat": 48.2, "_lon": 15.6}
        assert _station_point_getter(current)() == (48.2, 15.6)

    def test_none_without_data(self):
        from custom_components.geosphere_austria_plus import _station_point_getter
        current = MagicMock()
        current.data = None
        assert _station_point_getter(current)() is None


class TestDiagnostics:
    @pytest.mark.asyncio
    async def test_alignment_section_per_model(self):
        from custom_components.geosphere_austria_plus.diagnostics import (
            async_get_config_entry_diagnostics,
        )
        start = _now_hour() - timedelta(hours=1)
        ent = _entity(_hourly(start, [-8.0] * 30), sensor_state=_sensor_state(-1.0))
        hass = MagicMock()
        hass.data = {DOMAIN: {"e": {"forecasts": {}, "_weather_entities": [ent]}}}
        entry = MagicMock()
        entry.entry_id = "e"
        entry.data, entry.options = {}, {}
        with patch(
            "custom_components.geosphere_austria_plus.diagnostics.async_redact_data",
            side_effect=lambda d, _k: d,
        ):
            diag = await async_get_config_entry_diagnostics(hass, entry)
        from custom_components.geosphere_austria_plus.diagnostics import (
            _coordinator_snapshot,
        )
        snapshot = _coordinator_snapshot(_coord([], station_forecast=[{}, {}]))
        assert snapshot["station_forecast_entries"] == 2
        section = diag["forecast_alignment"]["nwp-v2-1h-1km"]
        assert section["source"] == "sensor"
        assert section["offset"] == pytest.approx(7.0)
