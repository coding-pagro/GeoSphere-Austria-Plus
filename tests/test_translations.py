"""Übersetzungsdateien: gleiche Schlüssel und alle Texte der INCA-Istwerte (#113)."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from custom_components.geosphere_austria_plus.const import (
    CONF_ENABLE_LOCATION_CURRENT,
    CONF_ENABLE_RAIN_NOWCAST,
)
from custom_components.geosphere_austria_plus.binary_sensor import RainExpectedBinarySensor
from custom_components.geosphere_austria_plus.sensor import (
    AIR_QUALITY_SENSORS,
    LOCATION_SENSORS,
    RAIN_NOWCAST_SENSORS,
    SENSORS,
    GeoSphereCurrentWarningSensor,
    GeoSphereUpcomingWarningSensor,
    GeoSphereWarningSensor,
    LocationAnalysisTimeSensor,
)

_BASE = Path(__file__).parent.parent / "custom_components" / "geosphere_austria_plus"
_FILES = {
    "strings": _BASE / "strings.json",
    "en": _BASE / "translations" / "en.json",
    "de": _BASE / "translations" / "de.json",
}
TEXTS = {name: json.loads(path.read_text(encoding="utf-8")) for name, path in _FILES.items()}


def _paths(node, prefix=""):
    if not isinstance(node, dict):
        return {prefix}
    return {path for key, value in node.items() for path in _paths(value, f"{prefix}/{key}")}


def test_english_translation_is_the_source():
    assert TEXTS["en"] == TEXTS["strings"]


def test_german_has_the_same_keys():
    assert _paths(TEXTS["de"]) == _paths(TEXTS["strings"])


@pytest.mark.parametrize("language", TEXTS)
def test_no_text_is_empty(language):
    def values(node):
        if isinstance(node, dict):
            return [v for child in node.values() for v in values(child)]
        return [node]

    assert all(isinstance(v, str) and v.strip() for v in values(TEXTS[language]))


@pytest.mark.parametrize("language", TEXTS)
def test_every_described_sensor_has_a_name(language):
    names = TEXTS[language]["entity"]["sensor"]
    keys = [
        d.translation_key
        for d in (*SENSORS, *LOCATION_SENSORS, *RAIN_NOWCAST_SENSORS, *AIR_QUALITY_SENSORS)
    ]
    keys.append(LocationAnalysisTimeSensor._attr_translation_key)
    assert [key for key in keys if key not in names] == []
    binary = TEXTS[language]["entity"]["binary_sensor"]
    assert RainExpectedBinarySensor._attr_translation_key in binary


_WARNING_KEYS = [
    cls._attr_translation_key
    for cls in (
        GeoSphereWarningSensor, GeoSphereCurrentWarningSensor, GeoSphereUpcomingWarningSensor
    )
]


@pytest.mark.parametrize("language", TEXTS)
def test_warning_sensors_have_different_names(language):
    names = TEXTS[language]["entity"]["sensor"]
    assert len({names[key]["name"] for key in _WARNING_KEYS}) == 3


@pytest.mark.parametrize(("language", "levels"), [
    ("strings", ["No warning", "Yellow", "Orange", "Red"]),
    ("en", ["No warning", "Yellow", "Orange", "Red"]),
    ("de", ["Keine Warnung", "Gelb", "Orange", "Rot"]),
])
def test_warning_levels_are_displayed_as_text(language, levels):
    """Der Zustand bleibt die Zahl, Home Assistant zeigt dazu den Text."""
    sensors = TEXTS[language]["entity"]["sensor"]
    for key in _WARNING_KEYS:
        assert sensors[key]["state"] == dict(zip("0123", levels, strict=True))


def test_warning_levels_have_no_numeric_metadata():
    """Mit Einheit oder state_class zeigte Home Assistant die Zahl statt des Textes."""
    names = ("state_class", "device_class", "unit_of_measurement", "native_unit_of_measurement")
    for cls in (
        GeoSphereWarningSensor, GeoSphereCurrentWarningSensor, GeoSphereUpcomingWarningSensor
    ):
        sensor = cls(MagicMock(), "entry", "Wien")
        assert getattr(sensor, "entity_description", None) is None
        for name in names:
            assert getattr(sensor, name, None) is None
            assert getattr(sensor, f"_attr_{name}", None) is None


def test_warning_sensors_share_their_icons():
    icons = json.loads((_BASE / "icons.json").read_text(encoding="utf-8"))["entity"]["sensor"]
    assert [icons[key] for key in _WARNING_KEYS] == [icons["warning_level"]] * 3


@pytest.mark.parametrize("language", TEXTS)
@pytest.mark.parametrize("path", [("options", "init"), ("config", "reconfigure")])
def test_rain_nowcast_switch_has_label_and_description(language, path):
    """Die Ersteinrichtung zeigt den Schalter nicht (#131)."""
    flow, step = path
    texts = TEXTS[language][flow]["step"][step]
    assert CONF_ENABLE_RAIN_NOWCAST in texts["data"]
    assert CONF_ENABLE_RAIN_NOWCAST in texts["data_description"]
    assert CONF_ENABLE_RAIN_NOWCAST not in TEXTS[language]["config"]["step"]["user"]["data"]


@pytest.mark.parametrize("language", TEXTS)
@pytest.mark.parametrize(
    "path", [("options", "init"), ("config", "user"), ("config", "reconfigure")]
)
def test_switch_has_label_and_description(language, path):
    flow, step = path
    texts = TEXTS[language][flow]["step"][step]
    assert CONF_ENABLE_LOCATION_CURRENT in texts["data"]
    assert CONF_ENABLE_LOCATION_CURRENT in texts["data_description"]


@pytest.mark.parametrize("language", TEXTS)
@pytest.mark.parametrize(
    "path", [("options", "init"), ("config", "user"), ("config", "reconfigure")]
)
def test_switch_says_when_the_weather_entities_use_the_values(language, path):
    """Ohne Station nutzen auch die Wetterentitäten die INCA-Werte (#128)."""
    flow, step = path
    text = TEXTS[language][flow]["step"][step]["data_description"][CONF_ENABLE_LOCATION_CURRENT]
    if language == "de":
        assert (
            "Ohne TAWES-Station übernehmen auch die Wetter-Entitäten Temperatur, "
            "Luftfeuchtigkeit, Taupunkt, Wind und Luftdruck aus dieser Analyse."
        ) in text
        assert "nutzen sie nicht" not in text
    else:
        assert (
            "Without a TAWES station, the weather entities also take temperature, "
            "humidity, dew point, wind and pressure from this analysis."
        ) in text
        assert "do not use them" not in text


@pytest.mark.parametrize(("language", "name"), [
    ("strings", "Pressure at sea level (Location)"),
    ("en", "Pressure at sea level (Location)"),
    ("de", "Luftdruck Meereshöhe (Standort)"),
])
def test_location_pressure_is_named_as_sea_level_pressure(language, name):
    assert TEXTS[language]["entity"]["sensor"]["pressure_reduced_location"]["name"] == name


def test_icons_come_from_the_icon_translations():
    """Ein fest gesetztes Icon ließe sich nicht übersetzen, ein falscher Schlüssel fiele nicht auf."""
    icons, names = (
        json.loads((_BASE / name).read_text(encoding="utf-8"))["entity"]["sensor"]
        for name in ("icons.json", "strings.json")
    )
    descriptions = (*SENSORS, *LOCATION_SENSORS, *RAIN_NOWCAST_SENSORS, *AIR_QUALITY_SENSORS)
    assert [d.key for d in descriptions if d.icon is not None] == []
    assert set(icons) <= set(names)
    moved = {
        "wind_direction": "compass-rose", "wind_direction_location": "compass-rose",
        "snow_height": "snowflake", "no2": "molecule", "o3": "sun-wireless",
        "pm10": "air-filter", "pm25": "air-filter",
    }
    assert {key: icons[key] for key in moved} == {
        key: {"default": f"mdi:{icon}"} for key, icon in moved.items()
    }
