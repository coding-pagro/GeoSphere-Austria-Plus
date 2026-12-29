"""Tests for GeoSphereWeatherEntity – condition derivation and forecast building."""
import math

import pytest
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from custom_components.geosphere_austria_plus.const import (
    CONF_FORECAST_MODELS,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_NAME,
    CONF_OPEN_METEO_FORECAST_DAYS,
)
from custom_components.geosphere_austria_plus import weather as weather_module
from custom_components.geosphere_austria_plus.daily_window import day_start, local_day
from custom_components.geosphere_austria_plus.weather import (
    GeoSphereWeatherEntity,
    _parse_dt,
    async_setup_entry,
)
from custom_components.geosphere_austria_plus.runtime import GeoSphereRuntimeData


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def current_coord():
    coord = MagicMock()
    coord.data = {}
    return coord


@pytest.fixture
def forecast_coord():
    coord = MagicMock()
    coord.data = []
    coord.async_request_refresh = AsyncMock()
    return coord


@pytest.fixture
def entity(current_coord, forecast_coord):
    return GeoSphereWeatherEntity(
        current_coordinator=current_coord,
        forecast_coordinator=forecast_coord,
        entry_id="test_entry",
        model="nwp-v2-1h-1km",
        location_name="WIEN HOHE WARTE",
        lon=16.37,
    )


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

def _future_entry(hours_ahead: float = 2, **overrides) -> dict:
    """Return a forecast dict for a point in the future (0: the running NWP hour)."""
    dt = datetime.now(timezone.utc) + timedelta(hours=hours_ahead)
    base = {
        "datetime": dt.isoformat(),
        "t2m": 15.0,
        "rain_acc": 0.0,
        "snow_acc": 0.0,
        "rh2m": 60.0,
        "u10m": 0.0,
        "v10m": 0.0,
        "tcc": 0.3,
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# Entity metadata
# ---------------------------------------------------------------------------

class TestEntityMetadata:
    def test_unique_id(self, entity):
        assert entity._attr_unique_id == "geosphere_plus_test_entry_nwp-v2-1h-1km"

    def test_name(self, entity):
        assert entity._attr_name == "NWP"

    def test_has_entity_name(self, entity):
        assert entity._attr_has_entity_name is True

    def test_device_info_set(self, entity):
        di = entity._attr_device_info
        assert di is not None
        assert di["identifiers"] == {("geosphere_austria_plus", "test_entry")}
        assert di["name"] == "WIEN HOHE WARTE"
        assert di["manufacturer"] == "GeoSphere Austria"
        assert di["entry_type"] == "service"


# ---------------------------------------------------------------------------
# Current weather properties
# ---------------------------------------------------------------------------

class TestCurrentProperties:
    def test_native_temperature(self, entity, current_coord):
        current_coord.data = {"TL": 18.5}
        assert entity.native_temperature == 18.5

    def test_native_temperature_missing(self, entity, current_coord):
        current_coord.data = {}
        assert entity.native_temperature is None

    def test_humidity(self, entity, current_coord):
        current_coord.data = {"RF": 72.0}
        assert entity.humidity == 72.0

    def test_pressure_prefers_pred(self, entity, current_coord):
        current_coord.data = {"PRED": 1013.0, "P": 1010.0}
        assert entity.native_pressure == 1013.0

    def test_pressure_falls_back_to_p(self, entity, current_coord):
        current_coord.data = {"P": 1010.0}
        assert entity.native_pressure == 1010.0

    def test_wind_speed(self, entity, current_coord):
        current_coord.data = {"FF": 3.5}
        assert entity.native_wind_speed == 3.5

    def test_wind_gust(self, entity, current_coord):
        current_coord.data = {"FFX": 8.0}
        assert entity.native_wind_gust_speed == 8.0

    def test_wind_bearing(self, entity, current_coord):
        current_coord.data = {"DD": 270.0}
        assert entity.wind_bearing == 270.0

    def test_dew_point(self, entity, current_coord):
        current_coord.data = {"TP": 5.0}
        assert entity.native_dew_point == 5.0

    def test_precipitation(self, entity, current_coord):
        current_coord.data = {"RR": 0.4}
        assert entity.native_precipitation == 0.4


# ---------------------------------------------------------------------------
# Condition derivation from TAWES data
# ---------------------------------------------------------------------------

@pytest.fixture
def sun_high(monkeypatch):
    """Sonne hoch genug, dass die TAWES-Sonnenscheindauer Bewölkung anzeigt."""
    monkeypatch.setattr(GeoSphereWeatherEntity, "_sunshine_is_measurable", lambda self: True)


@pytest.fixture
def sun_low(monkeypatch):
    """Sonne zu tief (Nacht oder Dämmerung): SO sagt nichts über Bewölkung."""
    monkeypatch.setattr(GeoSphereWeatherEntity, "_sunshine_is_measurable", lambda self: False)


@pytest.mark.usefixtures("sun_high")
class TestConditionDerivation:
    def _set(self, coord, **kwargs):
        defaults = {"RR": 0.0, "RF": 50.0, "FF": 2.0, "FFX": 3.0, "TL": 10.0, "TP": 8.0, "SO": 600}
        defaults.update(kwargs)
        coord.data = defaults

    def test_pouring_when_rr_above_heavy_threshold(self, entity, current_coord):
        self._set(current_coord, RR=1.5)
        assert entity.condition == "pouring"

    def test_rainy_when_rr_between_thresholds(self, entity, current_coord):
        self._set(current_coord, RR=0.5)
        assert entity.condition == "rainy"

    def test_rainy_boundary_just_met(self, entity, current_coord):
        # RR == 0.2 → "rainy"
        self._set(current_coord, RR=0.2)
        assert entity.condition == "rainy"

    def test_snowy_when_wet_bulb_below_snow_threshold(self, entity, current_coord):
        self._set(current_coord, RR=0.5, TL=-1.0, TP=-2.0)
        assert entity.condition == "snowy"

    def test_dry_air_above_freezing_gives_snowy(self, entity, current_coord):
        # T 2,5 °C, Taupunkt −6 °C: Tw ≈ −0,9 °C → Schnee trotz Plusgraden
        self._set(current_coord, RR=0.5, TL=2.5, TP=-6.0)
        assert entity.condition == "snowy"

    def test_heavy_precipitation_when_cold_stays_snowy(self, entity, current_coord):
        self._set(current_coord, RR=2.0, TL=-3.0, TP=-4.0)
        assert entity.condition == "snowy"

    def test_snowy_rainy_in_sleet_band(self, entity, current_coord):
        # gesättigt: Tw = T = 0,8 °C, zwischen 0,5 und 1,0 °C
        self._set(current_coord, RR=0.5, TL=0.8, TP=0.8)
        assert entity.condition == "snowy-rainy"

    def test_rain_above_sleet_band(self, entity, current_coord):
        self._set(current_coord, RR=0.5, TL=1.5, TP=1.5)
        assert entity.condition == "rainy"

    def test_wet_bulb_from_humidity_without_dew_point(self, entity, current_coord):
        self._set(current_coord, RR=0.5, TL=2.5, TP=None, RF=40.0)
        assert entity.condition == "snowy"

    def test_station_pressure_p_affects_wet_bulb_not_pred(self, entity, current_coord):
        # T 3 °C, TP −3 °C: auf 1013 hPa Tw ≈ 0,71 °C (Schneeregen),
        # auf 700 hPa (Bergstation) Tw ≈ 0,20 °C (Schnee). PRED bleibt außen vor.
        self._set(current_coord, RR=0.5, TL=3.0, TP=-3.0, P=1013.25, PRED=1013.25)
        assert entity.condition == "snowy-rainy"
        self._set(current_coord, RR=0.5, TL=3.0, TP=-3.0, P=700.0, PRED=1013.25)
        assert entity.condition == "snowy"

    def test_missing_temperature_gives_rain(self, entity, current_coord):
        self._set(current_coord, RR=1.5, TL=None, TP=None)
        assert entity.condition == "pouring"

    def test_missing_humidity_gives_rain(self, entity, current_coord):
        self._set(current_coord, RR=0.5, TL=-2.0, TP=None, RF=None)
        assert entity.condition == "rainy"

    def test_lying_snow_without_precipitation_is_not_snowy(self, entity, current_coord):
        self._set(current_coord, RR=0.0, TL=-2.0, TP=-3.0, SO=600, SCHNEE=13.0)
        assert entity.condition in ("sunny", "clear-night")

    def test_cold_but_below_precipitation_threshold_is_not_snowy(self, entity, current_coord):
        self._set(current_coord, RR=0.1, TL=-2.0, TP=-3.0)
        assert entity.condition not in ("snowy", "snowy-rainy")

    def test_fog_when_high_humidity_low_wind(self, entity, current_coord):
        self._set(current_coord, RR=0.0, RF=98.0, FF=1.0)
        assert entity.condition == "fog"

    def test_no_fog_when_wind_too_high(self, entity, current_coord):
        self._set(current_coord, RR=0.0, RF=98.0, FF=3.0, SO=400)
        assert entity.condition != "fog"

    def test_cloudy_when_no_sunshine(self, entity, current_coord):
        # SO = 0 → cloud_fraction = 1.0 ≥ 0.875
        self._set(current_coord, RR=0.0, RF=50.0, FF=5.0, SO=0)
        assert entity.condition == "cloudy"

    def test_windy_variant_when_overcast_and_windy(self, entity, current_coord):
        self._set(current_coord, RR=0.0, RF=50.0, FF=11.0, SO=0)
        assert entity.condition == "windy-variant"

    def test_partlycloudy_when_moderate_cloud_cover(self, entity, current_coord):
        # SO = 200 → cloud_fraction = 1 - 200/600 ≈ 0.667 (between 0.5 and 0.875)
        self._set(current_coord, RR=0.0, RF=50.0, FF=2.0, SO=200)
        assert entity.condition == "partlycloudy"

    def test_windy_when_clear_and_strong_wind(self, entity, current_coord):
        # SO = 400 → cloud_fraction ≈ 0.333 < 0.5; no cloud condition; strong wind
        self._set(current_coord, RR=0.0, RF=50.0, FF=11.0, SO=400)
        assert entity.condition == "windy"

    def test_day_night_returned_for_clear_sky(self, entity, current_coord):
        self._set(current_coord, RR=0.0, RF=50.0, FF=2.0, SO=400)
        cond = entity.condition
        assert cond in ("sunny", "clear-night")

    def test_empty_tawes_data_falls_back_to_forecast(self, entity, current_coord, forecast_coord):  # noqa: E501
        """Wenn TAWES-Daten leer sind, wird condition aus der Vorhersage abgeleitet.
        Bei leerer Vorhersage ist das Ergebnis None."""
        current_coord.data = {}
        forecast_coord.data = []
        cond = entity.condition
        assert cond is None  # Kein TAWES, keine Vorhersage → kein Zustand ableitbar


class TestSunshineProxyAtLowSun:
    """SO ist bei tiefer Sonne auch unter klarem Himmel 0 (gemessen 2026-11-14,
    Wien Hohe Warte: Zählbeginn bei rund 3°, volle 600 s ab 4,4°)."""

    @pytest.mark.parametrize(
        ("utc_time", "expected"),
        [
            (datetime(2026, 11, 14, 6, 20, tzinfo=timezone.utc), False),  # rund 2°
            (datetime(2026, 11, 14, 7, 30, tzinfo=timezone.utc), True),   # rund 11°
            (datetime(2026, 11, 14, 22, 0, tzinfo=timezone.utc), False),  # Nacht
        ],
    )
    def test_sunshine_is_measurable_follows_sun_elevation(self, entity, utc_time, expected):
        with patch("custom_components.geosphere_austria_plus.weather.datetime") as mock_dt:
            mock_dt.now.return_value = utc_time
            assert entity._sunshine_is_measurable() is expected

    @pytest.mark.usefixtures("sun_low")
    @pytest.mark.parametrize(
        ("forecast_tcc", "expected"),
        [(0.1, "clear-night"), (0.95, "cloudy"), (None, None)],
    )
    def test_night_condition_uses_forecast_cloud_cover(
        self, entity, current_coord, forecast_coord, forecast_tcc, expected
    ):
        """Nachts mit SO = 0: Die Bewölkung kommt aus der laufenden Vorhersagestunde."""
        current_coord.data = {"RR": 0.0, "RF": 60.0, "FF": 2.0, "SO": 0.0}
        forecast_coord.data = [_future_entry(hours_ahead=0, tcc=forecast_tcc)]
        entity._is_daytime = lambda: False

        assert entity.condition == expected

    @pytest.mark.usefixtures("sun_low")
    def test_nowcast_night_cloud_coverage_comes_from_nwp(self, current_coord):
        current_coord.data = {"SO": 0.0}
        nowcast_coord = MagicMock()
        dt = datetime.now(timezone.utc) + timedelta(minutes=15)
        nowcast_coord.data = [{"datetime": dt.isoformat(), "t2m": 5.0, "rh2m": 80.0}]
        nwp_coord = MagicMock()
        nwp_coord.data = [_nwp_entry_with_tcc(-0.5, 0.1)]
        entity = _nowcast_entity(current_coord, nowcast_coord, {"nwp-v2-1h-1km": nwp_coord})
        entity._is_dt_daytime = lambda _dt: False

        forecasts = entity._build_hourly_forecasts()

        assert forecasts[0]["cloud_coverage"] == 10
        assert forecasts[0]["condition"] == "clear-night"

    @pytest.mark.usefixtures("sun_low")
    def test_nowcast_night_current_condition_uses_nwp_cloud_cover(self, current_coord):
        current_coord.data = {"RR": 0.0, "RF": 60.0, "FF": 2.0, "SO": 0.0}
        nowcast_coord = MagicMock()
        dt = datetime.now(timezone.utc) + timedelta(minutes=15)
        nowcast_coord.data = [{"datetime": dt.isoformat(), "t2m": 5.0}]
        nwp_coord = MagicMock()
        nwp_coord.data = [_nwp_entry_with_tcc(0, 0.95)]
        entity = _nowcast_entity(current_coord, nowcast_coord, {"nwp-v2-1h-1km": nwp_coord})
        entity._is_daytime = lambda: False

        assert entity.condition == "cloudy"


# ---------------------------------------------------------------------------
# Fallback-Properties ohne TAWES-Station (Werte aus dem laufenden Schritt)
# ---------------------------------------------------------------------------

class TestForecastFallbackProperties:
    """Wenn kein current_coordinator gesetzt ist, kommen Werte aus dem Forecast."""

    @pytest.fixture
    def no_station_entity(self, forecast_coord):
        return GeoSphereWeatherEntity(
            current_coordinator=None,
            forecast_coordinator=forecast_coord,
            entry_id="test_entry",
            model="nwp-v2-1h-1km",
            location_name="Test",
            lon=16.37,
        )

    def _set_forecast(self, forecast_coord, **overrides):
        dt = datetime.now(timezone.utc)
        entry = {"datetime": dt.isoformat(), "t2m": 20.0, "rh2m": 55.0,
                 "u10m": 3.0, "v10m": 4.0, "rain_acc": 0.5}
        entry.update(overrides)
        forecast_coord.data = [entry]

    def test_temperature_from_forecast(self, no_station_entity, forecast_coord):
        self._set_forecast(forecast_coord, t2m=22.5)
        assert no_station_entity.native_temperature == 22.5

    def test_humidity_from_forecast(self, no_station_entity, forecast_coord):
        self._set_forecast(forecast_coord, rh2m=70.0)
        assert no_station_entity.humidity == 70.0

    def test_wind_speed_from_nwp_vector(self, no_station_entity, forecast_coord):
        """NWP: Windgeschwindigkeit aus u10m/v10m berechnen."""
        self._set_forecast(forecast_coord, u10m=3.0, v10m=4.0)
        assert no_station_entity.native_wind_speed == pytest.approx(5.0)

    def test_wind_speed_from_nowcast_ff(self, forecast_coord):
        """Nowcast: ff wird direkt übernommen."""
        entity = GeoSphereWeatherEntity(
            current_coordinator=None,
            forecast_coordinator=forecast_coord,
            entry_id="x", model="nowcast-v1-15min-1km",
            location_name="Test", lon=16.0,
        )
        dt = datetime.now(timezone.utc) + timedelta(minutes=10)
        forecast_coord.data = [{"datetime": dt.isoformat(), "ff": 7.5}]
        assert entity.native_wind_speed == pytest.approx(7.5)

    def test_wind_bearing_from_nwp_vector(self, no_station_entity, forecast_coord):
        """u10m=0, v10m=5 → atan2(0,5)=0 → bearing=180°."""
        self._set_forecast(forecast_coord, u10m=0.0, v10m=5.0)
        assert no_station_entity.wind_bearing == pytest.approx(180.0)

    def test_precipitation_from_rain_acc(self, no_station_entity, forecast_coord):
        self._set_forecast(forecast_coord, rain_acc=1.2)
        assert no_station_entity.native_precipitation == pytest.approx(1.2)

    def test_snow_only_native_precipitation_from_forecast(self, no_station_entity, forecast_coord):
        """Bug 3.1: snow_acc alone must appear in entity-level native_precipitation when rain is zero."""
        self._set_forecast(forecast_coord, rain_acc=0.0, snow_acc=0.8)
        assert no_station_entity.native_precipitation == pytest.approx(0.8)

    def test_none_when_no_forecast_data(self, no_station_entity, forecast_coord):
        forecast_coord.data = []
        assert no_station_entity.native_temperature is None
        assert no_station_entity.humidity is None
        assert no_station_entity.native_wind_speed is None

    def test_pressure_from_forecast(self, no_station_entity, forecast_coord):
        """v2-Modelle liefern msl → pressure (hPa)."""
        self._set_forecast(forecast_coord, pressure=1017.9)
        assert no_station_entity.native_pressure == pytest.approx(1017.9)

    def test_pressure_none_when_forecast_lacks_it(self, no_station_entity, forecast_coord):
        """Nowcast liefert keinen Luftdruck."""
        self._set_forecast(forecast_coord)
        assert no_station_entity.native_pressure is None

    def test_station_pressure_preferred_over_forecast(self, current_coord, forecast_coord):
        entity = GeoSphereWeatherEntity(
            current_coordinator=current_coord,
            forecast_coordinator=forecast_coord,
            entry_id="x", model="nwp-v2-1h-1km",
            location_name="Test", lon=16.0,
        )
        current_coord.data = {"PRED": 1005.0}
        self._set_forecast(forecast_coord, pressure=1017.9)
        assert entity.native_pressure == 1005.0

    def test_dew_point_always_none_without_station(self, no_station_entity, forecast_coord):
        """Taupunkt hat kein Forecast-Äquivalent."""
        self._set_forecast(forecast_coord)
        assert no_station_entity.native_dew_point is None

    def test_wind_gust_from_forecast(self, no_station_entity, forecast_coord):
        """v2-Modelle liefern 10fg, Nowcast fx → wind_gust_speed."""
        self._set_forecast(forecast_coord, wind_gust_speed=11.5)
        assert no_station_entity.native_wind_gust_speed == pytest.approx(11.5)

    def test_wind_gust_none_when_forecast_lacks_it(self, no_station_entity, forecast_coord):
        self._set_forecast(forecast_coord)
        assert no_station_entity.native_wind_gust_speed is None


# ---------------------------------------------------------------------------
# _is_daytime (sun.sun integration)
# ---------------------------------------------------------------------------

class TestIsDaytime:
    def test_uses_sun_entity_above_horizon(self, entity, current_coord):
        entity.hass = MagicMock()
        sun_state = MagicMock()
        sun_state.state = "above_horizon"
        entity.hass.states.get.return_value = sun_state
        assert entity._is_daytime() is True

    def test_uses_sun_entity_below_horizon(self, entity, current_coord):
        entity.hass = MagicMock()
        sun_state = MagicMock()
        sun_state.state = "below_horizon"
        entity.hass.states.get.return_value = sun_state
        assert entity._is_daytime() is False

    def test_falls_back_to_sun_position_when_sun_entity_unavailable(
        self, entity, current_coord
    ):
        entity.hass = MagicMock()
        entity.hass.states.get.return_value = None
        with patch(
            "custom_components.geosphere_austria_plus.weather.datetime"
        ) as mock_dt:
            mock_dt.now.return_value = datetime(2026, 3, 20, 12, 0, tzinfo=timezone.utc)
            assert entity._is_daytime() is True

    def test_falls_back_to_sun_position_when_hass_not_set(self, entity, current_coord):
        assert entity.hass is None  # before async_added_to_hass
        with patch(
            "custom_components.geosphere_austria_plus.weather.datetime"
        ) as mock_dt:
            mock_dt.now.return_value = datetime(2026, 12, 15, 17, 0, tzinfo=timezone.utc)
            assert entity._is_daytime() is False


# ---------------------------------------------------------------------------
# _is_dt_daytime
# ---------------------------------------------------------------------------

class TestIsDtDaytime:
    def test_noon_utc_is_daytime_for_austria(self, entity):
        dt = datetime(2024, 6, 15, 12, 0, tzinfo=timezone.utc)
        assert entity._is_dt_daytime(dt) is True

    def test_midnight_utc_is_nighttime_for_austria(self, entity):
        dt = datetime(2024, 6, 15, 0, 0, tzinfo=timezone.utc)
        assert entity._is_dt_daytime(dt) is False

    def test_winter_evening_is_night(self, entity):
        """18:00 CET im Dezember ist dunkel — das alte feste 6–21-Uhr-Fenster sagte Tag."""
        dt = datetime(2026, 12, 15, 17, 0, tzinfo=timezone.utc)
        assert entity._is_dt_daytime(dt) is False

    def test_summer_evening_is_day(self, entity):
        """20:00 CEST im Juni ist noch hell."""
        dt = datetime(2026, 6, 15, 18, 0, tzinfo=timezone.utc)
        assert entity._is_dt_daytime(dt) is True

    def test_hourly_forecast_judges_row_at_its_midpoint(
        self, entity, current_coord, forecast_coord
    ):
        """Eine Stunde, deren Mitte nach Sonnenuntergang liegt, zählt als Nacht."""
        current_coord.data = {}
        forecast_coord.data = [_future_entry(hours_ahead=1, tcc=0.0)]
        seen: list[datetime] = []

        def fake_is_dt_daytime(dt):
            seen.append(dt)
            return False

        entity._is_dt_daytime = fake_is_dt_daytime
        forecasts = entity._build_hourly_forecasts()

        row_start = datetime.fromisoformat(forecast_coord.data[0]["datetime"])
        assert seen == [row_start + timedelta(minutes=30)]
        assert forecasts[0].condition == "clear-night"


# ---------------------------------------------------------------------------
# Forecast push to subscribed frontend cards
# ---------------------------------------------------------------------------

class TestForecastPush:
    def test_coordinator_update_pushes_forecast_to_listeners(self, entity):
        entity.hass = MagicMock()
        entity.async_update_listeners = MagicMock(return_value="push-coro")

        entity._handle_coordinator_update()

        entity.async_update_listeners.assert_called_once_with(None)
        entity.hass.async_create_task.assert_called_once_with("push-coro")

    def test_secondary_update_writes_state_and_pushes_forecast(self, entity):
        entity.hass = MagicMock()
        entity.async_write_ha_state = MagicMock()
        entity.async_update_listeners = MagicMock(return_value="push-coro")

        entity._handle_secondary_update()

        entity.async_write_ha_state.assert_called_once_with()
        entity.hass.async_create_task.assert_called_once_with("push-coro")


# ---------------------------------------------------------------------------
# _build_hourly_forecasts
# ---------------------------------------------------------------------------

class TestForecastCloudCoverage:
    """tcc (Anteil 0–1) erscheint als cloud_coverage in Prozent."""

    def test_hourly_cloud_coverage_in_percent(self, entity, current_coord, forecast_coord):
        current_coord.data = {}
        forecast_coord.data = [_future_entry(tcc=0.34)]

        assert entity._build_hourly_forecasts()[0].cloud_coverage == 34

    def test_hourly_cloud_coverage_none_without_tcc(self, entity, current_coord, forecast_coord):
        current_coord.data = {}
        forecast_coord.data = [_future_entry(tcc=None)]

        assert entity._build_hourly_forecasts()[0].cloud_coverage is None

    def test_daily_cloud_coverage_is_mean_of_daily_window(
        self, entity, current_coord, forecast_coord
    ):
        """Tageswert = Mittel über das Tagesfenster, klare Nachtstunden zählen nicht."""
        current_coord.data = {}
        base = (
            datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            + timedelta(days=1)
        )
        # lon=16.37: das Tagesfenster 6–21 Uhr Ortszeit sind die UTC-Stunden 5–19.
        forecast_coord.data = _whole_day([
            {
                "datetime": (base + timedelta(hours=hour)).isoformat(),
                "t2m": 15.0,
                "rain_acc": 0.0,
                "snow_acc": 0.0,
                "rh2m": 60.0,
                "u10m": 1.0,
                "v10m": 0.0,
                "tcc": 0.8 if 5 <= hour <= 19 else 0.0,
            }
            for hour in range(24)
        ])

        assert entity._build_daily_forecasts()[0].cloud_coverage == 80

    def test_hourly_symbol_2_reads_sunny(self, entity, current_coord, forecast_coord):
        """Symbol 2 („Heiter“) ergibt dieselbe Condition wie geringe Bewölkung ohne Symbol."""
        current_coord.data = {}
        entity._is_dt_daytime = lambda _dt: True
        forecast_coord.data = [_future_entry(tcc=0.2, sy=2.0), _future_entry(tcc=0.2)]

        with_symbol, without_symbol = entity._build_hourly_forecasts()
        assert with_symbol.condition == without_symbol.condition == "sunny"


class TestBuildHourlyForecasts:
    def test_basic_entry_is_included(self, entity, current_coord, forecast_coord):
        current_coord.data = {"_lon": 14.0}
        forecast_coord.data = [_future_entry(hours_ahead=2, t2m=20.0, rh2m=55.0, rain_acc=0.3)]

        forecasts = entity._build_hourly_forecasts()
        assert len(forecasts) == 1
        f = forecasts[0]
        assert f.native_temperature == 20.0
        assert f.native_precipitation == 0.3
        assert f.humidity == 55.0

    def test_wind_speed_calculated_as_vector_magnitude(self, entity, current_coord, forecast_coord):
        current_coord.data = {}
        forecast_coord.data = [_future_entry(u10m=3.0, v10m=4.0)]

        forecasts = entity._build_hourly_forecasts()
        assert abs(forecasts[0].native_wind_speed - 5.0) < 1e-6  # sqrt(9+16)

    def test_wind_bearing_calculation(self, entity, current_coord, forecast_coord):
        current_coord.data = {}
        # u10m=0, v10m=5 → atan2(0,5)=0 → bearing = (0+180)%360 = 180
        forecast_coord.data = [_future_entry(u10m=0.0, v10m=5.0)]

        forecasts = entity._build_hourly_forecasts()
        assert abs(forecasts[0].wind_bearing - 180.0) < 1e-6

    def test_past_entries_are_skipped(self, entity, current_coord, forecast_coord):
        current_coord.data = {}
        past_dt = datetime.now(timezone.utc) - timedelta(hours=3)
        forecast_coord.data = [{"datetime": past_dt.isoformat(), "t2m": 10.0}]

        assert entity._build_hourly_forecasts() == []

    def test_recent_entry_within_1h_is_included(self, entity, current_coord, forecast_coord):
        current_coord.data = {}
        recent_dt = datetime.now(timezone.utc) - timedelta(minutes=30)
        entry = _future_entry()
        entry["datetime"] = recent_dt.isoformat()
        forecast_coord.data = [entry]

        assert len(entity._build_hourly_forecasts()) == 1

    def test_invalid_datetime_is_skipped(self, entity, current_coord, forecast_coord):
        current_coord.data = {}
        forecast_coord.data = [{"datetime": "not-a-date", "t2m": 10.0}]
        assert entity._build_hourly_forecasts() == []

    def test_missing_datetime_is_skipped(self, entity, current_coord, forecast_coord):
        current_coord.data = {}
        forecast_coord.data = [{"t2m": 10.0}]
        assert entity._build_hourly_forecasts() == []

    def test_capped_at_48_entries(self, entity, current_coord, forecast_coord):
        current_coord.data = {}
        forecast_coord.data = [
            _future_entry(hours_ahead=i + 1) for i in range(60)
        ]
        assert len(entity._build_hourly_forecasts()) == 48

    def test_condition_assigned_from_nwp(self, entity, current_coord, forecast_coord):
        current_coord.data = {}
        forecast_coord.data = [_future_entry(tcc=0.9, rain_acc=0.0, snow_acc=0.0)]

        forecasts = entity._build_hourly_forecasts()
        assert forecasts[0].condition == "cloudy"

    def test_none_values_default_to_zero_for_precip_and_wind(self, entity, current_coord, forecast_coord):
        current_coord.data = {}
        entry = _future_entry()
        entry["rain_acc"] = None
        entry["snow_acc"] = None
        entry["u10m"] = None
        entry["v10m"] = None
        forecast_coord.data = [entry]

        forecasts = entity._build_hourly_forecasts()
        assert len(forecasts) == 1
        assert forecasts[0].native_precipitation == 0.0
        assert forecasts[0].native_wind_speed == 0.0

    def test_z_suffix_in_datetime_handled(self, entity, current_coord, forecast_coord):
        current_coord.data = {}
        future_dt = datetime.now(timezone.utc) + timedelta(hours=2)
        ts = future_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        forecast_coord.data = [_future_entry() | {"datetime": ts}]

        assert len(entity._build_hourly_forecasts()) == 1

    def test_solar_irradiance_included_when_grad_present(self, entity, current_coord, forecast_coord):
        """solar_irradiance erscheint im Forecast-Eintrag wenn grad vorhanden."""
        current_coord.data = {}
        forecast_coord.data = [_future_entry(grad=350.0)]

        forecasts = entity._build_hourly_forecasts()
        assert len(forecasts) == 1
        assert forecasts[0]["solar_irradiance"] == pytest.approx(350.0)

    def test_solar_irradiance_absent_when_grad_not_present(self, entity, current_coord, forecast_coord):
        """solar_irradiance wird nicht gesetzt wenn grad fehlt (z. B. Nowcast)."""
        current_coord.data = {}
        forecast_coord.data = [_future_entry()]  # kein grad-Key

        forecasts = entity._build_hourly_forecasts()
        assert "solar_irradiance" not in forecasts[0]

    def test_solar_irradiance_rounded_to_one_decimal(self, entity, current_coord, forecast_coord):
        current_coord.data = {}
        forecast_coord.data = [_future_entry(grad=123.456)]

        forecasts = entity._build_hourly_forecasts()
        assert forecasts[0]["solar_irradiance"] == pytest.approx(123.5)

    def test_snow_only_precipitation_is_included(self, entity, current_coord, forecast_coord):
        """Bug 3.2: snow_acc alone must appear in native_precipitation (was silently dropped)."""
        current_coord.data = {}
        forecast_coord.data = [_future_entry(rain_acc=0.0, snow_acc=1.5)]

        forecasts = entity._build_hourly_forecasts()
        assert forecasts[0].native_precipitation == pytest.approx(1.5)

    def test_rain_and_snow_precipitation_are_summed(self, entity, current_coord, forecast_coord):
        """Bug 3.2: rain_acc and snow_acc must both contribute to native_precipitation."""
        current_coord.data = {}
        forecast_coord.data = [_future_entry(rain_acc=0.8, snow_acc=0.4)]

        forecasts = entity._build_hourly_forecasts()
        assert forecasts[0].native_precipitation == pytest.approx(1.2)

    def test_rain_only_precipitation_unchanged(self, entity, current_coord, forecast_coord):
        """Existing rain-only case must still work after the fix."""
        current_coord.data = {}
        forecast_coord.data = [_future_entry(rain_acc=2.0, snow_acc=0.0)]

        forecasts = entity._build_hourly_forecasts()
        assert forecasts[0].native_precipitation == pytest.approx(2.0)

    def test_thunderstorm_sy_code_gives_lightning_rainy(self, entity, current_coord, forecast_coord):
        """sy=26 maps to lightning-rainy regardless of tcc/rain values."""
        current_coord.data = {}
        forecast_coord.data = [_future_entry(tcc=0.3, rain_acc=0.0, snow_acc=0.0, sy=26)]

        forecasts = entity._build_hourly_forecasts()
        assert forecasts[0].condition == "lightning-rainy"

    def test_sy_takes_priority_over_derived_condition(self, entity, current_coord, forecast_coord):
        """sy-derived condition overrides the tcc/rain derived value."""
        current_coord.data = {}
        # tcc=0.9 alone would give cloudy, but sy=6 (ground fog) should win
        forecast_coord.data = [_future_entry(tcc=0.9, rain_acc=0.0, snow_acc=0.0, sy=6)]

        forecasts = entity._build_hourly_forecasts()
        assert forecasts[0].condition == "fog"

    def test_missing_sy_falls_back_to_derived_condition(self, entity, current_coord, forecast_coord):
        """When sy is absent, condition is derived from tcc/rain."""
        current_coord.data = {}
        forecast_coord.data = [_future_entry(tcc=0.9, rain_acc=0.0, snow_acc=0.0)]

        forecasts = entity._build_hourly_forecasts()
        assert forecasts[0].condition == "cloudy"

    # ------------------------------------------------------------------
    # Tier 1: snowlmt and cape forecast attributes
    # ------------------------------------------------------------------

    def test_snowlmt_attribute_in_hourly_forecast(self, entity, current_coord, forecast_coord):
        """snowlmt (snowfall altitude in m) is exposed as 'snow_altitude' attribute."""
        current_coord.data = {}
        forecast_coord.data = [_future_entry(snowlmt=1850.5)]

        forecasts = entity._build_hourly_forecasts()
        assert forecasts[0]["snow_altitude"] == 1850

    def test_cape_attribute_in_hourly_forecast(self, entity, current_coord, forecast_coord):
        """cape (convective available potential energy) is exposed as 'cape' attribute."""
        current_coord.data = {}
        forecast_coord.data = [_future_entry(cape=1234.7)]

        forecasts = entity._build_hourly_forecasts()
        assert forecasts[0]["cape"] == 1235

    def test_snowlmt_absent_when_not_in_data(self, entity, current_coord, forecast_coord):
        """Without snowlmt key, the forecast entry must not contain 'snow_altitude'."""
        current_coord.data = {}
        forecast_coord.data = [_future_entry()]

        forecasts = entity._build_hourly_forecasts()
        assert "snow_altitude" not in forecasts[0]

    def test_cape_absent_when_not_in_data(self, entity, current_coord, forecast_coord):
        """Without cape key, the forecast entry must not contain 'cape'."""
        current_coord.data = {}
        forecast_coord.data = [_future_entry()]

        forecasts = entity._build_hourly_forecasts()
        assert "cape" not in forecasts[0]


# ---------------------------------------------------------------------------
# _build_daily_forecasts
# ---------------------------------------------------------------------------

@pytest.fixture
def midday(monkeypatch):
    """Feste Uhr für Tests und Entität: Zwischen 22 und 24 Uhr UTC wären der
    UTC-Tag der Testdaten und der Ortstag sonst verschieden."""

    moment = datetime(2026, 11, 16, 11, 20, tzinfo=timezone.utc)

    class _Midday(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment

    monkeypatch.setattr(weather_module, "datetime", _Midday)
    monkeypatch.setitem(globals(), "datetime", _Midday)


def _whole_day(entries: list[dict]) -> list[dict]:
    """Fehlende Stunden des Ortstags ohne Werte anhängen, damit der Tag als ganzer zählt."""
    day = local_day(datetime.fromisoformat(entries[0]["datetime"]))
    start, end = day_start(day), day_start(day + timedelta(days=1))
    present = {datetime.fromisoformat(e["datetime"]) for e in entries}
    hours = (start + timedelta(hours=i) for i in range(int((end - start) / timedelta(hours=1))))
    return [*entries, *({"datetime": h.isoformat()} for h in hours if h not in present)]


@pytest.mark.usefixtures("midday")
class TestBuildDailyForecasts:
    def _acc_entries(
        self,
        day_offset: int,
        rain_total: float = 0.0,
        snow_total: float = 0.0,
        count: int = 4,
    ) -> list:
        """Entries with per-interval rain_acc/snow_acc (already de-accumulated by api.py).

        Each entry carries rain_total/count mm so that sum == rain_total.
        """
        base_dt = (
            datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            + timedelta(days=day_offset)
        )
        return _whole_day([
            {
                "datetime": (base_dt + timedelta(hours=i)).isoformat(),
                "t2m": 10.0,
                "rain_acc": rain_total / count,
                "snow_acc": snow_total / count,
                "rh2m": 65.0,
                "u10m": 2.0,
                "v10m": 2.0,
                "tcc": 0.3,
            }
            for i in range(count)
        ])

    def _day_entries(self, day_offset: int = 1, count: int = 24, **overrides) -> list:
        """Generate `count` hourly entries starting at midnight UTC on day+offset."""
        base_dt = (
            datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            + timedelta(days=day_offset)
        )
        entries = []
        for i in range(count):
            dt = base_dt + timedelta(hours=i)
            row = {
                "datetime": dt.isoformat(),
                "t2m": 10.0 + i * 0.5,
                "rain_acc": 0.0,
                "snow_acc": 0.0,
                "rh2m": 65.0,
                "u10m": 2.0,
                "v10m": 2.0,
                "tcc": 0.3,
            }
            row.update(overrides)
            entries.append(row)
        return _whole_day(entries)

    def test_returns_one_entry_per_day(self, entity, current_coord, forecast_coord):
        current_coord.data = {}
        forecast_coord.data = self._day_entries(day_offset=1)

        forecasts = entity._build_daily_forecasts()
        assert len(forecasts) == 1

    def test_temp_max_and_min_aggregated(self, entity, current_coord, forecast_coord):
        current_coord.data = {}
        entries = self._day_entries(day_offset=1, count=4)
        # t2m: 10.0, 10.5, 11.0, 11.5
        forecast_coord.data = entries

        forecasts = entity._build_daily_forecasts()
        assert forecasts[0].native_temperature == pytest.approx(11.5)
        assert forecasts[0].native_templow == pytest.approx(10.0)

    def test_rain_above_2mm_gives_rainy(self, entity, current_coord, forecast_coord):
        current_coord.data = {}
        # 4 Einträge à 1.2 mm → Tagessumme 4.8 mm → rainy
        forecast_coord.data = self._acc_entries(day_offset=1, rain_total=4.8)
        forecasts = entity._build_daily_forecasts()
        assert forecasts[0].condition == "rainy"

    def test_rain_above_10mm_gives_pouring(self, entity, current_coord, forecast_coord):
        current_coord.data = {}
        # 4 Einträge à 3.0 mm → Tagessumme 12.0 mm → pouring
        forecast_coord.data = self._acc_entries(day_offset=1, rain_total=12.0)
        forecasts = entity._build_daily_forecasts()
        assert forecasts[0].condition == "pouring"

    def test_snow_above_2mm_gives_snowy(self, entity, current_coord, forecast_coord):
        current_coord.data = {}
        # 4 Einträge à 1.2 mm Schnee → Tagessumme 4.8 mm → snowy
        forecast_coord.data = self._acc_entries(day_offset=1, snow_total=4.8)
        forecasts = entity._build_daily_forecasts()
        assert forecasts[0].condition == "snowy"

    def test_rain_and_snow_above_2mm_gives_snowy_rainy(self, entity, current_coord, forecast_coord):
        """Bug 3.3: both rain and snow above 2 mm threshold must produce snowy-rainy."""
        current_coord.data = {}
        # rain_total=4.8 mm, snow_total=4.8 mm → beide > 2.0 mm → snowy-rainy
        forecast_coord.data = self._acc_entries(day_offset=1, rain_total=4.8, snow_total=4.8)
        forecasts = entity._build_daily_forecasts()
        assert forecasts[0].condition == "snowy-rainy"

    def test_precipitation_is_sum_of_intervals(self, entity, current_coord, forecast_coord):
        """native_precipitation muss die Summe der Intervallwerte sein (bereits de-akkumuliert)."""
        current_coord.data = {}
        # 4 Einträge à 2.25 mm → Summe = 9.0 mm
        forecast_coord.data = self._acc_entries(day_offset=1, rain_total=9.0, count=4)
        forecasts = entity._build_daily_forecasts()
        assert forecasts[0].native_precipitation == pytest.approx(9.0)

    def test_snow_only_native_precipitation_daily(self, entity, current_coord, forecast_coord):
        """Bug 3.2: snow_acc alone must appear in daily native_precipitation."""
        current_coord.data = {}
        forecast_coord.data = self._acc_entries(day_offset=1, snow_total=6.0, count=4)
        forecasts = entity._build_daily_forecasts()
        assert forecasts[0].native_precipitation == pytest.approx(6.0)

    def test_rain_and_snow_summed_in_daily_precipitation(self, entity, current_coord, forecast_coord):
        """Bug 3.2: rain_acc and snow_acc both contribute to daily native_precipitation."""
        current_coord.data = {}
        forecast_coord.data = self._acc_entries(day_offset=1, rain_total=4.0, snow_total=3.0, count=4)
        forecasts = entity._build_daily_forecasts()
        assert forecasts[0].native_precipitation == pytest.approx(7.0)

    def test_capped_at_7_days(self, entity, current_coord, forecast_coord):
        current_coord.data = {}
        all_entries = []
        for day in range(1, 11):
            all_entries.extend(self._day_entries(day_offset=day))
        forecast_coord.data = all_entries

        forecasts = entity._build_daily_forecasts()
        assert len(forecasts) <= 7

    def test_humidity_averaged(self, entity, current_coord, forecast_coord):
        current_coord.data = {}
        forecast_coord.data = self._day_entries(day_offset=1, count=2, rh2m=80.0)
        forecasts = entity._build_daily_forecasts()
        assert forecasts[0].humidity == pytest.approx(80.0)

    def test_is_daytime_always_true_for_daily(self, entity, current_coord, forecast_coord):
        current_coord.data = {}
        forecast_coord.data = self._day_entries(day_offset=1)
        forecasts = entity._build_daily_forecasts()
        assert forecasts[0].is_daytime is True

    def test_empty_forecast_data_returns_empty(self, entity, current_coord, forecast_coord):
        current_coord.data = {}
        forecast_coord.data = []
        assert entity._build_daily_forecasts() == []

    def test_thunderstorm_sy_code_gives_lightning_rainy(self, entity, current_coord, forecast_coord):
        """If any hourly entry has a thunderstorm sy code, the day is lightning-rainy."""
        current_coord.data = {}
        # Mostly clear day, but one hour has a thunderstorm (sy=26)
        entries = self._day_entries(day_offset=1, count=24)
        entries[12]["sy"] = 26
        forecast_coord.data = entries
        forecasts = entity._build_daily_forecasts()
        assert forecasts[0].condition == "lightning-rainy"

    def test_thunderstorm_sy_32_gives_lightning_rainy(self, entity, current_coord, forecast_coord):
        """All thunderstorm codes (26–32) trigger lightning-rainy for the day."""
        current_coord.data = {}
        entries = self._day_entries(day_offset=1, count=24)
        entries[6]["sy"] = 32
        forecast_coord.data = entries
        forecasts = entity._build_daily_forecasts()
        assert forecasts[0].condition == "lightning-rainy"

    def test_no_thunderstorm_sy_uses_derived_condition(self, entity, current_coord, forecast_coord):
        """Without a thunderstorm sy code, the daily condition uses the derived logic."""
        current_coord.data = {}
        # Heavy rain day without thunderstorm
        forecast_coord.data = self._acc_entries(day_offset=1, rain_total=12.0)
        forecasts = entity._build_daily_forecasts()
        assert forecasts[0].condition == "pouring"

    def test_thunderstorm_overrides_heavy_rain(self, entity, current_coord, forecast_coord):
        """Thunderstorm takes priority even over a heavy-rain day."""
        current_coord.data = {}
        # Use 24-hour entries so daytime hours are present; put thunderstorm at hour 14.
        entries = self._day_entries(day_offset=1, count=24, rain_acc=0.5)  # 12 mm total
        entries[14]["sy"] = 27  # hour 14 UTC → daytime with lon=16.37
        forecast_coord.data = entries
        forecasts = entity._build_daily_forecasts()
        assert forecasts[0].condition == "lightning-rainy"

    def test_cloud_only_condition_uses_daytime_tcc_not_24h_average(
        self, entity, current_coord, forecast_coord
    ):
        """Cloud-only days use daytime tcc average, not the misleading 24h average.

        Scenario: daytime hours all have tcc=0.75 (partlycloudy), night hours tcc=0.0.
        24h tcc average ≈ 0.47 → would give "sunny" (wrong).
        Daytime tcc average = 0.75 → gives "partlycloudy" (correct).
        """
        current_coord.data = {}
        base_dt = (
            datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            + timedelta(days=1)
        )
        entries = []
        for i in range(24):
            dt = base_dt + timedelta(hours=i)
            # Vienna (lon=16.37): daytime UTC hours ≈ 5–19; night: 0–4, 20–23
            is_day_approx = 5 <= i < 20
            entries.append({
                "datetime": dt.isoformat(),
                "t2m": 15.0,
                "rain_acc": 0.0,
                "snow_acc": 0.0,
                "rh2m": 60.0,
                "u10m": 2.0,
                "v10m": 2.0,
                "tcc": 0.75 if is_day_approx else 0.0,
                "sy": 4 if is_day_approx else 1,
            })
        forecast_coord.data = _whole_day(entries)
        forecasts = entity._build_daily_forecasts()
        assert forecasts[0].condition == "partlycloudy"

    def test_cloud_only_sy_uses_tcc_average_not_max_sy(
        self, entity, current_coord, forecast_coord
    ):
        """For cloud-only days, averaging tcc prevents a few overcast hours from
        making an otherwise sunny day report as cloudy.

        Scenario: 10 sunny hours (sy=1, tcc=0.1) + 5 overcast hours (sy=5, tcc=0.9).
        max(sy)=5 → old code: "cloudy".
        daytime tcc average = (10*0.1 + 5*0.9) / 15 ≈ 0.367 → new code: "sunny".
        """
        current_coord.data = {}
        base_dt = (
            datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            + timedelta(days=1)
        )
        entries = []
        # Build 15 daytime-ish entries: hours 5–19 UTC (Vienna daytime)
        for i in range(24):
            dt = base_dt + timedelta(hours=i)
            is_day_approx = 5 <= i < 20
            sunny = i < 15  # first 10 daytime hours sunny, last 5 overcast
            entries.append({
                "datetime": dt.isoformat(),
                "t2m": 15.0,
                "rain_acc": 0.0,
                "snow_acc": 0.0,
                "rh2m": 60.0,
                "u10m": 2.0,
                "v10m": 2.0,
                "tcc": 0.1 if (is_day_approx and sunny) else (0.9 if is_day_approx else 0.0),
                "sy": 1 if (is_day_approx and sunny) else (5 if is_day_approx else 1),
            })
        forecast_coord.data = _whole_day(entries)
        forecasts = entity._build_daily_forecasts()
        assert forecasts[0].condition == "sunny"

    def test_precipitation_sy_code_uses_max_not_tcc_average(
        self, entity, current_coord, forecast_coord
    ):
        """Any daytime sy code >= 8 (precipitation/storm) keeps the max() path.

        Scenario: 14 clear hours (sy=1, tcc=0.1) + 1 rainy-shower hour (sy=9).
        daytime tcc average would give "sunny", but sy=9 >= 8 → "rainy".
        """
        current_coord.data = {}
        base_dt = (
            datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            + timedelta(days=1)
        )
        entries = []
        for i in range(24):
            dt = base_dt + timedelta(hours=i)
            is_day_approx = 5 <= i < 20
            entries.append({
                "datetime": dt.isoformat(),
                "t2m": 15.0,
                "rain_acc": 0.0,
                "snow_acc": 0.0,
                "rh2m": 60.0,
                "u10m": 2.0,
                "v10m": 2.0,
                "tcc": 0.1,
                "sy": 1 if is_day_approx else None,
            })
        # One midday hour gets a rain-shower code
        entries[12]["sy"] = 9
        forecast_coord.data = _whole_day(entries)
        forecasts = entity._build_daily_forecasts()
        assert forecasts[0].condition == "rainy"

    def test_thunderstorm_sy_as_float_is_handled(self, entity, current_coord, forecast_coord):
        """Robustness: sy delivered as float (e.g. 26.0) still triggers lightning-rainy."""
        current_coord.data = {}
        entries = self._day_entries(day_offset=1, count=24)
        entries[12]["sy"] = 26.0
        forecast_coord.data = entries
        forecasts = entity._build_daily_forecasts()
        assert forecasts[0].condition == "lightning-rainy"

    def test_invalid_sy_does_not_crash(self, entity, current_coord, forecast_coord):
        """Robustness: non-numeric sy values are silently ignored, no crash."""
        current_coord.data = {}
        entries = self._day_entries(day_offset=1, count=24)
        entries[5]["sy"] = "garbage"
        forecast_coord.data = entries
        # Must not raise; the bad sy is ignored, derived condition used
        forecasts = entity._build_daily_forecasts()
        assert forecasts[0].condition != "lightning-rainy"

    # ------------------------------------------------------------------
    # Daily extremes and pressure
    # ------------------------------------------------------------------

    def test_daily_extremes_from_hourly_t2m(self, entity, current_coord, forecast_coord):
        """Daily extremes are min/max of hourly t2m (v2 models provide no mxt2m/mnt2m)."""
        current_coord.data = {}
        entries = self._day_entries(day_offset=1, count=4)  # t2m: 10.0, 10.5, 11.0, 11.5
        forecast_coord.data = entries

        forecasts = entity._build_daily_forecasts()
        assert forecasts[0].native_temperature == pytest.approx(11.5)
        assert forecasts[0].native_templow == pytest.approx(10.0)

    def test_daily_pressure_is_mean_of_day(self, entity, current_coord, forecast_coord):
        """native_pressure is the daily mean of the hourly pressure values."""
        current_coord.data = {}
        entries = self._day_entries(day_offset=1, count=4)
        for e, p in zip(entries, [1010.0, 1012.0, 1014.0, None]):
            e["pressure"] = p
        forecast_coord.data = entries

        forecasts = entity._build_daily_forecasts()
        assert forecasts[0].native_pressure == pytest.approx(1012.0)

    def test_daily_pressure_none_without_data(self, entity, current_coord, forecast_coord):
        current_coord.data = {}
        forecast_coord.data = self._day_entries(day_offset=1, count=4)

        forecasts = entity._build_daily_forecasts()
        assert forecasts[0].native_pressure is None

    # ------------------------------------------------------------------
    # Tier 1: snowlmt and cape daily aggregation
    # ------------------------------------------------------------------

    def test_daily_snow_altitude_is_minimum(self, entity, current_coord, forecast_coord):
        """Daily snow_altitude is the lowest hourly value (most-down-reaching snowfall)."""
        current_coord.data = {}
        entries = self._day_entries(day_offset=1, count=4)
        for i, sl in enumerate([2200.0, 1800.0, 1500.5, 1900.0]):
            entries[i]["snowlmt"] = sl
        forecast_coord.data = entries

        forecasts = entity._build_daily_forecasts()
        assert forecasts[0]["snow_altitude"] == 1500  # rounded min

    def test_daily_cape_is_maximum(self, entity, current_coord, forecast_coord):
        """Daily cape is the maximum hourly value (peak thunderstorm potential)."""
        current_coord.data = {}
        entries = self._day_entries(day_offset=1, count=4)
        for i, c in enumerate([200.0, 800.0, 2400.5, 1500.0]):
            entries[i]["cape"] = c
        forecast_coord.data = entries

        forecasts = entity._build_daily_forecasts()
        assert forecasts[0]["cape"] == 2400  # rounded max

    def test_daily_snowlmt_absent_when_not_in_data(self, entity, current_coord, forecast_coord):
        """Without snowlmt in hourly entries, daily forecast omits 'snow_altitude'."""
        current_coord.data = {}
        forecast_coord.data = self._day_entries(day_offset=1, count=4)

        forecasts = entity._build_daily_forecasts()
        assert "snow_altitude" not in forecasts[0]

    def test_daily_cape_absent_when_not_in_data(self, entity, current_coord, forecast_coord):
        """Without cape in hourly entries, daily forecast omits 'cape'."""
        current_coord.data = {}
        forecast_coord.data = self._day_entries(day_offset=1, count=4)

        forecasts = entity._build_daily_forecasts()
        assert "cape" not in forecasts[0]

    def test_daily_partial_snowlmt_data_still_aggregates(self, entity, current_coord, forecast_coord):
        """Hours without snowlmt are skipped; the rest still aggregate correctly."""
        current_coord.data = {}
        entries = self._day_entries(day_offset=1, count=4)
        entries[0]["snowlmt"] = 1800.0
        entries[2]["snowlmt"] = 1500.0
        # entries[1], entries[3] have no snowlmt
        forecast_coord.data = entries

        forecasts = entity._build_daily_forecasts()
        assert forecasts[0]["snow_altitude"] == 1500


# ---------------------------------------------------------------------------
# _build_daily_forecasts – Ensemble model (per-period precipitation)
# ---------------------------------------------------------------------------

@pytest.mark.usefixtures("midday")
class TestBuildDailyForecastsEnsemble:
    """Verify that daily aggregation sums per-period ensemble values directly.

    After api.py normalisation, ensemble entries carry rain_acc/snow_acc as
    per-period millimetres (total for the 1h window, not cumulative since model
    start). The daily forecast must sum them directly — never compute deltas —
    even when values are non-monotonic across hours.
    """

    @pytest.fixture
    def ensemble_entity(self, current_coord, forecast_coord):
        return GeoSphereWeatherEntity(
            current_coordinator=current_coord,
            forecast_coordinator=forecast_coord,
            entry_id="ens_entry",
            model="ensemble-v2-1h-1km",
            location_name="Test",
            lon=16.0,
        )

    def test_daily_condition_uses_daytime_cloud_cover(
        self, ensemble_entity, current_coord, forecast_coord
    ):
        """Overcast daytime with clear nights → 'cloudy', not the all-day average.

        lon=16 → daytime are UTC hours 5–19. All-day mean tcc = 15/24 = 0.625
        (partlycloudy), daytime mean = 1.0 (cloudy).
        """
        current_coord.data = {}
        entries = self._ensemble_day_entries(1, [0.0] * 24)
        for i, e in enumerate(entries):
            e["tcc"] = 1.0 if 5 <= i <= 19 else 0.0
        forecast_coord.data = entries

        forecasts = ensemble_entity._build_daily_forecasts()
        assert forecasts[0].condition == "cloudy"

    def _ensemble_day_entries(
        self,
        day_offset: int,
        rain_values: list[float],
        snow_values: list[float] | None = None,
    ) -> list[dict]:
        """Generate hourly ensemble entries for one day with explicit per-period values."""
        base_dt = (
            datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            + timedelta(days=day_offset)
        )
        if snow_values is None:
            snow_values = [0.0] * len(rain_values)
        return _whole_day([
            {
                "datetime": (base_dt + timedelta(hours=i)).isoformat(),
                "t2m": 10.0,
                "rain_acc": r,
                "snow_acc": s,
                "rh2m": 65.0,
                "u10m": 1.0,
                "v10m": 1.0,
                "tcc": 0.5,
            }
            for i, (r, s) in enumerate(zip(rain_values, snow_values))
        ])

    def test_ensemble_daily_rain_is_direct_sum_not_delta(
        self, ensemble_entity, current_coord, forecast_coord
    ):
        """Bug 3.3: daily precipitation sums per-period values, not monotonic deltas.

        Non-monotonic per-period values (e.g. 0.5, 1.2, 0.3) must be summed
        directly (=2.0), not delta-computed as if they were cumulative since model start.
        """
        current_coord.data = {}
        rain_steps = [0.5, 1.2, 0.3, 0.0]
        forecast_coord.data = self._ensemble_day_entries(
            day_offset=1, rain_values=rain_steps
        )

        forecasts = ensemble_entity._build_daily_forecasts()
        assert len(forecasts) == 1
        assert forecasts[0].native_precipitation == pytest.approx(sum(rain_steps))

    def test_ensemble_daily_snow_is_direct_sum(
        self, ensemble_entity, current_coord, forecast_coord
    ):
        """Bug 3.3: per-period snow values are summed, not delta-computed."""
        current_coord.data = {}
        snow_steps = [2.0, 0.5, 1.8, 0.0]
        forecast_coord.data = self._ensemble_day_entries(
            day_offset=1,
            rain_values=[0.0] * len(snow_steps),
            snow_values=snow_steps,
        )

        forecasts = ensemble_entity._build_daily_forecasts()
        assert len(forecasts) == 1
        assert forecasts[0].native_precipitation == pytest.approx(sum(snow_steps))

    def test_ensemble_daily_rain_and_snow_both_summed(
        self, ensemble_entity, current_coord, forecast_coord
    ):
        """Bug 3.3: rain and snow per-period values both contribute to daily total."""
        current_coord.data = {}
        rain_steps = [0.3, 0.7, 0.0, 0.5]
        snow_steps = [0.0, 0.2, 1.0, 0.3]
        forecast_coord.data = self._ensemble_day_entries(
            day_offset=1, rain_values=rain_steps, snow_values=snow_steps
        )

        forecasts = ensemble_entity._build_daily_forecasts()
        expected = sum(rain_steps) + sum(snow_steps)
        assert forecasts[0].native_precipitation == pytest.approx(expected)

    def test_ensemble_daily_rainy_condition_from_summed_total(
        self, ensemble_entity, current_coord, forecast_coord
    ):
        """Bug 3.3: condition is derived from the correct summed total (>2 mm → rainy)."""
        current_coord.data = {}
        # 4 steps of 0.6 mm each = 2.4 mm total → rainy
        rain_steps = [0.6] * 4
        forecast_coord.data = self._ensemble_day_entries(
            day_offset=1, rain_values=rain_steps
        )

        forecasts = ensemble_entity._build_daily_forecasts()
        assert forecasts[0].condition == "rainy"

    def test_ensemble_daily_multiple_days_each_summed_independently(
        self, ensemble_entity, current_coord, forecast_coord
    ):
        """Per-period values for each day are summed independently."""
        current_coord.data = {}
        day1_rain = [1.0, 0.5, 0.0, 0.5]  # total 2.0
        day2_rain = [0.0, 0.2, 0.8, 0.0]  # total 1.0

        all_entries = self._ensemble_day_entries(1, day1_rain)
        all_entries += self._ensemble_day_entries(2, day2_rain)
        forecast_coord.data = all_entries

        forecasts = ensemble_entity._build_daily_forecasts()
        assert len(forecasts) == 2
        assert forecasts[0].native_precipitation == pytest.approx(sum(day1_rain))
        assert forecasts[1].native_precipitation == pytest.approx(sum(day2_rain))


# ---------------------------------------------------------------------------
# Wind gust and pressure in hourly forecasts
# ---------------------------------------------------------------------------

class TestHourlyForecastWindGust:
    def test_wind_gust_from_scalar(self, entity, current_coord, forecast_coord):
        """NWP/Ensemble v2: 10fg is normalized to the scalar wind_gust_speed."""
        current_coord.data = {}
        forecast_coord.data = [_future_entry(wind_gust_speed=11.5)]

        forecasts = entity._build_hourly_forecasts()
        assert len(forecasts) == 1
        assert forecasts[0].native_wind_gust_speed == pytest.approx(11.5)

    def test_wind_gust_none_when_absent(self, entity, current_coord, forecast_coord):
        """No wind_gust_speed in entry → native_wind_gust_speed is None."""
        current_coord.data = {}
        forecast_coord.data = [_future_entry()]  # no gust keys

        forecasts = entity._build_hourly_forecasts()
        assert forecasts[0].native_wind_gust_speed is None

    def test_wind_gust_zero_is_kept(self, entity, current_coord, forecast_coord):
        """A gust of 0 m/s is a valid value, not missing data."""
        current_coord.data = {}
        forecast_coord.data = [_future_entry(wind_gust_speed=0.0)]

        forecasts = entity._build_hourly_forecasts()
        assert forecasts[0].native_wind_gust_speed == pytest.approx(0.0)

    def test_wind_gust_independent_of_wind_speed(self, entity, current_coord, forecast_coord):
        """Mean wind comes from u10m/v10m, gust from its own scalar."""
        current_coord.data = {}
        forecast_coord.data = [_future_entry(u10m=1.0, v10m=0.0, wind_gust_speed=6.0)]

        forecasts = entity._build_hourly_forecasts()
        assert forecasts[0].native_wind_speed == pytest.approx(1.0)
        assert forecasts[0].native_wind_gust_speed == pytest.approx(6.0)

    def test_hourly_pressure(self, entity, current_coord, forecast_coord):
        """pressure (hPa, normalized from msl) → native_pressure."""
        current_coord.data = {}
        forecast_coord.data = [_future_entry(pressure=1017.9)]

        forecasts = entity._build_hourly_forecasts()
        assert forecasts[0].native_pressure == pytest.approx(1017.9)

    def test_hourly_pressure_none_when_absent(self, entity, current_coord, forecast_coord):
        current_coord.data = {}
        forecast_coord.data = [_future_entry()]

        forecasts = entity._build_hourly_forecasts()
        assert forecasts[0].native_pressure is None

    def test_wind_gust_from_nowcast_fx(self, current_coord, forecast_coord):
        """Nowcast: fx is mapped to wind_gust_speed directly (scalar, no components)."""
        nowcast_entity = GeoSphereWeatherEntity(
            current_coordinator=current_coord,
            forecast_coordinator=forecast_coord,
            entry_id="test_entry",
            model="nowcast-v1-15min-1km",
            location_name="Test",
            lon=16.37,
        )
        current_coord.data = {}
        forecast_coord.data = [_future_entry(wind_gust_speed=9.5)]

        forecasts = nowcast_entity._build_hourly_forecasts()
        assert len(forecasts) == 1
        assert forecasts[0].native_wind_gust_speed == pytest.approx(9.5)

    def test_wind_gust_none_for_nowcast_without_fx(self, current_coord, forecast_coord):
        """Nowcast entry without wind_gust_speed key → native_wind_gust_speed is None."""
        nowcast_entity = GeoSphereWeatherEntity(
            current_coordinator=current_coord,
            forecast_coordinator=forecast_coord,
            entry_id="test_entry",
            model="nowcast-v1-15min-1km",
            location_name="Test",
            lon=16.37,
        )
        current_coord.data = {}
        forecast_coord.data = [_future_entry()]  # no gust keys at all

        forecasts = nowcast_entity._build_hourly_forecasts()
        assert forecasts[0].native_wind_gust_speed is None


# ---------------------------------------------------------------------------
# Wind gust in daily forecasts (max gust aggregation)
# ---------------------------------------------------------------------------

@pytest.mark.usefixtures("midday")
class TestDailyForecastWindGust:
    def _day_entries_with_gust(
        self, day_offset: int, gusts: list[float | None]
    ) -> list:
        """Build hourly entries with explicit scalar gusts (None → key omitted)."""
        base_dt = (
            datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            + timedelta(days=day_offset)
        )
        entries = []
        for i, gust in enumerate(gusts):
            entry = {
                "datetime": (base_dt + timedelta(hours=i)).isoformat(),
                "t2m": 10.0,
                "rain_acc": 0.0,
                "snow_acc": 0.0,
                "rh2m": 65.0,
                "u10m": 1.0,
                "v10m": 0.0,
                "tcc": 0.3,
            }
            if gust is not None:
                entry["wind_gust_speed"] = gust
            entries.append(entry)
        return _whole_day(entries)

    def test_daily_gust_is_max_over_day(self, entity, current_coord, forecast_coord):
        """Daily wind_gust_speed is the maximum scalar gust across all hourly entries."""
        current_coord.data = {}
        forecast_coord.data = self._day_entries_with_gust(1, [5.0, 8.0, 6.0])

        forecasts = entity._build_daily_forecasts()
        assert len(forecasts) == 1
        assert forecasts[0].native_wind_gust_speed == pytest.approx(8.0)

    def test_daily_gust_none_when_no_gust_data(self, entity, current_coord, forecast_coord):
        """native_wind_gust_speed is None for a day without any gust values."""
        current_coord.data = {}
        base_dt = (
            datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            + timedelta(days=1)
        )
        entries = [
            {
                "datetime": (base_dt + timedelta(hours=i)).isoformat(),
                "t2m": 10.0,
                "rain_acc": 0.0,
                "snow_acc": 0.0,
                "rh2m": 65.0,
                "u10m": 2.0,
                "v10m": 2.0,
                "tcc": 0.3,
            }
            for i in range(4)
        ]
        forecast_coord.data = _whole_day(entries)

        forecasts = entity._build_daily_forecasts()
        assert forecasts[0].native_wind_gust_speed is None

    def test_daily_gust_skips_entries_without_gust(
        self, entity, current_coord, forecast_coord
    ):
        """Entries without a gust value are excluded from the gust aggregation."""
        current_coord.data = {}
        forecast_coord.data = self._day_entries_with_gust(1, [None, 5.0])

        forecasts = entity._build_daily_forecasts()
        assert forecasts[0].native_wind_gust_speed == pytest.approx(5.0)

    def test_daily_gust_from_nowcast_wind_gust_speed(self, entity, current_coord, forecast_coord):
        """Entries with wind_gust_speed (Nowcast) contribute to daily gust aggregation."""
        current_coord.data = {}
        base_dt = (
            datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            + timedelta(days=1)
        )
        entries = [
            {
                "datetime": (base_dt + timedelta(hours=i)).isoformat(),
                "t2m": 10.0,
                "rain_acc": 0.0,
                "snow_acc": 0.0,
                "rh2m": 65.0,
                "u10m": 1.0,
                "v10m": 0.0,
                "tcc": None,
                "wind_gust_speed": g,
            }
            for i, g in enumerate([7.0, 12.0, 9.0])
        ]
        forecast_coord.data = _whole_day(entries)

        forecasts = entity._build_daily_forecasts()
        assert forecasts[0].native_wind_gust_speed == pytest.approx(12.0)

    def test_daily_wind_max_none_when_no_wind_data(self, entity, current_coord, forecast_coord):
        """native_wind_speed is None for a day where all entries lack wind vector data."""
        current_coord.data = {}
        base_dt = (
            datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            + timedelta(days=1)
        )
        entries = [
            {
                "datetime": (base_dt + timedelta(hours=i)).isoformat(),
                "t2m": 10.0,
                "rain_acc": 0.0,
                "snow_acc": 0.0,
                "tcc": 0.5,
                # no u10m / v10m
            }
            for i in range(3)
        ]
        forecast_coord.data = _whole_day(entries)

        forecasts = entity._build_daily_forecasts()
        assert forecasts[0].native_wind_speed is None


class TestWindFromVector:
    """Alle Stellen, die Wind aus u10m/v10m ableiten, samt ihrer eigenen Regel
    für Windstille und fehlende Komponenten (Umstellung auf wind.py, #113)."""

    SPEED = math.sqrt(0.23**2 + 2.64**2)
    BEARING = (math.degrees(math.atan2(0.23, 2.64)) + 180) % 360

    def test_current_values(self, entity, forecast_coord):
        forecast_coord.data = [_future_entry(0, u10m=0.23, v10m=2.64)]
        assert entity.native_wind_speed == self.SPEED
        assert entity.wind_bearing == self.BEARING

    @pytest.mark.parametrize("calm", [0.0, None])
    def test_current_values_are_none_at_calm(self, entity, forecast_coord, calm):
        forecast_coord.data = [_future_entry(0, u10m=calm, v10m=calm)]
        assert entity.native_wind_speed is None
        assert entity.wind_bearing is None

    def test_current_values_with_one_component(self, entity, forecast_coord):
        forecast_coord.data = [_future_entry(0, u10m=None, v10m=-3.0)]
        assert entity.native_wind_speed == 3.0
        assert entity.wind_bearing == 0.0

    @pytest.mark.parametrize(("v10m", "condition"), [(9.9, "sunny"), (-10.1, "windy")])
    def test_condition(self, entity, forecast_coord, sun_high, v10m, condition):
        forecast_coord.data = [_future_entry(0, u10m=0.0, v10m=v10m)]
        with patch.object(entity, "_is_daytime", return_value=True):
            assert entity.condition == condition

    def test_hourly_row(self, entity, forecast_coord):
        forecast_coord.data = [_future_entry(u10m=0.23, v10m=2.64)]
        row = entity._build_hourly_forecasts()[0]
        assert row.native_wind_speed == self.SPEED
        assert row.wind_bearing == self.BEARING

    @pytest.mark.parametrize("calm", [0.0, None])
    def test_hourly_row_at_calm(self, entity, forecast_coord, calm):
        forecast_coord.data = [_future_entry(u10m=calm, v10m=calm)]
        row = entity._build_hourly_forecasts()[0]
        assert (row.native_wind_speed, row.wind_bearing) == (0.0, 180.0)

    @pytest.mark.parametrize(("vectors", "expected"), [
        ([(0.23, 2.64), (1.0, 1.0)], SPEED),       # Tagesmaximum
        ([(None, -3.0), (None, None)], 3.0),       # einseitig bzw. ganz fehlend
        ([(0.0, 0.0), (None, None)], 0.0),         # Windstille ist ein Wert
        ([(None, None), (None, None)], None),
    ])
    def test_daily_row(self, entity, forecast_coord, vectors, expected):
        noon = datetime.now(timezone.utc).replace(
            hour=11, minute=0, second=0, microsecond=0
        ) + timedelta(days=1)
        forecast_coord.data = _whole_day([
            _future_entry(datetime=(noon + timedelta(hours=i)).isoformat(), u10m=u, v10m=v)
            for i, (u, v) in enumerate(vectors)
        ])
        assert entity._build_daily_forecasts()[0].native_wind_speed == expected


# ---------------------------------------------------------------------------
# async_forecast_hourly / async_forecast_daily (integration of async path)
# ---------------------------------------------------------------------------

class TestAsyncForecastMethods:
    async def test_async_forecast_hourly_does_not_refresh(
        self, entity, current_coord, forecast_coord
    ):
        """Coordinator-Refresh darf nicht bei jedem Frontend-Aufruf ausgelöst werden."""
        current_coord.data = {}
        forecast_coord.data = []

        await entity.async_forecast_hourly()
        forecast_coord.async_request_refresh.assert_not_called()

    async def test_async_forecast_daily_does_not_refresh(
        self, entity, current_coord, forecast_coord
    ):
        """Coordinator-Refresh darf nicht bei jedem Frontend-Aufruf ausgelöst werden."""
        current_coord.data = {}
        forecast_coord.data = []

        await entity.async_forecast_daily()
        forecast_coord.async_request_refresh.assert_not_called()

    async def test_async_forecast_hourly_returns_list(
        self, entity, current_coord, forecast_coord
    ):
        current_coord.data = {}
        forecast_coord.data = [_future_entry()]

        result = await entity.async_forecast_hourly()
        assert isinstance(result, list)
        assert len(result) == 1

    async def test_async_forecast_daily_returns_list(
        self, entity, current_coord, forecast_coord
    ):
        current_coord.data = {}
        # Use entries far in the future so they form a full future day
        base = datetime.now(timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0
        ) + timedelta(days=1)
        entries = []
        for i in range(24):
            dt = base + timedelta(hours=i)
            entries.append(
                {
                    "datetime": dt.isoformat(),
                    "t2m": 15.0,
                    "rain_acc": 0.0,
                    "snow_acc": 0.0,
                    "rh2m": 60.0,
                    "u10m": 0.0,
                    "v10m": 0.0,
                    "tcc": 0.3,
                }
            )
        forecast_coord.data = _whole_day(entries)

        result = await entity.async_forecast_daily()
        assert isinstance(result, list)
        assert len(result) >= 1


# ---------------------------------------------------------------------------
# supported_features
# ---------------------------------------------------------------------------

def _make_entity(model: str, current_coord, forecast_coord):
    return GeoSphereWeatherEntity(
        current_coordinator=current_coord,
        forecast_coordinator=forecast_coord,
        entry_id="test_entry",
        model=model,
        location_name="WIEN HOHE WARTE",
        lon=16.37,
    )


class TestSupportedFeatures:
    def test_nwp_and_ensemble_have_same_features(self, current_coord, forecast_coord):
        """NWP und Ensemble bieten beide stündliche und tägliche Vorhersagen."""
        nwp = _make_entity("nwp-v2-1h-1km", current_coord, forecast_coord)
        ensemble = _make_entity("ensemble-v2-1h-1km", current_coord, forecast_coord)
        assert nwp.supported_features == ensemble.supported_features

    def test_nowcast_has_fewer_features_than_nwp(self, current_coord, forecast_coord):
        """Nowcast bietet nur stündliche Vorhersagen (kein Daily)."""
        nwp = _make_entity("nwp-v2-1h-1km", current_coord, forecast_coord)
        nowcast = _make_entity("nowcast-v1-15min-1km", current_coord, forecast_coord)
        assert nowcast.supported_features != nwp.supported_features

    def test_nowcast_features_are_subset_of_nwp(self, current_coord, forecast_coord):
        """Alle Nowcast-Features sind in NWP enthalten (Nowcast ⊂ NWP)."""
        nwp = _make_entity("nwp-v2-1h-1km", current_coord, forecast_coord)
        nowcast = _make_entity("nowcast-v1-15min-1km", current_coord, forecast_coord)
        assert (nwp.supported_features & nowcast.supported_features) == nowcast.supported_features


# ---------------------------------------------------------------------------
# _resolve_tcc_with_context – cloud-cover fallback chain
# ---------------------------------------------------------------------------

def _nowcast_entity(current_coord, nowcast_coord, all_coords=None):
    """Helper: build a Nowcast entity with an optional all_forecast_coordinators dict."""
    return GeoSphereWeatherEntity(
        current_coordinator=current_coord,
        forecast_coordinator=nowcast_coord,
        entry_id="test_entry",
        model="nowcast-v1-15min-1km",
        location_name="Test",
        lon=16.37,
        all_forecast_coordinators=all_coords or {},
    )


def _nwp_entry_with_tcc(hours_ahead: float, tcc: float) -> dict:
    dt = datetime.now(timezone.utc) + timedelta(hours=hours_ahead)
    return {"datetime": dt.isoformat(), "tcc": tcc}


def _resolve_tcc(entity, dt):
    """Bewölkung eines Nowcast-Eintrags, aufgelöst wie in _build_hourly_forecasts."""
    return entity._resolve_tcc_with_context(
        dt, entity._prepare_nowcast_tcc_context(), datetime.now(timezone.utc)
    )


@pytest.mark.usefixtures("sun_high")
class TestResolveTccForNowcast:
    """Unit-Tests für GeoSphereWeatherEntity._resolve_tcc_with_context."""

    # ── 4. No sources ──────────────────────────────────────────────────────

    def test_returns_none_when_no_sources(self):
        coord = MagicMock()
        coord.data = None
        entity = _nowcast_entity(None, coord, {})
        dt = datetime.now(timezone.utc) + timedelta(minutes=30)
        assert _resolve_tcc(entity, dt) is None

    # ── 3. TAWES only ─────────────────────────────────────────────────────

    def test_tawes_only_full_sun(self):
        """SO=600 (full sun) → tcc_proxy = 0.0."""
        current = MagicMock()
        current.data = {"SO": 600}
        entity = _nowcast_entity(current, MagicMock(), {})
        result = _resolve_tcc(entity, datetime.now(timezone.utc) + timedelta(minutes=30))
        assert result == pytest.approx(0.0)

    def test_tawes_only_overcast(self):
        """SO=0 (no sun) → tcc_proxy = 1.0."""
        current = MagicMock()
        current.data = {"SO": 0}
        entity = _nowcast_entity(current, MagicMock(), {})
        result = _resolve_tcc(entity, datetime.now(timezone.utc) + timedelta(minutes=30))
        assert result == pytest.approx(1.0)

    def test_tawes_only_half_covered(self):
        """SO=300 (half sun) → tcc_proxy = 0.5."""
        current = MagicMock()
        current.data = {"SO": 300}
        entity = _nowcast_entity(current, MagicMock(), {})
        result = _resolve_tcc(entity, datetime.now(timezone.utc) + timedelta(minutes=30))
        assert result == pytest.approx(0.5)

    def test_tawes_only_so_missing_returns_none(self):
        """SO not in TAWES data → no proxy → None."""
        current = MagicMock()
        current.data = {"TL": 18.0}  # no SO key
        entity = _nowcast_entity(current, MagicMock(), {})
        result = _resolve_tcc(entity, datetime.now(timezone.utc) + timedelta(minutes=30))
        assert result is None

    def test_tawes_only_constant_across_timesteps(self):
        """Without NWP, the same tcc_proxy is returned for all future timesteps."""
        current = MagicMock()
        current.data = {"SO": 0}  # overcast
        entity = _nowcast_entity(current, MagicMock(), {})
        t1 = _resolve_tcc(entity, datetime.now(timezone.utc) + timedelta(minutes=15))
        t2 = _resolve_tcc(entity, datetime.now(timezone.utc) + timedelta(hours=2))
        assert t1 == pytest.approx(t2)

    # ── 2. NWP only ───────────────────────────────────────────────────────

    @pytest.mark.parametrize(("minutes_ahead", "tcc"), [(50, 0.2), (70, 0.2), (80, 0.9)])
    def test_nwp_only_returns_the_hour_the_entry_lies_in(self, minutes_ahead, tcc):
        """Der Eintrag beschreibt die 15 min davor: +70 min beginnt noch in der ersten Stunde."""
        nwp_coord = MagicMock()
        nwp_coord.data = [
            _nwp_entry_with_tcc(0, 0.2),
            _nwp_entry_with_tcc(1, 0.9),
        ]
        entity = _nowcast_entity(None, MagicMock(), {"nwp-v2-1h-1km": nwp_coord})
        dt = datetime.now(timezone.utc) + timedelta(minutes=minutes_ahead)
        assert _resolve_tcc(entity, dt) == pytest.approx(tcc)

    def test_nwp_only_no_data_returns_none(self):
        """NWP coordinator exists but has no data → falls back to None."""
        nwp_coord = MagicMock()
        nwp_coord.data = None
        entity = _nowcast_entity(None, MagicMock(), {"nwp-v2-1h-1km": nwp_coord})
        result = _resolve_tcc(entity, datetime.now(timezone.utc) + timedelta(minutes=30))
        assert result is None

    # ── 1. NWP + TAWES blend ──────────────────────────────────────────────

    def test_blend_at_t0_is_tawes(self):
        """At t=now the result should equal tcc_tawes (w_nwp=0)."""
        current = MagicMock()
        current.data = {"SO": 0}  # tcc_tawes = 1.0
        nwp_coord = MagicMock()
        nwp_coord.data = [_nwp_entry_with_tcc(-0.5, 0.0)]  # tcc_nwp = 0.0
        entity = _nowcast_entity(current, MagicMock(), {"nwp-v2-1h-1km": nwp_coord})
        result = _resolve_tcc(entity, datetime.now(timezone.utc))
        assert result == pytest.approx(1.0, abs=0.05)  # close to TAWES at t=0

    def test_blend_at_3h_is_nwp(self):
        """At t=3h the result should equal tcc_nwp (w_nwp=1)."""
        current = MagicMock()
        current.data = {"SO": 0}  # tcc_tawes = 1.0
        nwp_coord = MagicMock()
        nwp_coord.data = [_nwp_entry_with_tcc(2.5, 0.2)]  # tcc_nwp = 0.2
        entity = _nowcast_entity(current, MagicMock(), {"nwp-v2-1h-1km": nwp_coord})
        dt = datetime.now(timezone.utc) + timedelta(hours=3)
        result = _resolve_tcc(entity, dt)
        assert result == pytest.approx(0.2, abs=0.05)  # close to NWP at t=3h

    def test_blend_midpoint_is_average(self):
        """At t=1.5h (halfway) the result should be the mean of tcc_tawes and tcc_nwp."""
        current = MagicMock()
        current.data = {"SO": 0}   # tcc_tawes = 1.0
        nwp_coord = MagicMock()
        nwp_coord.data = [_nwp_entry_with_tcc(1, 0.0)]  # tcc_nwp = 0.0
        entity = _nowcast_entity(current, MagicMock(), {"nwp-v2-1h-1km": nwp_coord})
        dt = datetime.now(timezone.utc) + timedelta(hours=1, minutes=30)
        result = _resolve_tcc(entity, dt)
        assert result == pytest.approx(0.5, abs=0.05)

    def test_blend_increases_when_nwp_cloudier(self):
        """Result should be monotonically increasing when NWP > TAWES."""
        current = MagicMock()
        current.data = {"SO": 600}  # tcc_tawes = 0.0 (clear)
        nwp_coord = MagicMock()
        nwp_coord.data = [_nwp_entry_with_tcc(h - 0.5, 1.0) for h in range(4)]  # overcast
        entity = _nowcast_entity(current, MagicMock(), {"nwp-v2-1h-1km": nwp_coord})
        times = [datetime.now(timezone.utc) + timedelta(minutes=m) for m in [15, 60, 120, 180]]
        results = [_resolve_tcc(entity, t) for t in times]
        assert results == sorted(results)

    # ── Integration: hourly forecasts use resolved tcc ─────────────────────

    def test_nowcast_hourly_condition_uses_resolved_tcc(self):
        """End-to-end: Nowcast hourly forecast shows 'cloudy' when TAWES says overcast."""
        current = MagicMock()
        current.data = {"SO": 0}  # overcast
        nowcast_coord = MagicMock()
        dt = datetime.now(timezone.utc) + timedelta(minutes=30)
        nowcast_coord.data = [{"datetime": dt.isoformat(), "t2m": 15.0, "rh2m": 80.0}]
        entity = _nowcast_entity(current, nowcast_coord, {})
        forecasts = entity._build_hourly_forecasts()
        assert len(forecasts) == 1
        assert forecasts[0]["condition"] in ("cloudy", "partlycloudy", "windy-variant")

    def test_nowcast_hourly_condition_unknown_without_sources(self):
        """Without TAWES or NWP the sky is unknown, not sunny/clear-night (#155)."""
        nowcast_coord = MagicMock()
        dt = datetime.now(timezone.utc) + timedelta(minutes=30)
        nowcast_coord.data = [{"datetime": dt.isoformat(), "t2m": 15.0}]
        entity = _nowcast_entity(None, nowcast_coord, {})
        forecasts = entity._build_hourly_forecasts()
        assert len(forecasts) == 1
        assert forecasts[0]["condition"] is None


# ---------------------------------------------------------------------------
# _build_daily_forecasts – Open-Meteo blending
# ---------------------------------------------------------------------------

def _om_coordinator(days: list[dict]) -> MagicMock:
    coord = MagicMock()
    coord.data = days
    return coord


def _om_day(offset: int, condition: str = "sunny", t_max: float = 22.0) -> dict:
    """Build a minimal Open-Meteo daily entry (as returned by fetch_open_meteo_daily)."""
    d = datetime.now(timezone.utc).date() + timedelta(days=offset)
    dt_utc = datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
    return {
        "datetime": dt_utc.isoformat(),
        "condition": condition,
        "native_temperature": t_max,
        "native_templow": t_max - 10.0,
        "native_precipitation": 0.0,
        "is_daytime": True,
    }


@pytest.mark.usefixtures("midday")
class TestBuildDailyForecastsWithOpenMeteo:
    """Verify the GeoSphere + Open-Meteo blending logic in _build_daily_forecasts."""

    def _entity_with_om(self, forecast_coord, om_coord, lon: float = 16.37):
        return GeoSphereWeatherEntity(
            current_coordinator=None,
            forecast_coordinator=forecast_coord,
            entry_id="test_entry",
            model="nwp-v2-1h-1km",
            location_name="Test",
            lon=lon,
            open_meteo_coordinator=om_coord,
        )

    def _gs_day_entries(self, day_offset: int, count: int = 24) -> list[dict]:
        """Generate `count` hourly NWP entries starting at midnight UTC on day+offset."""
        base = (
            datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            + timedelta(days=day_offset)
        )
        return [
            {
                "datetime": (base + timedelta(hours=i)).isoformat(),
                "t2m": 15.0,
                "rain_acc": 0.0,
                "snow_acc": 0.0,
                "rh2m": 65.0,
                "u10m": 1.0,
                "v10m": 0.0,
                "tcc": 0.3,
            }
            for i in range(count)
        ]

    def test_gs_complete_day_preferred_over_om(self, forecast_coord):
        """A GeoSphere day with all of its local hours wins over the OM entry for that date."""
        om = _om_coordinator([_om_day(1, condition="pouring")])
        entity = self._entity_with_om(forecast_coord, om)
        forecast_coord.data = _whole_day(self._gs_day_entries(day_offset=1, count=24))

        forecasts = entity._build_daily_forecasts()

        tomorrow_key = (datetime.now(timezone.utc).date() + timedelta(days=1)).isoformat()
        match = [f for f in forecasts if f["datetime"].startswith(tomorrow_key)]
        assert len(match) == 1
        # GeoSphere's condition (cloudy/sunny/etc) was used, not "pouring" from OM
        assert match[0]["condition"] != "pouring"

    def test_incomplete_gs_day_falls_through_to_om(self, forecast_coord):
        """A day with GeoSphere coverage only until 11:00 UTC (local ≈12h) uses OM."""
        forecast_coord.data = self._gs_day_entries(day_offset=1, count=12)
        om = _om_coordinator([_om_day(1, condition="pouring")])
        entity = self._entity_with_om(forecast_coord, om)

        forecasts = entity._build_daily_forecasts()

        tomorrow_key = (datetime.now(timezone.utc).date() + timedelta(days=1)).isoformat()
        match = [f for f in forecasts if f["datetime"].startswith(tomorrow_key)]
        assert len(match) == 1
        assert match[0]["condition"] == "pouring"

    def test_incomplete_gs_day_dropped_while_om_has_no_data(self, forecast_coord):
        """Fällt Open-Meteo aus, erscheint ein angebrochener Tag trotzdem nicht (#156)."""
        forecast_coord.data = self._gs_day_entries(day_offset=1, count=12)
        om = _om_coordinator([])
        om.data = None

        assert self._entity_with_om(forecast_coord, om)._build_daily_forecasts() == []

    def test_today_always_uses_gs_even_with_one_entry(self, forecast_coord):
        """Today's GeoSphere data is always preferred, regardless of coverage hour."""
        base = datetime.now(timezone.utc) - timedelta(minutes=30)
        forecast_coord.data = [{
            "datetime": base.isoformat(),
            "t2m": 20.0,
            "rain_acc": 0.0, "snow_acc": 0.0,
            "rh2m": 60.0, "u10m": 0.0, "v10m": 0.0, "tcc": 0.3,
        }]
        om = _om_coordinator([_om_day(0, condition="pouring")])
        entity = self._entity_with_om(forecast_coord, om)

        forecasts = entity._build_daily_forecasts()

        today_key = datetime.now(timezone.utc).date().isoformat()
        match = [f for f in forecasts if f["datetime"].startswith(today_key)]
        assert len(match) == 1
        assert match[0]["condition"] != "pouring"

    def test_all_days_from_om_when_gs_absent(self, forecast_coord):
        """When GeoSphere has no data, all days come from Open-Meteo."""
        forecast_coord.data = []
        om = _om_coordinator([_om_day(i, condition="sunny") for i in range(7)])
        entity = self._entity_with_om(forecast_coord, om)

        forecasts = entity._build_daily_forecasts()

        assert len(forecasts) == 7
        assert all(f["condition"] == "sunny" for f in forecasts)

    def test_capped_at_14_days(self, forecast_coord):
        """Result never exceeds 14 entries even when configured at maximum (14)."""
        forecast_coord.data = []
        om = _om_coordinator([_om_day(i) for i in range(20)])
        entity = GeoSphereWeatherEntity(
            current_coordinator=None,
            forecast_coordinator=forecast_coord,
            entry_id="test_entry",
            model="nwp-v2-1h-1km",
            location_name="Test",
            lon=16.37,
            open_meteo_coordinator=om,
            open_meteo_forecast_days=14,
        )

        forecasts = entity._build_daily_forecasts()

        assert len(forecasts) <= 14

    def test_gs_only_without_om_coordinator_unchanged(self, forecast_coord):
        """Without OM coordinator, behaviour is the same as before (≤7 GS days)."""
        all_entries: list[dict] = []
        for d in range(1, 11):
            all_entries.extend(self._gs_day_entries(day_offset=d))
        forecast_coord.data = all_entries
        entity = GeoSphereWeatherEntity(
            current_coordinator=None,
            forecast_coordinator=forecast_coord,
            entry_id="test",
            model="nwp-v2-1h-1km",
            location_name="Test",
            lon=16.37,
            # no open_meteo_coordinator
        )

        forecasts = entity._build_daily_forecasts()

        assert len(forecasts) <= 7

    def test_om_absent_returns_gs_days(self, forecast_coord):
        """When OM coordinator has no data, result is GS days only (no crash)."""
        forecast_coord.data = _whole_day(self._gs_day_entries(day_offset=1, count=24))
        om = _om_coordinator([])  # empty data
        entity = self._entity_with_om(forecast_coord, om)

        forecasts = entity._build_daily_forecasts()

        assert len(forecasts) == 1

    def test_tail_days_filled_by_om(self, forecast_coord):
        """Days beyond GeoSphere's ~3-day horizon come from Open-Meteo."""
        # GS covers only day+1 (complete)
        forecast_coord.data = _whole_day(self._gs_day_entries(day_offset=1, count=24))
        # OM covers days 1-10
        om = _om_coordinator([_om_day(i, condition="cloudy") for i in range(1, 11)])
        entity = self._entity_with_om(forecast_coord, om)

        forecasts = entity._build_daily_forecasts()

        # day+1: GeoSphere (not "cloudy" from OM)
        day1 = (datetime.now(timezone.utc).date() + timedelta(days=1)).isoformat()
        day1_entries = [f for f in forecasts if f["datetime"].startswith(day1)]
        assert day1_entries[0]["condition"] != "cloudy"

        # days 2+ should come from OM and be "cloudy"
        day2 = (datetime.now(timezone.utc).date() + timedelta(days=2)).isoformat()
        day2_entries = [f for f in forecasts if f["datetime"].startswith(day2)]
        assert len(day2_entries) == 1
        assert day2_entries[0]["condition"] == "cloudy"

    def test_om_forecast_days_limit(self, forecast_coord):
        """open_meteo_forecast_days=5 restricts result to at most 5 entries."""
        forecast_coord.data = []
        om = _om_coordinator([_om_day(i) for i in range(10)])
        entity = GeoSphereWeatherEntity(
            current_coordinator=None,
            forecast_coordinator=forecast_coord,
            entry_id="test_entry",
            model="nwp-v2-1h-1km",
            location_name="Test",
            lon=16.37,
            open_meteo_coordinator=om,
            open_meteo_forecast_days=5,
        )

        forecasts = entity._build_daily_forecasts()

        assert len(forecasts) == 5

    def test_om_forecast_days_minimum(self, forecast_coord):
        """open_meteo_forecast_days=3 restricts result to at most 3 entries."""
        forecast_coord.data = []
        om = _om_coordinator([_om_day(i) for i in range(10)])
        entity = GeoSphereWeatherEntity(
            current_coordinator=None,
            forecast_coordinator=forecast_coord,
            entry_id="test_entry",
            model="nwp-v2-1h-1km",
            location_name="Test",
            lon=16.37,
            open_meteo_coordinator=om,
            open_meteo_forecast_days=3,
        )

        forecasts = entity._build_daily_forecasts()

        assert len(forecasts) == 3


# ---------------------------------------------------------------------------
# attribution property
# ---------------------------------------------------------------------------

class TestAttribution:
    def test_attribution_without_om_returns_geosphere_only(self, entity):
        assert "GeoSphere" in entity.attribution
        assert "Open-Meteo" not in entity.attribution

    def test_attribution_with_om_data_includes_open_meteo(self, forecast_coord):
        om = _om_coordinator([_om_day(1)])
        ent = GeoSphereWeatherEntity(
            current_coordinator=None,
            forecast_coordinator=forecast_coord,
            entry_id="x",
            model="nwp-v2-1h-1km",
            location_name="Test",
            lon=16.0,
            open_meteo_coordinator=om,
        )
        assert "Open-Meteo" in ent.attribution

    def test_attribution_with_om_coordinator_but_no_data_returns_geosphere_only(
        self, forecast_coord
    ):
        om = _om_coordinator([])
        om.data = None
        ent = GeoSphereWeatherEntity(
            current_coordinator=None,
            forecast_coordinator=forecast_coord,
            entry_id="x",
            model="nwp-v2-1h-1km",
            location_name="Test",
            lon=16.0,
            open_meteo_coordinator=om,
        )
        assert "Open-Meteo" not in ent.attribution


# ---------------------------------------------------------------------------
# Platform setup (async_setup_entry) and listener wiring
# ---------------------------------------------------------------------------

class TestPlatformSetup:
    """async_setup_entry reicht Standort und Modelle an die Wetterentitäten durch."""

    NWP = "nwp-v2-1h-1km"
    ENSEMBLE = "ensemble-v2-1h-1km"

    @staticmethod
    def _setup_args(data, options=None, models=(NWP,)):
        runtime = GeoSphereRuntimeData(forecasts={model: MagicMock() for model in models})
        hass = MagicMock()
        entry = MagicMock()
        entry.runtime_data = runtime
        entry.entry_id = "entry1"
        entry.title = "Wien"
        entry.data = data
        entry.options = options or {}
        return hass, entry, runtime, MagicMock()

    async def test_passes_location_from_entry_data(self):
        hass, entry, runtime, add_entities = self._setup_args({
            CONF_NAME: "Wien",
            CONF_LATITUDE: 48.2,
            CONF_LONGITUDE: 16.37,
            CONF_FORECAST_MODELS: [self.NWP],
        })

        await async_setup_entry(hass, entry, add_entities)

        (entities,) = add_entities.call_args[0]
        assert len(entities) == 1
        assert entities[0]._lat == 48.2
        assert entities[0]._lon == 16.37
        assert runtime.active_unique_ids == {f"geosphere_plus_entry1_{self.NWP}"}

    async def test_options_override_location_and_models(self):
        hass, entry, _, add_entities = self._setup_args(
            {
                CONF_LATITUDE: 48.2,
                CONF_LONGITUDE: 16.37,
                CONF_FORECAST_MODELS: [self.NWP],
            },
            options={
                CONF_LATITUDE: 47.07,
                CONF_LONGITUDE: 15.44,
                CONF_FORECAST_MODELS: [self.NWP, self.ENSEMBLE],
                CONF_OPEN_METEO_FORECAST_DAYS: 10,
            },
            models=(self.NWP, self.ENSEMBLE),
        )

        await async_setup_entry(hass, entry, add_entities)

        (entities,) = add_entities.call_args[0]
        assert [e._model for e in entities] == [self.NWP, self.ENSEMBLE]
        assert all(e._lat == 47.07 and e._lon == 15.44 for e in entities)
        assert all(e._open_meteo_forecast_days == 10 for e in entities)

    async def test_legacy_entry_without_model_list_uses_default_model(self):
        hass, entry, _, add_entities = self._setup_args(
            {CONF_LATITUDE: 48.2, CONF_LONGITUDE: 16.37}
        )

        await async_setup_entry(hass, entry, add_entities)

        (entities,) = add_entities.call_args[0]
        assert [e._model for e in entities] == [self.NWP]

    async def test_no_models_creates_no_entities(self):
        hass, entry, runtime, add_entities = self._setup_args(
            {CONF_LATITUDE: 48.2, CONF_LONGITUDE: 16.37, CONF_FORECAST_MODELS: []},
            models=(),
        )

        await async_setup_entry(hass, entry, add_entities)

        add_entities.assert_called_once_with([])
        assert runtime.active_unique_ids == set()


class TestAddedToHass:
    """Die Entität hört auch auf den TAWES- und den Open-Meteo-Coordinator."""

    async def test_registers_listeners_on_optional_coordinators(self, forecast_coord):
        current, open_meteo = MagicMock(), MagicMock()
        ent = GeoSphereWeatherEntity(
            current_coordinator=current,
            forecast_coordinator=forecast_coord,
            entry_id="x",
            model="nwp-v2-1h-1km",
            location_name="Test",
            open_meteo_coordinator=open_meteo,
        )

        await ent.async_added_to_hass()

        current.async_add_listener.assert_called_once_with(ent.async_write_ha_state)
        open_meteo.async_add_listener.assert_called_once_with(
            ent._handle_secondary_update
        )

    async def test_without_optional_coordinators_registers_nothing(self, forecast_coord):
        ent = GeoSphereWeatherEntity(
            current_coordinator=None,
            forecast_coordinator=forecast_coord,
            entry_id="x",
            model="nwp-v2-1h-1km",
            location_name="Test",
        )

        await ent.async_added_to_hass()

        forecast_coord.async_add_listener.assert_not_called()

    async def test_registers_listeners_on_sibling_nwp_and_nowcast_when_tawes_present(
        self, forecast_coord
    ):
        current, nwp, nowcast = MagicMock(), MagicMock(), MagicMock()
        ent = GeoSphereWeatherEntity(
            current_coordinator=current,
            forecast_coordinator=forecast_coord,
            entry_id="x",
            model="ensemble-v2-1h-1km",
            location_name="Test",
            all_forecast_coordinators={
                "ensemble-v2-1h-1km": forecast_coord,
                "nwp-v2-1h-1km": nwp,
                "nowcast-v1-15min-1km": nowcast,
            },
        )

        await ent.async_added_to_hass()

        current.async_add_listener.assert_called_once_with(ent.async_write_ha_state)
        nwp.async_add_listener.assert_called_once_with(ent.async_write_ha_state)
        nowcast.async_add_listener.assert_called_once_with(ent.async_write_ha_state)
        forecast_coord.async_add_listener.assert_not_called()

    async def test_nowcast_pushes_forecasts_on_tawes_and_nwp_updates(self, forecast_coord):
        current, nwp = MagicMock(), MagicMock()
        ent = GeoSphereWeatherEntity(
            current_coordinator=current,
            forecast_coordinator=forecast_coord,
            entry_id="x",
            model="nowcast-v1-15min-1km",
            location_name="Test",
            all_forecast_coordinators={
                "nowcast-v1-15min-1km": forecast_coord,
                "nwp-v2-1h-1km": nwp,
            },
        )

        await ent.async_added_to_hass()

        current.async_add_listener.assert_called_once_with(ent._handle_secondary_update)
        nwp.async_add_listener.assert_called_once_with(ent._handle_secondary_update)
        forecast_coord.async_add_listener.assert_not_called()

    @pytest.mark.parametrize("current", [None, MagicMock()])
    async def test_nowcast_listens_to_ensemble(self, forecast_coord, current):
        """Ensemble liefert dem Nowcast Bewölkung, mit und ohne Station (#158)."""
        ensemble = MagicMock()
        ent = GeoSphereWeatherEntity(
            current_coordinator=current,
            forecast_coordinator=forecast_coord,
            entry_id="x",
            model="nowcast-v1-15min-1km",
            location_name="Test",
            all_forecast_coordinators={
                "nowcast-v1-15min-1km": forecast_coord,
                "ensemble-v2-1h-1km": ensemble,
            },
        )

        await ent.async_added_to_hass()

        ensemble.async_add_listener.assert_called_once_with(ent._handle_secondary_update)

    async def test_nwp_does_not_listen_to_ensemble(self, forecast_coord):
        ensemble = MagicMock()
        ent = GeoSphereWeatherEntity(
            current_coordinator=MagicMock(),
            forecast_coordinator=forecast_coord,
            entry_id="x",
            model="nwp-v2-1h-1km",
            location_name="Test",
            all_forecast_coordinators={
                "nwp-v2-1h-1km": forecast_coord,
                "ensemble-v2-1h-1km": ensemble,
            },
        )

        await ent.async_added_to_hass()

        ensemble.async_add_listener.assert_not_called()

    async def test_nowcast_without_tawes_still_listens_to_nwp(self, forecast_coord):
        nwp = MagicMock()
        ent = GeoSphereWeatherEntity(
            current_coordinator=None,
            forecast_coordinator=forecast_coord,
            entry_id="x",
            model="nowcast-v1-15min-1km",
            location_name="Test",
            all_forecast_coordinators={
                "nowcast-v1-15min-1km": forecast_coord,
                "nwp-v2-1h-1km": nwp,
            },
        )

        await ent.async_added_to_hass()

        nwp.async_add_listener.assert_called_once_with(ent._handle_secondary_update)
        forecast_coord.async_add_listener.assert_not_called()


# ---------------------------------------------------------------------------
# Gewitter (NWP-sy) und gefrierender Regen (Nowcast-pt) bei gemessenem Niederschlag
# ---------------------------------------------------------------------------

def _stamp(minutes: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()


def _precip_entity(current_coord, *, pt=None, pt_age_min=0.0, sy=None):
    """NWP-Entität mit optionalem Nowcast-Koordinator (pt) und sy der laufenden Stunde."""
    nwp = MagicMock()
    nwp.data = [] if sy is None else [{"datetime": _stamp(-10), "sy": sy}]
    coords = {"nwp-v2-1h-1km": nwp}
    if pt is not None:
        nowcast = MagicMock()
        nowcast.data = [{"datetime": _stamp(-pt_age_min), "pt": pt}]
        coords["nowcast-v1-15min-1km"] = nowcast
    return GeoSphereWeatherEntity(
        current_coordinator=current_coord,
        forecast_coordinator=nwp,
        entry_id="test_entry",
        model="nwp-v2-1h-1km",
        location_name="Test",
        lon=16.37,
        all_forecast_coordinators=coords,
    )


@pytest.mark.usefixtures("sun_high")
class TestPrecipitationSources:
    def _wet(self, coord, rr=0.5, tl=5.0, tp=4.0):
        coord.data = {"RR": rr, "TL": tl, "TP": tp, "RF": 90.0, "FF": 2.0, "SO": 0}

    def test_thunder_symbol_gives_lightning_rainy(self, current_coord):
        self._wet(current_coord, tl=12.0, tp=10.0)
        assert _precip_entity(current_coord, sy=27).condition == "lightning-rainy"

    def test_thunder_symbol_wins_over_snow(self, current_coord):
        # wie in der Vorhersage: sy 31/32 (Gewitter mit Schnee) → lightning-rainy
        self._wet(current_coord, tl=-1.0, tp=-2.0)
        assert _precip_entity(current_coord, sy=31).condition == "lightning-rainy"

    def test_thunder_symbol_wins_over_freezing_rain(self, current_coord):
        self._wet(current_coord, tl=-2.0, tp=-2.5)
        assert _precip_entity(current_coord, sy=27, pt=3).condition == "lightning-rainy"

    @pytest.mark.parametrize("offset_min", [-70, 10])
    def test_thunder_symbol_outside_current_hour_is_ignored(self, current_coord, offset_min):
        self._wet(current_coord, tl=12.0, tp=10.0)
        entity = _precip_entity(current_coord, sy=27)
        entity.coordinator.data = [{"datetime": _stamp(offset_min), "sy": 27}]
        assert entity.condition == "rainy"

    def test_non_nwp_entity_reads_thunder_symbol_from_nwp_coordinator(self, current_coord):
        self._wet(current_coord, tl=12.0, tp=10.0)
        ensemble, nwp = MagicMock(), MagicMock()
        ensemble.data = []
        nwp.data = [{"datetime": _stamp(-10), "sy": 27}]
        entity = GeoSphereWeatherEntity(
            current_coordinator=current_coord,
            forecast_coordinator=ensemble,
            entry_id="test_entry",
            model="ensemble-v2-1h-1km",
            location_name="Test",
            lon=16.37,
            all_forecast_coordinators={
                "ensemble-v2-1h-1km": ensemble,
                "nwp-v2-1h-1km": nwp,
            },
        )
        assert entity.condition == "lightning-rainy"

    def test_thunder_symbol_without_precipitation_is_ignored(self, current_coord):
        current_coord.data = {"RR": 0.0, "TL": 15.0, "TP": 5.0, "RF": 50.0, "FF": 2.0, "SO": 600}
        assert _precip_entity(current_coord, sy=27).condition != "lightning-rainy"

    def test_non_thunder_symbol_is_ignored(self, current_coord):
        self._wet(current_coord, tl=10.0, tp=9.0)
        assert _precip_entity(current_coord, sy=9).condition == "rainy"

    def test_freezing_rain_gives_snowy_rainy(self, current_coord):
        # unter 0 °C am Boden, aber pt 3: Regen aus einer warmen Schicht
        self._wet(current_coord, tl=-2.0, tp=-2.5)
        assert _precip_entity(current_coord, pt=3).condition == "snowy-rainy"

    def test_stale_freezing_rain_step_is_ignored(self, current_coord):
        self._wet(current_coord, tl=-2.0, tp=-2.5)
        assert _precip_entity(current_coord, pt=3, pt_age_min=40).condition == "snowy"

    def test_unusable_nowcast_entries_are_skipped(self, current_coord):
        # Einträge ohne/mit kaputtem Zeitstempel und ein nicht-numerischer pt
        # ergeben keinen Typ → Art aus der Feuchttemperatur (kalt → Schnee)
        self._wet(current_coord, tl=-2.0, tp=-2.5)
        entity = _precip_entity(current_coord, pt=3)
        entity._all_forecast_coordinators["nowcast-v1-15min-1km"].data = [
            {"pt": 3},
            {"datetime": "kein Zeitstempel", "pt": 3},
            {"datetime": "2026-11-28T06:00:00", "pt": 3},
            {"datetime": _stamp(0), "pt": "x"},
        ]
        assert entity.condition == "snowy"

    @pytest.mark.parametrize("pt", [1, 5, 7, 255])
    def test_other_pt_codes_leave_phase_to_wet_bulb(self, current_coord, pt):
        self._wet(current_coord, tl=8.0, tp=7.0)
        assert _precip_entity(current_coord, pt=pt).condition == "rainy"


@pytest.mark.usefixtures("sun_high")
class TestNowcastFreezingRain:
    """Ohne TAWES: gefrierender Regen (pt 3) wie in der Stations-Condition als snowy-rainy."""

    def _entity(self, entries):
        no_station = MagicMock()
        no_station.data = {}
        nowcast = MagicMock()
        nowcast.data = entries
        return _nowcast_entity(no_station, nowcast)

    def test_current_condition_freezing_rain(self):
        entity = self._entity([_future_entry(0.1, rain_acc=0.5, pt=3)])
        assert entity.condition == "snowy-rainy"

    def test_current_condition_plain_rain_unchanged(self):
        entity = self._entity([_future_entry(0.1, rain_acc=0.5, pt=1)])
        assert entity.condition == "rainy"

    def test_freezing_rain_code_without_precipitation_is_ignored(self):
        entity = self._entity([_future_entry(0.1, rain_acc=0.0, pt=3)])
        assert entity.condition not in ("snowy-rainy", "rainy")

    def test_hourly_forecast_freezing_rain(self):
        entity = self._entity([
            _future_entry(0.1, rain_acc=0.5, pt=3),
            _future_entry(2, rain_acc=0.5, pt=1),
        ])
        conditions = [f["condition"] for f in entity._build_hourly_forecasts()]
        assert conditions[:2] == ["snowy-rainy", "rainy"]

    def test_heavy_freezing_rain_overrides_pouring(self):
        entity = self._entity([_future_entry(0.1, rain_acc=6.0, pt=3)])
        assert entity.condition == "snowy-rainy"
        assert entity._build_hourly_forecasts()[0]["condition"] == "snowy-rainy"


class TestParseDt:
    @pytest.mark.parametrize(
        "value", [None, 12345, "kein Zeitstempel", "2026-11-28T06:00:00"]
    )
    def test_invalid_values_give_none(self, value):
        assert _parse_dt(value) is None

    def test_z_suffix_is_utc(self):
        assert _parse_dt("2026-11-28T06:00:00Z") == datetime(2026, 11, 28, 6, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# Abgelaufener Cache (#74): coordinator.data behält nach einem Fehler den
# alten Wert, gültig ist er nur bei last_update_success.
# ---------------------------------------------------------------------------

class TestStaleCoordinatorData:
    _STALE_TAWES = {"TL": 30.0, "RF": 99.0, "RR": 5.0, "FF": 0.5, "SO": 0}

    def test_stale_tawes_values_not_used(self, entity, current_coord, forecast_coord):
        current_coord.data = dict(self._STALE_TAWES)
        current_coord.last_update_success = False
        forecast_coord.data = [_future_entry(hours_ahead=0, t2m=12.0, rh2m=70.0)]

        assert entity.native_temperature == 12.0
        assert entity.humidity == 70.0
        assert entity.native_dew_point is None

    def test_stale_tawes_condition_falls_back_to_forecast(
        self, entity, current_coord, forecast_coord
    ):
        current_coord.data = dict(self._STALE_TAWES)  # wäre "pouring"
        current_coord.last_update_success = False
        forecast_coord.data = [_future_entry(hours_ahead=0, sy=1)]

        with patch.object(entity, "_is_daytime", return_value=True):
            assert entity.condition == "sunny"

    def test_valid_tawes_values_used(self, entity, current_coord, forecast_coord):
        current_coord.data = dict(self._STALE_TAWES)
        current_coord.last_update_success = True
        forecast_coord.data = [_future_entry(hours_ahead=0, t2m=12.0)]

        assert entity.native_temperature == 30.0
        with patch.object(entity, "_nwp_sy_now", return_value=None), \
             patch.object(entity, "_nowcast_pt_now", return_value=None):
            assert entity.condition == "pouring"

    def test_stale_tawes_sunshine_ignored(self, entity, current_coord):
        current_coord.data = {"SO": 0}
        current_coord.last_update_success = False
        with patch.object(entity, "_sunshine_is_measurable", return_value=True):
            assert entity._sunshine_cloud_fraction() is None

    def test_stale_open_meteo_not_merged(self, forecast_coord):
        om = _om_coordinator([_om_day(i) for i in range(14)])
        om.last_update_success = False
        ent = GeoSphereWeatherEntity(
            current_coordinator=None,
            forecast_coordinator=forecast_coord,
            entry_id="x",
            model="nwp-v2-1h-1km",
            location_name="Test",
            lon=16.37,
            open_meteo_coordinator=om,
            open_meteo_forecast_days=14,
        )
        forecast_coord.data = []

        assert "Open-Meteo" not in ent.attribution
        assert ent._build_daily_forecasts() == []

    def test_stale_other_model_not_used(self, current_coord):
        nwp = MagicMock()
        nwp.data = [_future_entry(hours_ahead=0, sy=27)]
        nwp.last_update_success = False
        nowcast = MagicMock()
        nowcast.data = []
        ent = GeoSphereWeatherEntity(
            current_coordinator=current_coord,
            forecast_coordinator=nowcast,
            entry_id="x",
            model="nowcast-v1-15min-1km",
            location_name="Test",
            lon=16.37,
            all_forecast_coordinators={"nwp-v2-1h-1km": nwp, "nowcast-v1-15min-1km": nowcast},
        )

        assert ent._model_data("nwp") == []
        assert ent._cloud_cover_series() == [[], []]

    async def test_stale_primary_forecast_returns_none_from_async_forecasts(
        self, forecast_coord
    ):
        om = _om_coordinator([_om_day(i) for i in range(14)])
        om.last_update_success = True
        forecast_coord.data = [_future_entry(hours_ahead=h) for h in range(1, 25)]
        forecast_coord.last_update_success = False
        ent = GeoSphereWeatherEntity(
            current_coordinator=None,
            forecast_coordinator=forecast_coord,
            entry_id="x",
            model="nwp-v2-1h-1km",
            location_name="Test",
            lon=16.37,
            open_meteo_coordinator=om,
            open_meteo_forecast_days=14,
        )

        assert ent.available is False
        assert ent._forecast_raw == []
        assert await ent.async_forecast_hourly() is None
        assert await ent.async_forecast_daily() is None


# ---------------------------------------------------------------------------
# Tagesvorhersage nach Ortszeit (#156)
# ---------------------------------------------------------------------------

class TestLocalDailyForecast:
    """Mischung mit Open-Meteo zu festen Uhrzeiten; Tageswerte: test_daily_forecast.py."""

    @pytest.fixture
    def at(self, monkeypatch):
        def _set(text):
            moment = datetime.fromisoformat(text).replace(tzinfo=timezone.utc)

            class _Clock(datetime):
                @classmethod
                def now(cls, tz=None):
                    return moment

            monkeypatch.setattr(weather_module, "datetime", _Clock)
            return moment

        return _set

    @staticmethod
    def _run(first, count=60):
        start = datetime.fromisoformat(first).replace(tzinfo=timezone.utc)
        return [
            {"datetime": (start + timedelta(hours=i)).isoformat(), "t2m": 20.0, "tcc": 0.0}
            for i in range(count)
        ]

    @staticmethod
    def _om(first, count=16, missing=()):
        start = datetime.fromisoformat(first).date()
        return _om_coordinator([
            {"datetime": f"{start + timedelta(days=i)}T00:00:00+00:00", "condition": "fog"}
            for i in range(count) if i not in missing
        ])

    @staticmethod
    def _forecast(coord, om=None):
        return GeoSphereWeatherEntity(
            current_coordinator=None, forecast_coordinator=coord, entry_id="e",
            model="nwp-v2-1h-1km", location_name="Test", lon=16.37, open_meteo_coordinator=om,
        )._build_daily_forecasts()

    @pytest.mark.parametrize(("now", "run", "today", "own_days"), [
        ("2026-07-14T21:30", "2026-07-13T22:00", "2026-07-14", 2),  # 23:30 Uhr
        ("2026-07-14T22:30", "2026-07-14T18:00", "2026-07-15", 2),  # 0:30 Uhr
        ("2026-07-15T10:00", "2026-07-15T06:00", "2026-07-15", 2),
        ("2026-07-15T16:00", "2026-07-15T12:00", "2026-07-15", 3),
        ("2027-01-14T23:30", "2027-01-14T18:00", "2027-01-15", 2),  # 0:30 Uhr Winterzeit
        ("2027-03-27T12:00", "2027-03-27T09:00", "2027-03-27", 2),  # vor der Zeitumstellung
    ])
    def test_transition_without_gap_or_duplicate(
        self, forecast_coord, at, now, run, today, own_days
    ):
        at(now)
        forecast_coord.data = self._run(run)
        result = self._forecast(forecast_coord, self._om(today))
        first = datetime.fromisoformat(today)
        assert [f["datetime"] for f in result] == [
            f"{(first + timedelta(days=i)).date()}T00:00:00+00:00" for i in range(len(result))
        ]
        assert len(result) > own_days
        assert [f["condition"] == "fog" for f in result] == [
            i >= own_days for i in range(len(result))
        ]
        # Ohne Open-Meteo dieselben eigenen Tage, kein angebrochener dahinter
        assert self._forecast(forecast_coord) == result[:own_days]

    def test_day_with_a_gap_comes_from_open_meteo(self, forecast_coord, at):
        at("2026-07-15T10:00")
        entries = self._run("2026-07-15T06:00")
        gap = datetime(2026, 7, 16, 12, tzinfo=timezone.utc).isoformat()
        forecast_coord.data = [e for e in entries if e["datetime"] != gap]
        result = self._forecast(forecast_coord, self._om("2026-07-15"))
        assert [f["condition"] == "fog" for f in result[:3]] == [False, True, True]
        assert [f["datetime"][8:10] for f in result[:3]] == ["15", "16", "17"]
        assert len(self._forecast(forecast_coord)) == 1

    @pytest.mark.parametrize("stamp", ["kaputt", None])
    def test_broken_open_meteo_day_is_skipped(self, forecast_coord, at, stamp):
        at("2026-07-15T10:00")
        forecast_coord.data = self._run("2026-07-15T06:00")
        om = self._om("2026-07-15")
        om.data.insert(0, {"datetime": stamp, "condition": "pouring"})
        assert self._forecast(forecast_coord, om) == self._forecast(
            forecast_coord, self._om("2026-07-15")
        )

    def test_gap_without_open_meteo_ends_the_forecast(self, forecast_coord, at):
        """Übermorgen ist vollständig, darf aber nicht direkt auf heute folgen."""
        at("2026-07-15T16:00")
        entries = self._run("2026-07-15T12:00")
        forecast_coord.data = entries
        assert len(self._forecast(forecast_coord)) == 3
        gap = datetime(2026, 7, 16, 12, tzinfo=timezone.utc).isoformat()
        forecast_coord.data = [e for e in entries if e["datetime"] != gap]
        assert [f["datetime"][:10] for f in self._forecast(forecast_coord)] == ["2026-07-15"]

    def test_missing_day_ends_the_forecast(self, forecast_coord, at):
        at("2026-07-15T10:00")
        forecast_coord.data = self._run("2026-07-15T06:00")
        result = self._forecast(forecast_coord, self._om("2026-07-15", missing=[2]))
        assert [f["datetime"][:10] for f in result] == ["2026-07-15", "2026-07-16"]
