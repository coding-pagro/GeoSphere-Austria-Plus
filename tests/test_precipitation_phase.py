"""Tests für die Feuchttemperatur und die Phasenschwellen."""
import pytest

from custom_components.geosphere_austria_plus.precipitation_phase import (
    SLEET_MAX_WET_BULB_C,
    SNOW_MAX_WET_BULB_C,
    phase_from_wet_bulb,
    wet_bulb_temperature,
)


class TestWetBulbTemperature:
    def test_saturated_air_equals_air_temperature(self):
        assert wet_bulb_temperature(1.0, dew_point=1.0) == pytest.approx(1.0, abs=0.01)

    def test_psychrometric_reference_value(self):
        # T 2 °C, RH 60 %, 1013 hPa: e = 4,24 hPa; e_s(−0,5) − γp·2,5 ≈ 4,19 hPa
        assert wet_bulb_temperature(2.0, humidity=60.0) == pytest.approx(-0.5, abs=0.1)

    def test_warm_reference_value(self):
        # Psychrometertafel: T 20 °C, RH 50 % → Tw ≈ 13,8 °C
        assert wet_bulb_temperature(20.0, humidity=50.0) == pytest.approx(13.8, abs=0.2)

    def test_dew_point_and_humidity_agree(self):
        by_humidity = wet_bulb_temperature(3.0, humidity=70.0, pressure=950.0)
        # Taupunkt zu T 3 °C / RH 70 % (Magnus) ≈ −1,8 °C
        by_dew_point = wet_bulb_temperature(3.0, dew_point=-1.84, pressure=950.0)
        assert by_humidity == pytest.approx(by_dew_point, abs=0.05)

    def test_dew_point_wins_over_humidity(self):
        assert wet_bulb_temperature(3.0, dew_point=3.0, humidity=10.0) == pytest.approx(3.0, abs=0.01)

    def test_lower_pressure_gives_lower_wet_bulb(self):
        sea = wet_bulb_temperature(2.0, humidity=60.0, pressure=1013.0)
        mountain = wet_bulb_temperature(2.0, humidity=60.0, pressure=700.0)
        assert mountain < sea

    def test_missing_pressure_uses_standard_pressure(self):
        assert wet_bulb_temperature(2.0, humidity=60.0) == pytest.approx(
            wet_bulb_temperature(2.0, humidity=60.0, pressure=1013.25)
        )

    def test_dew_point_above_temperature_is_clamped(self):
        assert wet_bulb_temperature(1.0, dew_point=1.4) == pytest.approx(1.0, abs=0.01)

    @pytest.mark.parametrize(
        ("t", "dew_point", "humidity"),
        [(None, 0.0, 80.0), (2.0, None, None), (2.0, None, 0.0)],
    )
    def test_missing_inputs_give_none(self, t, dew_point, humidity):
        assert wet_bulb_temperature(t, dew_point, humidity) is None

    def test_wet_bulb_between_dew_point_and_temperature(self):
        tw = wet_bulb_temperature(4.0, dew_point=-3.0, pressure=900.0)
        assert -3.0 < tw < 4.0


class TestPhaseFromWetBulb:
    @pytest.mark.parametrize(
        ("wet_bulb", "expected"),
        [
            (-5.0, "snow"),
            (SNOW_MAX_WET_BULB_C, "snow"),
            (SNOW_MAX_WET_BULB_C + 0.01, "sleet"),
            (SLEET_MAX_WET_BULB_C, "sleet"),
            (SLEET_MAX_WET_BULB_C + 0.01, "rain"),
            (10.0, "rain"),
            (None, None),
        ],
    )
    def test_thresholds(self, wet_bulb, expected):
        assert phase_from_wet_bulb(wet_bulb) == expected

    def test_dry_air_snows_above_freezing(self):
        # T 3 °C bei 40 % Feuchte: Verdunstung kühlt unter die Schneeschwelle
        assert phase_from_wet_bulb(wet_bulb_temperature(3.0, humidity=40.0)) == "snow"

    def test_humid_air_rains_at_same_temperature(self):
        assert phase_from_wet_bulb(wet_bulb_temperature(3.0, humidity=98.0)) == "rain"
