"""Tests for CurrentValueSensor and GeoSpherePrecipitationTodaySensor."""
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from custom_components.geosphere_austria_plus.const import (
    DATA_CURRENT,
    DATA_PRECIPITATION_TODAY,
    DOMAIN,
    PRECIPITATION_TODAY_RESET_DEADLINE,
)
from custom_components.geosphere_austria_plus.sensor import (
    GeoSpherePrecipitationTodaySensor,
    LOCATION_SENSORS,
    SENSORS,
    CurrentValueSensor,
    async_setup_entry,
)


ENTRY_ID = "abc123entryid"
LOCATION_NAME = "WIEN HOHE WARTE"


@pytest.fixture
def coordinator():
    coord = MagicMock()
    coord.data = {
        "TL": 18.5,
        "TP": 10.2,
        "RF": 63.0,
        "DD": 270.0,
        "FF": 3.5,
        "FFX": 7.1,
        "P": 1013.2,
        "PRED": 1018.4,
        "RR": 0.0,
        "SO": 480.0,
        "SCHNEE": 0.0,
        "GLOW": 350.0,
        "TB1": 14.7,
    }
    return coord


def _make_sensor(coordinator, description):
    return CurrentValueSensor(coordinator, description, ENTRY_ID, LOCATION_NAME)


# ---------------------------------------------------------------------------
# Beschreibungen
# ---------------------------------------------------------------------------

class TestSensorDescriptions:
    def test_sensor_count(self):
        assert len(SENSORS) == 13

    def test_only_wind_directions_are_averaged_as_angles(self):
        """350° und 10° ergeben in der Statistik 0°, nicht 180°."""
        descriptions = {d.key: d for d in (*SENSORS, *LOCATION_SENSORS)}
        angles = {"wind_direction", "wind_direction_location"}
        assert angles <= set(descriptions)
        for key, desc in descriptions.items():
            expected = "measurement_angle" if key in angles else "measurement"
            assert desc.state_class == expected, key
        # Home Assistant verlangt für Winkel die Einheit Grad.
        assert {descriptions[key].native_unit_of_measurement for key in angles} == {"°"}

    def test_minimum_version_knows_measurement_angle(self):
        """Die state_class gibt es seit 2025.4; ältere Versionen laden die Sensoren nicht."""
        root = Path(__file__).parent.parent
        minimum = json.loads((root / "hacs.json").read_text(encoding="utf-8"))["homeassistant"]
        assert tuple(int(part) for part in minimum.split(".")) >= (2025, 4, 0)
        readme = (root / "README.md").read_text(encoding="utf-8")
        assert re.findall(r"Voraussetzung ist \*\*Home Assistant (.+?)\*\*", readme) == [minimum]

    def test_all_have_param(self):
        for desc in SENSORS:
            assert desc.param, f"{desc.key} hat keinen TAWES-Parameter"

    def test_all_have_unit(self):
        for desc in SENSORS:
            assert desc.native_unit_of_measurement is not None, f"{desc.key} hat keine Einheit"

    def test_unique_keys(self):
        keys = [d.key for d in SENSORS]
        assert len(keys) == len(set(keys))

    def test_unique_params(self):
        params = [d.param for d in SENSORS]
        assert len(params) == len(set(params))

    def test_soil_temperature_is_diagnostic_entity(self):
        """Bodentemperatur ist kein Hauptsensor → entity_category=DIAGNOSTIC."""
        from homeassistant.const import EntityCategory
        soil = next(d for d in SENSORS if d.key == "soil_temperature_10cm")
        assert soil.entity_category == EntityCategory.DIAGNOSTIC

    def test_main_sensors_are_not_diagnostic(self):
        """Haupt-Wetter-Sensoren (Temperatur etc.) bleiben in der Standard-Ansicht."""
        main_keys = {"temperature", "humidity", "pressure", "wind_speed", "precipitation"}
        for desc in SENSORS:
            if desc.key in main_keys:
                assert desc.entity_category is None, (
                    f"{desc.key} sollte kein DIAGNOSTIC-Entity sein"
                )

    def test_niche_sensors_disabled_by_default(self):
        """Spezial-Sensoren sind opt-in (Gold-Regel entity-disabled-by-default)."""
        expected_disabled = {"pressure_reduced", "sunshine_duration", "global_radiation", "snow_height"}
        for desc in SENSORS:
            if desc.key in expected_disabled:
                assert desc.entity_registry_enabled_default is False, (
                    f"{desc.key} sollte default-off sein"
                )

    def test_core_sensors_enabled_by_default(self):
        """Haupt-Sensoren bleiben default-on."""
        expected_enabled = {"temperature", "humidity", "pressure", "wind_speed", "precipitation"}
        for desc in SENSORS:
            if desc.key in expected_enabled:
                assert desc.entity_registry_enabled_default is True, (
                    f"{desc.key} muss default-on bleiben"
                )

    def test_parallel_updates_zero(self):
        """Gold-Regel: PARALLEL_UPDATES = 0 (zentrales Coordinator-Polling)."""
        from custom_components.geosphere_austria_plus import sensor
        assert sensor.PARALLEL_UPDATES == 0


# ---------------------------------------------------------------------------
# Metadaten
# ---------------------------------------------------------------------------

class TestSensorMetadata:
    def test_unique_id(self, coordinator):
        desc = next(d for d in SENSORS if d.key == "temperature")
        sensor = _make_sensor(coordinator, desc)
        assert sensor._attr_unique_id == f"geosphere_plus_{ENTRY_ID}_temperature"

    def test_device_info_identifiers(self, coordinator):
        sensor = _make_sensor(coordinator, SENSORS[0])
        di = sensor._attr_device_info
        assert di["identifiers"] == {("geosphere_austria_plus", ENTRY_ID)}

    def test_device_info_name(self, coordinator):
        sensor = _make_sensor(coordinator, SENSORS[0])
        assert sensor._attr_device_info["name"] == LOCATION_NAME

    def test_has_entity_name(self, coordinator):
        sensor = _make_sensor(coordinator, SENSORS[0])
        assert sensor._attr_has_entity_name is True

    def test_attribution(self, coordinator):
        sensor = _make_sensor(coordinator, SENSORS[0])
        assert sensor._attr_attribution == "Data provided by GeoSphere Austria"


# ---------------------------------------------------------------------------
# native_value
# ---------------------------------------------------------------------------

class TestNativeValue:
    @pytest.mark.parametrize("key,param,expected", [
        ("temperature",     "TL",   18.5),
        ("dew_point",       "TP",   10.2),
        ("humidity",        "RF",   63.0),
        ("wind_direction",  "DD",   270.0),
        ("wind_speed",      "FF",   3.5),
        ("wind_gust",       "FFX",   7.1),
        ("pressure",        "P",    1013.2),
        ("pressure_reduced","PRED", 1018.4),
        ("precipitation",   "RR",   0.0),
        ("sunshine_duration","SO",  480.0),
        ("snow_height",     "SCHNEE",   0.0),
        ("global_radiation","GLOW", 350.0),
        ("soil_temperature_10cm", "TB1", 14.7),
    ])
    def test_value(self, coordinator, key, param, expected):
        desc = next(d for d in SENSORS if d.key == key)
        sensor = _make_sensor(coordinator, desc)
        assert sensor.native_value == expected

    def test_none_when_no_data(self, coordinator):
        coordinator.data = None
        sensor = _make_sensor(coordinator, SENSORS[0])
        assert sensor.native_value is None

    def test_none_when_param_missing(self, coordinator):
        coordinator.data = {}
        sensor = _make_sensor(coordinator, SENSORS[0])
        assert sensor.native_value is None


# ---------------------------------------------------------------------------
# Availability
# ---------------------------------------------------------------------------

class TestAvailability:
    def test_available_when_param_in_data(self, coordinator):
        """Sensor is available when its param key exists in coordinator.data."""
        desc = next(d for d in SENSORS if d.key == "wind_gust")
        sensor = _make_sensor(coordinator, desc)
        # coordinator.available is a MagicMock truthy value by default
        assert sensor.available is True

    def test_unavailable_when_param_absent_from_data(self, coordinator):
        """Station does not measure this parameter: key absent → unavailable."""
        coordinator.data = {k: v for k, v in coordinator.data.items() if k != "FFX"}
        desc = next(d for d in SENSORS if d.key == "wind_gust")
        sensor = _make_sensor(coordinator, desc)
        assert sensor.available is False

    def test_unavailable_when_no_data(self, coordinator):
        """No data from API at all → unavailable."""
        coordinator.data = None
        sensor = _make_sensor(coordinator, SENSORS[0])
        assert sensor.available is False

    def test_available_but_none_when_param_present_with_null(self, coordinator):
        """Param key exists in data but value is None: entity available, value unknown."""
        coordinator.data = {"FFX": None}
        desc = next(d for d in SENSORS if d.key == "wind_gust")
        sensor = _make_sensor(coordinator, desc)
        assert sensor.available is True
        assert sensor.native_value is None

    def test_optional_sensors_unavailable_when_station_lacks_them(self, coordinator):
        """SCHNEE and TB1 show unavailable when the station has no snow or soil sensor."""
        data_without_optional = {
            k: v for k, v in coordinator.data.items() if k not in ("SCHNEE", "TB1")
        }
        coordinator.data = data_without_optional
        for key in ("snow_height", "soil_temperature_10cm"):
            desc = next(d for d in SENSORS if d.key == key)
            sensor = _make_sensor(coordinator, desc)
            assert sensor.available is False, f"{key} should be unavailable"

    def test_unavailable_when_last_update_failed_with_stale_data(self, coordinator):
        """After cache expiry coordinator.data stays populated, but last_update_success is False."""
        coordinator.last_update_success = False
        sensor = _make_sensor(coordinator, SENSORS[0])
        assert sensor.available is False


# ---------------------------------------------------------------------------
# GeoSpherePrecipitationTodaySensor
# ---------------------------------------------------------------------------

VIENNA = ZoneInfo("Europe/Vienna")


class TestPrecipitationTodaySensor:
    @staticmethod
    def _make_precip_coordinator(data=None, last_update_success=True):
        coord = MagicMock()
        coord.data = data
        coord.last_update_success = last_update_success
        coord.reset_deadline_minutes = PRECIPITATION_TODAY_RESET_DEADLINE
        return coord

    def test_metadata(self):
        from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass

        coord = self._make_precip_coordinator()
        sensor = GeoSpherePrecipitationTodaySensor(coord, ENTRY_ID, LOCATION_NAME)

        assert sensor.unique_id == f"geosphere_plus_{ENTRY_ID}_precipitation_today"
        assert sensor._attr_translation_key == "precipitation_today"
        assert sensor._attr_device_class == SensorDeviceClass.PRECIPITATION
        assert sensor._attr_native_unit_of_measurement == "mm"
        assert sensor._attr_state_class == SensorStateClass.TOTAL
        assert sensor._attr_entity_registry_enabled_default is True
        assert sensor._attr_has_entity_name is True
        assert sensor._attr_device_info["identifiers"] == {(DOMAIN, ENTRY_ID)}
        assert not hasattr(sensor, "extra_state_attributes")

    def test_value_and_last_reset_for_current_day(self):
        day_start = datetime(2026, 12, 7, 0, 0, tzinfo=VIENNA)
        now_utc = datetime(2026, 12, 7, 11, 0, tzinfo=timezone.utc)
        coord = self._make_precip_coordinator(
            {
                "value": 6.4,
                "day_start": day_start,
                "available": True,
                "last_valid_ts": datetime(2026, 12, 7, 10, 50, tzinfo=timezone.utc),
            }
        )
        sensor = GeoSpherePrecipitationTodaySensor(coord, ENTRY_ID, LOCATION_NAME)

        with patch("homeassistant.util.dt.utcnow", return_value=now_utc):
            assert sensor.available is True
            assert sensor.native_value == 6.4
            assert sensor.last_reset == day_start

    def test_previous_day_data_is_held_after_midnight_until_deadline(self):
        """Nach Mitternacht bleibt die Vortagssumme mit dem alten last_reset
        stehen (#101); erst ab der Frist (00:30) gilt sie nicht mehr."""
        yesterday = datetime(2026, 12, 6, 0, 0, tzinfo=VIENNA)
        after_midnight_utc = datetime(2026, 12, 6, 23, 0, 1, tzinfo=timezone.utc)  # 00:00:01 MEZ
        coord = self._make_precip_coordinator(
            {
                "value": 12.8,
                "day_start": yesterday,
                "available": True,
                "last_valid_ts": datetime(2026, 12, 6, 22, 50, tzinfo=timezone.utc),
            }
        )
        sensor = GeoSpherePrecipitationTodaySensor(coord, ENTRY_ID, LOCATION_NAME)

        with patch("homeassistant.util.dt.utcnow", return_value=after_midnight_utc):
            assert sensor.available is True
            assert sensor.native_value == 12.8
            assert sensor.last_reset == yesterday

        just_before_deadline = datetime(2026, 12, 6, 23, 29, 59, tzinfo=timezone.utc)
        with patch("homeassistant.util.dt.utcnow", return_value=just_before_deadline):
            assert sensor.native_value == 12.8
            assert sensor.last_reset == yesterday

        at_deadline = datetime(2026, 12, 6, 23, 30, tzinfo=timezone.utc)  # 00:30 MEZ
        with patch("homeassistant.util.dt.utcnow", return_value=at_deadline):
            assert sensor.available is True
            assert sensor.native_value is None
            assert sensor.last_reset is None

    def test_data_older_than_previous_day_is_never_shown(self):
        day_before_yesterday = datetime(2026, 12, 5, 0, 0, tzinfo=VIENNA)
        coord = self._make_precip_coordinator(
            {
                "value": 12.8,
                "day_start": day_before_yesterday,
                "available": True,
                "last_valid_ts": None,
            }
        )
        sensor = GeoSpherePrecipitationTodaySensor(coord, ENTRY_ID, LOCATION_NAME)

        after_midnight_utc = datetime(2026, 12, 6, 23, 5, tzinfo=timezone.utc)  # 07.12. 00:05 MEZ
        with patch("homeassistant.util.dt.utcnow", return_value=after_midnight_utc):
            assert sensor.native_value is None
            assert sensor.last_reset is None

    def test_midnight_window_unknown_but_available(self):
        today = datetime(2026, 12, 7, 0, 0, tzinfo=VIENNA)
        now_utc = datetime(2026, 12, 6, 23, 5, tzinfo=timezone.utc)  # 00:05 MEZ
        coord = self._make_precip_coordinator(
            {
                "value": None,
                "day_start": today,
                "available": True,
                "last_valid_ts": None,
            }
        )
        sensor = GeoSpherePrecipitationTodaySensor(coord, ENTRY_ID, LOCATION_NAME)

        with patch("homeassistant.util.dt.utcnow", return_value=now_utc):
            assert sensor.available is True
            assert sensor.native_value is None
            assert sensor.last_reset == today

    def test_unavailable_when_data_marked_unavailable_or_failed_or_none(self):
        today = datetime(2026, 12, 7, 0, 0, tzinfo=VIENNA)
        now_utc = datetime(2026, 12, 7, 11, 0, tzinfo=timezone.utc)

        # Stale / kein RR
        coord_stale = self._make_precip_coordinator(
            {"value": None, "day_start": today, "available": False, "last_valid_ts": None}
        )
        s_stale = GeoSpherePrecipitationTodaySensor(coord_stale, ENTRY_ID, LOCATION_NAME)
        with patch("homeassistant.util.dt.utcnow", return_value=now_utc):
            assert s_stale.available is False
            assert s_stale.native_value is None
            assert s_stale.last_reset is None

        # Coordinator failed
        coord_failed = self._make_precip_coordinator(
            {"value": 1.0, "day_start": today, "available": True, "last_valid_ts": now_utc},
            last_update_success=False,
        )
        assert GeoSpherePrecipitationTodaySensor(coord_failed, ENTRY_ID, LOCATION_NAME).available is False

        # Before first refresh
        coord_none = self._make_precip_coordinator(None)
        s_none = GeoSpherePrecipitationTodaySensor(coord_none, ENTRY_ID, LOCATION_NAME)
        assert s_none.available is False
        assert s_none.native_value is None
        assert s_none.last_reset is None

    @pytest.mark.asyncio
    async def test_setup_entry_adds_sensor_only_with_coordinator(self):
        entry = MagicMock()
        entry.entry_id = ENTRY_ID
        entry.title = LOCATION_NAME
        entry.data = {}
        entry.options = {}

        # Mit Coordinator
        hass = MagicMock()
        hass.data = {
            DOMAIN: {
                ENTRY_ID: {
                    DATA_CURRENT: MagicMock(),
                    DATA_PRECIPITATION_TODAY: MagicMock(),
                }
            }
        }
        added = []
        await async_setup_entry(hass, entry, added.extend)
        precip_sensors = [
            e for e in added if isinstance(e, GeoSpherePrecipitationTodaySensor)
        ]
        assert len(precip_sensors) == 1
        assert precip_sensors[0].unique_id in hass.data[DOMAIN][ENTRY_ID]["_active_unique_ids"]

        # Ohne Coordinator (keine TAWES-Station)
        hass_no_station = MagicMock()
        hass_no_station.data = {DOMAIN: {ENTRY_ID: {}}}
        added_none = []
        await async_setup_entry(hass_no_station, entry, added_none.extend)
        assert added_none == []

    def test_value_stays_over_midnight_and_deadline_timer_requests_refresh(self):
        """Verdrahtung Coordinator → Fristen-Timer → Entity: Um Mitternacht
        schreibt niemand mehr „unknown“; zur Frist holt der Timer neue Daten (#101)."""
        from custom_components.geosphere_austria_plus.coordinator import (
            GeoSpherePrecipitationTodayCoordinator,
        )

        captured = {}

        def _fake_track(_hass, action, **kwargs):
            captured["action"] = action
            return MagicMock()

        with patch(
            "custom_components.geosphere_austria_plus.coordinator.async_track_time_change",
            side_effect=_fake_track,
        ):
            coord = GeoSpherePrecipitationTodayCoordinator(MagicMock(), "11035")
            coord.start_reset_listener()

        yesterday = datetime(2026, 12, 6, 0, 0, tzinfo=VIENNA)
        coord.data = {
            "value": 12.8,
            "day_start": yesterday,
            "available": True,
            "last_valid_ts": datetime(2026, 12, 6, 22, 50, tzinfo=timezone.utc),
        }
        sensor = GeoSpherePrecipitationTodaySensor(coord, ENTRY_ID, LOCATION_NAME)
        sensor.async_write_ha_state = MagicMock()
        coord.async_add_listener(sensor._handle_coordinator_update)

        # Vor Mitternacht: Wert sichtbar
        before_midnight = datetime(2026, 12, 6, 22, 59, tzinfo=timezone.utc)
        with patch("homeassistant.util.dt.utcnow", return_value=before_midnight):
            assert sensor.native_value == 12.8
            assert sensor.last_reset == yesterday

        # Punkt Mitternacht: Der Wert bleibt stehen, mit dem last_reset des Vortags
        at_midnight = datetime(2026, 12, 6, 23, 0, 0, tzinfo=timezone.utc)  # 00:00:00 MEZ
        with patch("homeassistant.util.dt.utcnow", return_value=at_midnight):
            assert sensor.available is True
            assert sensor.native_value == 12.8
            assert sensor.last_reset == yesterday

        # Zur Frist (00:30): Timer feuert → neuer Abruf statt State-Write;
        # die Vortagssumme gilt ab jetzt nicht mehr
        coord.async_refresh = MagicMock(return_value="refresh-coro")
        at_deadline = datetime(2026, 12, 6, 23, 30, 0, tzinfo=timezone.utc)  # 00:30:00 MEZ
        with patch("homeassistant.util.dt.utcnow", return_value=at_deadline):
            captured["action"](datetime(2026, 12, 7, 0, 30, tzinfo=VIENNA))
            coord.hass.async_create_task.assert_called_once_with("refresh-coro")
            sensor.async_write_ha_state.assert_not_called()
            assert sensor.native_value is None
            assert sensor.last_reset is None

    @pytest.mark.parametrize(
        "data",
        [
            None,
            {"value": 0.0, "day_start": datetime(2026, 12, 7, 0, 0, tzinfo=VIENNA), "available": True, "last_valid_ts": None},
            {"value": 5.2, "day_start": datetime(2026, 12, 7, 0, 0, tzinfo=VIENNA), "available": True, "last_valid_ts": None},
            {"value": None, "day_start": datetime(2026, 12, 7, 0, 0, tzinfo=VIENNA), "available": True, "last_valid_ts": None},
            {"value": 5.2, "day_start": datetime(2026, 12, 7, 0, 0, tzinfo=VIENNA), "available": False, "last_valid_ts": None},
            {"value": 5.2, "day_start": datetime(2026, 12, 6, 0, 0, tzinfo=VIENNA), "available": True, "last_valid_ts": None},
        ],
        ids=["no_data", "zero_today", "positive_today", "unknown_today", "unavailable", "yesterday"],
    )
    @pytest.mark.parametrize(
        "now_utc",
        [
            datetime(2026, 12, 7, 11, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 6, 23, 5, tzinfo=timezone.utc),  # 00:05 MEZ, Vortag gehalten
        ],
        ids=["midday", "hold_window"],
    )
    def test_numeric_native_value_always_has_last_reset(self, data, now_utc):
        """Invariante für HA-Recorder: ein numerischer Wert tritt nie mit last_reset=None auf."""
        coord = self._make_precip_coordinator(data)
        sensor = GeoSpherePrecipitationTodaySensor(coord, ENTRY_ID, LOCATION_NAME)

        with patch("homeassistant.util.dt.utcnow", return_value=now_utc):
            if sensor.native_value is not None:
                assert sensor.last_reset is not None
                assert sensor.last_reset == data["day_start"]
