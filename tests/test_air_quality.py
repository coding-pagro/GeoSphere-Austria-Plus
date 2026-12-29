"""Tests für Luftqualitäts-API-Parsing, AirQualitySensor und AirQualityIndexSensor."""
from __future__ import annotations

import asyncio
import sys
import types
from datetime import datetime, timedelta, timezone
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp

from custom_components.geosphere_austria_plus.api import GeoSphereApi, GeoSphereApiError
from custom_components.geosphere_austria_plus.sensor import (
    AirQualitySensor,
    AirQualityIndexSensor,
    AIR_QUALITY_SENSORS,
    _compute_aqi_level,
    _micrograms_per_cubic_meter,
)
from custom_components.geosphere_austria_plus.const import AQI_BREAKPOINTS


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

# Reihe ab der laufenden Stunde: Die Sensoren liefern nur Werte, solange die
# Reihe einen aktuellen Zeitschritt enthält.
# Ungerundeter Start: Der erste Schritt bleibt eine Stunde ab Modulimport aktuell,
# auch wenn der Lauf eine volle Stunde überquert.
_T0 = datetime.now(timezone.utc)
_TIMESTAMPS = [(_T0 + timedelta(hours=h)).isoformat() for h in range(30)]

_SAMPLE_RESPONSE = {
    "timestamps": _TIMESTAMPS,
    "features": [{
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [16.37, 48.21]},
        "properties": {
            "parameters": {
                "no2surf":  {"name": "NO2",  "unit": "ug m-3", "data": [i * 1.0 for i in range(30)]},
                "o3surf":   {"name": "O3",   "unit": "ug m-3", "data": [50.0 + i for i in range(30)]},
                "pm10surf": {"name": "PM10", "unit": "ug m-3", "data": [5.0 + i * 0.5 for i in range(30)]},
                "pm25surf": {"name": "PM25", "unit": "ug m-3", "data": [3.0 + i * 0.3 for i in range(30)]},
            }
        },
    }],
}


def _make_mock_response(json_data, *, status: int = 200):
    resp = AsyncMock()
    resp.status = status
    resp.json = AsyncMock(return_value=json_data)
    resp.raise_for_status = MagicMock()
    resp.__aenter__ = AsyncMock(return_value=resp)
    resp.__aexit__ = AsyncMock(return_value=False)
    return resp


def _make_coordinator(data=None):
    coord = MagicMock()
    coord.data = data
    return coord


def _make_aq_sensor(param: str, data=None) -> AirQualitySensor:
    description = next(d for d in AIR_QUALITY_SENSORS if d.param == param)
    return AirQualitySensor(
        coordinator=_make_coordinator(data),
        description=description,
        entry_id="test_entry_id",
        location_name="WIEN HOHE WARTE",
    )


def _make_aqi_sensor(data=None) -> AirQualityIndexSensor:
    return AirQualityIndexSensor(
        coordinator=_make_coordinator(data),
        entry_id="test_entry_id",
        location_name="WIEN HOHE WARTE",
    )


def _make_aq_data(no2=1.0, o3=50.0, pm10=5.0, pm25=3.0):
    return {
        "timestamps": _TIMESTAMPS,
        "no2surf":  [no2],
        "o3surf":   [o3],
        "pm10surf": [pm10],
        "pm25surf": [pm25],
    }


# ---------------------------------------------------------------------------
# GeoSphereApi.get_air_quality – Parsing
# ---------------------------------------------------------------------------

class TestGetAirQuality:
    async def test_parses_all_parameters(self):
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(_SAMPLE_RESPONSE))
        api = GeoSphereApi(session)

        result = await api.get_air_quality(48.21, 16.37)

        assert "no2surf" in result
        assert "o3surf" in result
        assert "pm10surf" in result
        assert "pm25surf" in result

    async def test_timestamps_preserved(self):
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(_SAMPLE_RESPONSE))
        api = GeoSphereApi(session)

        result = await api.get_air_quality(48.21, 16.37)

        assert result["timestamps"] == _TIMESTAMPS

    async def test_data_arrays_aligned_with_timestamps(self):
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(_SAMPLE_RESPONSE))
        api = GeoSphereApi(session)

        result = await api.get_air_quality(48.21, 16.37)

        assert len(result["no2surf"]) == len(_TIMESTAMPS)
        assert result["no2surf"][0] == 0.0
        assert result["o3surf"][0] == 50.0

    async def test_empty_features_returns_timestamps_only(self):
        payload = {"timestamps": _TIMESTAMPS, "features": []}
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(payload))
        api = GeoSphereApi(session)

        result = await api.get_air_quality(48.21, 16.37)

        assert result == {"timestamps": _TIMESTAMPS}

    async def test_http_error_raises_api_error(self):
        resp = AsyncMock()
        resp.__aenter__ = AsyncMock(side_effect=aiohttp.ClientError("timeout"))
        resp.__aexit__ = AsyncMock(return_value=False)
        session = MagicMock()
        session.get = MagicMock(return_value=resp)
        api = GeoSphereApi(session)

        with pytest.raises(GeoSphereApiError, match="Schadstoffvorhersage"):
            await api.get_air_quality(48.21, 16.37)

    async def test_timeout_raises_api_error(self):
        resp = AsyncMock()
        resp.__aenter__ = AsyncMock(side_effect=asyncio.TimeoutError())
        resp.__aexit__ = AsyncMock(return_value=False)
        session = MagicMock()
        session.get = MagicMock(return_value=resp)

        with pytest.raises(GeoSphereApiError):
            await GeoSphereApi(session).get_air_quality(48.21, 16.37)

    async def test_url_uses_lat_lon_format(self):
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(_SAMPLE_RESPONSE))
        api = GeoSphereApi(session)

        await api.get_air_quality(48.21, 16.37)

        url = session.get.call_args[0][0]
        assert "lat_lon=48.21,16.37" in url

    async def test_url_contains_chem_resource(self):
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(_SAMPLE_RESPONSE))
        api = GeoSphereApi(session)

        await api.get_air_quality(48.21, 16.37)

        url = session.get.call_args[0][0]
        assert "chem-v2-1h-3km" in url

    async def test_url_contains_all_parameters(self):
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(_SAMPLE_RESPONSE))
        api = GeoSphereApi(session)

        await api.get_air_quality(48.21, 16.37)

        url = session.get.call_args[0][0]
        for param in ("no2surf", "o3surf", "pm10surf", "pm25surf"):
            assert param in url


# ---------------------------------------------------------------------------
# _compute_aqi_level helper
# ---------------------------------------------------------------------------

class TestComputeAqiLevel:
    # Bereiche (erster, letzter ganzer Wert) der Stufen 1–5 laut EEA-Tabelle (#137).
    # Bewusst ausgeschrieben statt aus AQI_BREAKPOINTS abgeleitet.
    EEA_BANDS = {
        "no2surf":  [(0, 10), (11, 25), (26, 60), (61, 100), (101, 150)],
        "o3surf":   [(0, 60), (61, 100), (101, 120), (121, 160), (161, 180)],
        "pm10surf": [(0, 15), (16, 45), (46, 120), (121, 195), (196, 270)],
        "pm25surf": [(0, 5), (6, 15), (16, 50), (51, 90), (91, 140)],
    }

    @pytest.mark.parametrize("param", EEA_BANDS)
    def test_every_band_matches_eea_table(self, param):
        for level, (first, last) in enumerate(self.EEA_BANDS[param], start=1):
            assert _compute_aqi_level(float(first), param) == level
            assert _compute_aqi_level(float(last), param) == level

    @pytest.mark.parametrize("param", EEA_BANDS)
    def test_above_last_band_is_level_6(self, param):
        last = self.EEA_BANDS[param][-1][1]
        assert _compute_aqi_level(last + 1.0, param) == 6
        assert _compute_aqi_level(9999.0, param) == 6

    @pytest.mark.parametrize("param", EEA_BANDS)
    def test_between_bands_rounds_to_whole_micrograms(self, param):
        for level, (_, last) in enumerate(self.EEA_BANDS[param], start=1):
            assert _compute_aqi_level(last + 0.49, param) == level
            assert _compute_aqi_level(last + 0.5, param) == level + 1

    def test_all_four_params_accepted(self):
        for param in AQI_BREAKPOINTS:
            assert _compute_aqi_level(0.0, param) == 1


# ---------------------------------------------------------------------------
# AirQualitySensor – native_value
# ---------------------------------------------------------------------------

class TestAirQualitySensorNativeValue:
    def test_returns_none_when_no_data(self):
        sensor = _make_aq_sensor("no2surf", data=None)
        assert sensor.native_value is None

    def test_returns_none_when_empty_values(self):
        sensor = _make_aq_sensor("no2surf", data={"timestamps": [], "no2surf": []})
        assert sensor.native_value is None

    def test_returns_first_value_rounded(self):
        sensor = _make_aq_sensor("no2surf", data={"timestamps": _TIMESTAMPS, "no2surf": [1.8765, 2.0]})
        assert sensor.native_value == 1.9

    def test_returns_exact_one_decimal(self):
        sensor = _make_aq_sensor("o3surf", data={"timestamps": _TIMESTAMPS, "o3surf": [55.0]})
        assert sensor.native_value == 55.0

    def test_missing_param_key_returns_none(self):
        # If param key is absent from data dict
        sensor = _make_aq_sensor("pm10surf", data={"timestamps": _TIMESTAMPS})
        assert sensor.native_value is None


# ---------------------------------------------------------------------------
# AirQualitySensor – extra_state_attributes
# ---------------------------------------------------------------------------

class TestAirQualitySensorAttributes:
    def test_empty_data_gives_empty_forecast(self):
        sensor = _make_aq_sensor("no2surf", data=None)
        assert sensor.extra_state_attributes == {"forecast": []}

    def test_forecast_contains_time_and_value_keys(self):
        sensor = _make_aq_sensor("no2surf", data={
            "timestamps": _TIMESTAMPS[:1],
            "no2surf": [1.8],
        })
        fc = sensor.extra_state_attributes["forecast"]
        assert len(fc) == 1
        assert fc[0]["time"] == _TIMESTAMPS[0]
        assert fc[0]["value"] == 1.8

    def test_forecast_limited_to_24_entries(self):
        data = {
            "timestamps": _TIMESTAMPS,
            "no2surf": [float(i) for i in range(30)],
        }
        sensor = _make_aq_sensor("no2surf", data=data)
        fc = sensor.extra_state_attributes["forecast"]
        assert len(fc) == 24

    def test_none_values_skipped(self):
        data = {
            "timestamps": _TIMESTAMPS[:3],
            "no2surf": [1.0, None, 3.0],
        }
        sensor = _make_aq_sensor("no2surf", data=data)
        fc = sensor.extra_state_attributes["forecast"]
        assert len(fc) == 2
        assert fc[0]["value"] == 1.0
        assert fc[1]["value"] == 3.0


# ---------------------------------------------------------------------------
# AirQualityIndexSensor – native_value
# ---------------------------------------------------------------------------

class TestAirQualityIndexSensorNativeValue:
    def test_returns_none_when_no_data(self):
        sensor = _make_aqi_sensor(data=None)
        assert sensor.native_value is None

    def test_good_air_quality_returns_level_1(self):
        sensor = _make_aqi_sensor(data=_make_aq_data(no2=1.0, o3=10.0, pm10=5.0, pm25=2.0))
        assert sensor.native_value == 1

    def test_max_of_all_parameters(self):
        # NO2 at level 3 (26–60), others at level 1
        sensor = _make_aqi_sensor(data=_make_aq_data(no2=45.0, o3=10.0, pm10=5.0, pm25=2.0))
        assert sensor.native_value == 3

    def test_pm25_drives_high_aqi(self):
        # PM2.5 at level 6 (>140)
        sensor = _make_aqi_sensor(data=_make_aq_data(no2=1.0, o3=10.0, pm10=5.0, pm25=150.0))
        assert sensor.native_value == 6

    def test_returns_none_when_all_params_missing(self):
        sensor = _make_aqi_sensor(data={"timestamps": []})
        assert sensor.native_value is None

    def test_level_2_fair(self):
        # NO2=20 (level 2), rest good
        sensor = _make_aqi_sensor(data=_make_aq_data(no2=20.0, o3=10.0, pm10=5.0, pm25=2.0))
        assert sensor.native_value == 2


# ---------------------------------------------------------------------------
# AirQualityIndexSensor – icon
# ---------------------------------------------------------------------------

class TestAirQualityIndexMissingValues:
    """Ein Schadstoff ohne Wert für die laufende Stunde zählt nicht (#162)."""

    ATTRIBUTES = {"no2surf": "no2_index", "o3surf": "o3_index",
                  "pm10surf": "pm10_index", "pm25surf": "pm25_index"}

    @pytest.mark.parametrize("missing", list(ATTRIBUTES))
    def test_one_missing_value_is_left_out(self, missing):
        data = _make_aq_data(no2=1.0, o3=1.0, pm10=1.0, pm25=1.0)
        # Alle übrigen Stufe 1, dieser wäre ohne die Lücke der schlechteste
        data[missing] = [None] + data[missing][1:]
        sensor = _make_aqi_sensor(data)
        assert sensor.native_value == 1
        assert sensor.extra_state_attributes == {
            attribute: 1 for param, attribute in self.ATTRIBUTES.items() if param != missing
        }

    def test_all_missing_is_unknown(self):
        data = _make_aq_data()
        for param in self.ATTRIBUTES:
            data[param] = [None] + data[param][1:]
        sensor = _make_aqi_sensor(data)
        assert sensor.native_value is None
        assert sensor.extra_state_attributes == {}


class TestUnrecordedAttributes:
    """Die 24-Stunden-Reihe steht am Zustand, aber nicht in der Datenbank (#162)."""

    @pytest.mark.parametrize("description", AIR_QUALITY_SENSORS, ids=lambda d: d.key)
    def test_forecast(self, description):
        sensor = _make_aq_sensor(description.param, _make_aq_data())
        assert sensor._unrecorded_attributes == {"forecast"}
        assert sensor.extra_state_attributes["forecast"]

    def test_index_records_its_levels(self):
        assert not hasattr(AirQualityIndexSensor, "_unrecorded_attributes")


class TestAirQualityIndexIconTranslations:
    """Icons werden via icons.json statt @property bereitgestellt (Gold-Regel)."""

    @staticmethod
    def _icons() -> dict:
        import json
        from pathlib import Path
        path = Path(__file__).parent.parent / "custom_components" / "geosphere_austria_plus" / "icons.json"
        return json.loads(path.read_text(encoding="utf-8"))["entity"]["sensor"]["aqi"]

    def test_icon_level_1_leaf(self):
        assert self._icons()["state"]["1"] == "mdi:leaf"

    def test_icon_level_2_leaf(self):
        assert self._icons()["state"]["2"] == "mdi:leaf"

    def test_icon_level_3_alert_outline(self):
        assert self._icons()["state"]["3"] == "mdi:alert-circle-outline"

    def test_icon_level_4_alert_circle(self):
        assert self._icons()["state"]["4"] == "mdi:alert-circle"

    def test_icon_level_5_biohazard(self):
        assert self._icons()["state"]["5"] == "mdi:biohazard"

    def test_icon_level_6_biohazard(self):
        assert self._icons()["state"]["6"] == "mdi:biohazard"

    def test_icon_default_leaf(self):
        """Default-Icon (kein State-Match) → mdi:leaf."""
        assert self._icons()["default"] == "mdi:leaf"


# ---------------------------------------------------------------------------
# AirQualityIndexSensor – extra_state_attributes
# ---------------------------------------------------------------------------

class TestAirQualityIndexSensorAttributes:
    def test_all_four_indices_in_attributes(self):
        sensor = _make_aqi_sensor(data=_make_aq_data())
        attrs = sensor.extra_state_attributes
        assert "no2_index" in attrs
        assert "o3_index" in attrs
        assert "pm10_index" in attrs
        assert "pm25_index" in attrs

    def test_per_param_index_correct(self):
        # NO2=20 → level 2, rest at level 1
        sensor = _make_aqi_sensor(data=_make_aq_data(no2=20.0, o3=10.0, pm10=5.0, pm25=2.0))
        attrs = sensor.extra_state_attributes
        assert attrs["no2_index"] == 2
        assert attrs["o3_index"] == 1
        assert attrs["pm10_index"] == 1
        assert attrs["pm25_index"] == 1

    def test_empty_data_returns_empty_attrs(self):
        sensor = _make_aqi_sensor(data=None)
        assert sensor.extra_state_attributes == {}

    def test_missing_param_not_in_attrs(self):
        # Only o3 available
        sensor = _make_aqi_sensor(data={"timestamps": _TIMESTAMPS, "o3surf": [10.0]})
        attrs = sensor.extra_state_attributes
        assert "o3_index" in attrs
        assert "no2_index" not in attrs


# ---------------------------------------------------------------------------
# Metadata
# ---------------------------------------------------------------------------

class TestAirQualitySensorMetadata:
    def test_unique_id_no2(self):
        sensor = _make_aq_sensor("no2surf")
        assert sensor._attr_unique_id == "geosphere_plus_test_entry_id_aq_no2surf"

    def test_unique_id_pm25(self):
        sensor = _make_aq_sensor("pm25surf")
        assert sensor._attr_unique_id == "geosphere_plus_test_entry_id_aq_pm25surf"

    def test_translation_key_no2(self):
        sensor = _make_aq_sensor("no2surf")
        assert sensor.entity_description.translation_key == "no2"

    def test_translation_key_aqi(self):
        sensor = _make_aqi_sensor()
        assert sensor._attr_translation_key == "aqi"

    def test_aqi_unique_id(self):
        sensor = _make_aqi_sensor()
        assert sensor._attr_unique_id == "geosphere_plus_test_entry_id_aqi"

    def test_device_info_identifiers(self):
        sensor = _make_aq_sensor("no2surf")
        assert sensor._attr_device_info["identifiers"] == {("geosphere_austria_plus", "test_entry_id")}

    def test_device_info_name(self):
        sensor = _make_aqi_sensor()
        assert sensor._attr_device_info["name"] == "WIEN HOHE WARTE"

    def test_four_aq_sensor_descriptions(self):
        params = {d.param for d in AIR_QUALITY_SENSORS}
        assert params == {"no2surf", "o3surf", "pm10surf", "pm25surf"}


class TestMicrogramUnit:
    """Die Einheit kommt je nach Home-Assistant-Version aus anderer Quelle."""

    def test_uses_unit_of_density_when_available(self):
        const = types.SimpleNamespace(
            UnitOfDensity=types.SimpleNamespace(MICROGRAMS_PER_CUBIC_METER="new-unit"),
            CONCENTRATION_MICROGRAMS_PER_CUBIC_METER="legacy-unit",
        )
        with patch.dict(sys.modules, {"homeassistant.const": const}):
            assert _micrograms_per_cubic_meter() == "new-unit"

    def test_falls_back_to_legacy_constant_before_2026_7(self):
        const = types.SimpleNamespace(
            CONCENTRATION_MICROGRAMS_PER_CUBIC_METER="legacy-unit",
        )
        with patch.dict(sys.modules, {"homeassistant.const": const}):
            assert _micrograms_per_cubic_meter() == "legacy-unit"


# ---------------------------------------------------------------------------
# AirQualityIndexSensor._current_index – Zeitstempel-Logik
# ---------------------------------------------------------------------------

class TestAirQualityIndexCurrentIndex:
    def test_returns_none_when_no_timestamps(self):
        sensor = _make_aqi_sensor(data={"timestamps": []})
        assert sensor._current_index() is None

    def test_returns_none_when_all_timestamps_in_past(self):
        past = [(datetime.now(timezone.utc) - timedelta(hours=i + 2)).isoformat()
                for i in range(5)]
        sensor = _make_aqi_sensor(data={"timestamps": past, "no2surf": [float(i) for i in range(5)]})
        assert sensor._current_index() is None

    def test_returns_correct_index_for_current_hour(self):
        from datetime import datetime, timezone, timedelta
        now = datetime.now(timezone.utc)
        # 3 vergangene + 1 aktuelle + 2 zukünftige Timestamps
        timestamps = [
            (now - timedelta(hours=5)).isoformat(),
            (now - timedelta(hours=4)).isoformat(),
            (now - timedelta(hours=3)).isoformat(),
            (now - timedelta(minutes=30)).isoformat(),  # Index 3: innerhalb 1h-Fenster
            (now + timedelta(hours=1)).isoformat(),
            (now + timedelta(hours=2)).isoformat(),
        ]
        sensor = _make_aqi_sensor(data={"timestamps": timestamps})
        assert sensor._current_index() == 3

    def test_native_value_uses_current_index_not_first(self):
        """Sicherstellen dass native_value den aktuellen Index nutzt und nicht values[0]."""
        from datetime import datetime, timezone, timedelta
        now = datetime.now(timezone.utc)
        timestamps = [
            (now - timedelta(hours=3)).isoformat(),
            (now - timedelta(hours=2)).isoformat(),
            (now - timedelta(minutes=30)).isoformat(),  # aktueller Index = 2
            (now + timedelta(hours=1)).isoformat(),
        ]
        # NO2: alt=999.0 (vergangen), aktuell=5.0
        data = {
            "timestamps": timestamps,
            "no2surf":  [999.0, 999.0, 5.0, 6.0],
            "o3surf":   [999.0, 999.0, 10.0, 11.0],
            "pm10surf": [999.0, 999.0, 3.0, 4.0],
            "pm25surf": [999.0, 999.0, 1.0, 2.0],
        }
        sensor = _make_aqi_sensor(data=data)
        # Alle Werte bei Index 2 sind Stufe 1 → AQI = 1, nicht 6
        assert sensor.native_value == 1

    def test_extra_state_attributes_use_current_index(self):
        """extra_state_attributes sollen ebenfalls den aktuellen Index verwenden."""
        from datetime import datetime, timezone, timedelta
        now = datetime.now(timezone.utc)
        timestamps = [
            (now - timedelta(hours=3)).isoformat(),
            (now - timedelta(minutes=30)).isoformat(),  # Index 1
            (now + timedelta(hours=1)).isoformat(),
        ]
        data = {
            "timestamps": timestamps,
            "no2surf":  [999.0, 5.0, 6.0],
            "o3surf":   [999.0, 10.0, 11.0],
            "pm10surf": [999.0, 3.0, 4.0],
            "pm25surf": [999.0, 1.0, 2.0],
        }
        sensor = _make_aqi_sensor(data=data)
        attrs = sensor.extra_state_attributes
        # Alle Schadstoffe bei Index 1 sind Stufe 1
        assert attrs["no2_index"] == 1
        assert attrs["o3_index"] == 1


# ---------------------------------------------------------------------------
# Abgelaufene Reihe (#74): kein aktueller Zeitschritt → kein Wert
# ---------------------------------------------------------------------------

def _past_series(hours: int = 5) -> dict:
    """Reihe, deren jüngster Zeitstempel zwei Stunden zurückliegt."""
    now = datetime.now(timezone.utc)
    timestamps = [(now - timedelta(hours=hours + 1 - i)).isoformat() for i in range(hours)]
    return {
        "timestamps": timestamps,
        "no2surf": [500.0] * hours,
        "o3surf": [500.0] * hours,
        "pm10surf": [500.0] * hours,
        "pm25surf": [500.0] * hours,
    }


class TestAirQualityExpiredSeries:
    def test_sensor_value_none(self):
        sensor = _make_aq_sensor("no2surf", data=_past_series())
        assert sensor.native_value is None

    def test_sensor_forecast_empty(self):
        sensor = _make_aq_sensor("no2surf", data=_past_series())
        assert sensor.extra_state_attributes == {"forecast": []}

    def test_index_sensor_value_none(self):
        sensor = _make_aqi_sensor(data=_past_series())
        assert sensor.native_value is None

    def test_index_sensor_attributes_empty(self):
        sensor = _make_aqi_sensor(data=_past_series())
        assert sensor.extra_state_attributes == {}

    def test_index_advances_with_unchanged_data(self):
        """Liefert der Coordinator denselben Cache weiter, rückt der Index mit
        der Uhr vor und endet mit der Reihe."""
        hour0 = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        data = {
            "timestamps": [(hour0 + timedelta(hours=h)).isoformat() for h in range(3)],
            "no2surf": [1.0, 2.0, 3.0],
        }
        sensor = _make_aq_sensor("no2surf", data=data)
        assert sensor.native_value == 1.0

        def _at(offset: timedelta):
            return patch(
                "custom_components.geosphere_austria_plus.sensor.datetime",
                wraps=datetime,
                **{"now.return_value": hour0 + offset},
            )

        with _at(timedelta(hours=1, minutes=30)):
            assert sensor.native_value == 2.0
        with _at(timedelta(hours=2, minutes=50)):
            # Schritt +1 h liegt mehr als eine Stunde zurück → +2 h ist aktuell
            assert sensor.native_value == 3.0
        with _at(timedelta(hours=3, minutes=10)):
            # Auch der letzte Schritt ist älter als eine Stunde → kein Wert
            assert sensor.native_value is None

    def test_exact_full_hour_advances_instead_of_caching_previous_hour(self):
        """Exakt zur vollen Stunde darf der 1 h alte Schritt nicht für die neue
        Stunde gecacht werden."""
        hour0 = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        data = {
            "timestamps": [(hour0 + timedelta(hours=h)).isoformat() for h in range(2)],
            "no2surf": [1.0, 2.0],
        }
        sensor = _make_aq_sensor("no2surf", data=data)

        def _at(offset: timedelta):
            return patch(
                "custom_components.geosphere_austria_plus.sensor.datetime",
                wraps=datetime,
                **{"now.return_value": hour0 + offset},
            )

        with _at(timedelta(hours=1)):
            assert sensor.native_value == 2.0
        with _at(timedelta(hours=1, minutes=30)):
            assert sensor.native_value == 2.0
        with _at(timedelta(hours=2)):
            assert sensor.native_value is None

    def test_index_cache_tracks_data_object_identity(self):
        """Ein neues data-Dict in derselben Stunde invalidiert den Index-Cache
        über Objektidentität (is), nicht nur über den Stundenwechsel."""
        hour0 = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        first_data = {
            "timestamps": [(hour0 - timedelta(hours=1)).isoformat(), hour0.isoformat()],
            "no2surf": [1.0, 2.0],
        }
        second_data = {
            "timestamps": [hour0.isoformat()],
            "no2surf": [9.0],
        }
        sensor = _make_aq_sensor("no2surf", data=first_data)

        with patch(
            "custom_components.geosphere_austria_plus.sensor.datetime",
            wraps=datetime,
            **{"now.return_value": hour0 + timedelta(minutes=15)},
        ):
            assert sensor._current_index() == 1
            assert sensor.native_value == 2.0
            assert sensor._cached_idx is not None
            assert sensor._cached_idx[0] is first_data

            sensor.coordinator.data = second_data
            assert sensor._current_index() == 0
            assert sensor.native_value == 9.0
            assert sensor._cached_idx[0] is second_data

