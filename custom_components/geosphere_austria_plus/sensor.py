"""GeoSphere Austria Plus – Istwerte, Niederschlag, Luftqualität und Wetterwarnungen."""
from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    DEGREE,
    PERCENTAGE,
    EntityCategory,
    UnitOfIrradiance,
    UnitOfLength,
    UnitOfPressure,
    UnitOfSpeed,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity, DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .api import describe_error
from .const import (
    ATTRIBUTION,
    DOMAIN,
    CONF_NAME,
    DATA_CURRENT,
    DATA_LOCATION_CURRENT,
    DATA_PRECIPITATION_LOCATION,
    DATA_PRECIPITATION_TODAY,
    DATA_RAIN_NOWCAST,
    DATA_WARNINGS,
    DATA_AIR_QUALITY,
    WARNING_TYPES,
    WARNING_LEVELS,
    AQI_BREAKPOINTS,
)
from .coordinator import (
    IncaDomainMixin,
    GeoSphereLocationCurrentCoordinator,
    GeoSpherePrecipitationTodayCoordinator,
    GeoSphereRainNowcastCoordinator,
    GeoSphereWarningsCoordinator,
    GeoSphereAirQualityCoordinator,
    PrecipitationTodayData,
    precipitation_day_is_current,
)
from .precipitation_total import PrecipitationTotal
from .rain_nowcast import RainOutlook

def _micrograms_per_cubic_meter() -> str:
    """Einheit µg/m³ passend zur laufenden Home-Assistant-Version liefern.

    UnitOfDensity gibt es ab Home Assistant 2026.7; die alte Konstante entfällt
    mit 2027.8. Beide ergeben dieselbe Einheit.
    """
    try:
        from homeassistant.const import UnitOfDensity
    except ImportError:
        from homeassistant.const import CONCENTRATION_MICROGRAMS_PER_CUBIC_METER

        legacy_unit: str = CONCENTRATION_MICROGRAMS_PER_CUBIC_METER
        return legacy_unit
    return UnitOfDensity.MICROGRAMS_PER_CUBIC_METER


_MICROGRAMS_PER_CUBIC_METER = _micrograms_per_cubic_meter()


_LOGGER = logging.getLogger(__name__)


# Alle Daten werden zentral pro Coordinator abgerufen — Entities pollen nicht
# selbst. Daher kein Limit auf parallele State-Updates nötig.
PARALLEL_UPDATES = 0


def _make_device_info(entry_id: str, location_name: str) -> DeviceInfo:
    """Gemeinsame DeviceInfo für alle GeoSphere-Entities."""
    return DeviceInfo(
        identifiers={(DOMAIN, entry_id)},
        name=location_name,
        manufacturer="GeoSphere Austria",
        model="DataHub API v1",
        entry_type=DeviceEntryType.SERVICE,
        configuration_url="https://dataset.api.hub.geosphere.at/v1",
    )


@dataclass(frozen=True)
class CurrentValueSensorDescription(SensorEntityDescription):
    """Istwert mit TAWES-Parameternamen; Quelle ist die Station oder INCA."""
    param: str = ""


SENSORS: tuple[CurrentValueSensorDescription, ...] = (
    CurrentValueSensorDescription(
        key="temperature",        translation_key="temperature",
        param="TL",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    CurrentValueSensorDescription(
        key="dew_point",          translation_key="dew_point",
        param="TP",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    CurrentValueSensorDescription(
        key="humidity",           translation_key="humidity",
        param="RF",
        native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    CurrentValueSensorDescription(
        key="wind_direction",     translation_key="wind_direction",
        param="DD",
        native_unit_of_measurement=DEGREE,
        # Als Winkel gemittelt: 350° und 10° ergeben 0°, nicht 180°.
        state_class=SensorStateClass.MEASUREMENT_ANGLE,
        icon="mdi:compass-rose",
    ),
    CurrentValueSensorDescription(
        key="wind_speed",         translation_key="wind_speed",
        param="FF",
        native_unit_of_measurement=UnitOfSpeed.METERS_PER_SECOND,
        device_class=SensorDeviceClass.WIND_SPEED,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    CurrentValueSensorDescription(
        key="wind_gust",          translation_key="wind_gust",
        param="FFX",
        native_unit_of_measurement=UnitOfSpeed.METERS_PER_SECOND,
        device_class=SensorDeviceClass.WIND_SPEED,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    CurrentValueSensorDescription(
        key="pressure",           translation_key="pressure",
        param="P",
        native_unit_of_measurement=UnitOfPressure.HPA,
        device_class=SensorDeviceClass.PRESSURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    CurrentValueSensorDescription(
        key="pressure_reduced",   translation_key="pressure_reduced",
        param="PRED",
        native_unit_of_measurement=UnitOfPressure.HPA,
        device_class=SensorDeviceClass.PRESSURE,
        state_class=SensorStateClass.MEASUREMENT,
        # Spezialwert (auf Meereshöhe reduziert) — User die das wollen,
        # aktivieren ihn explizit. Vermeidet Doppelt-Pressure-Sensoren.
        entity_registry_enabled_default=False,
    ),
    CurrentValueSensorDescription(
        key="precipitation",      translation_key="precipitation",
        param="RR",
        native_unit_of_measurement=UnitOfLength.MILLIMETERS,
        device_class=SensorDeviceClass.PRECIPITATION,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    CurrentValueSensorDescription(
        key="sunshine_duration",  translation_key="sunshine_duration",
        param="SO",
        native_unit_of_measurement=UnitOfTime.SECONDS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        # Niche-Einheit (s/10min) — selten in Dashboards genutzt.
        entity_registry_enabled_default=False,
    ),
    CurrentValueSensorDescription(
        key="snow_height",        translation_key="snow_height",
        param="SCHNEE",
        native_unit_of_measurement=UnitOfLength.CENTIMETERS,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:snowflake",
        # Saisonaler Sensor — User in Bergregionen aktivieren ihn manuell.
        entity_registry_enabled_default=False,
    ),
    CurrentValueSensorDescription(
        key="global_radiation",   translation_key="global_radiation",
        param="GLOW",
        native_unit_of_measurement=UnitOfIrradiance.WATTS_PER_SQUARE_METER,
        device_class=SensorDeviceClass.IRRADIANCE,
        state_class=SensorStateClass.MEASUREMENT,
        # Spezialsensor (PV/Solar-Use-Case) — opt-in.
        entity_registry_enabled_default=False,
    ),
    CurrentValueSensorDescription(
        key="soil_temperature_10cm", translation_key="soil_temperature_10cm",
        param="TB1",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)


def _location_sensors(
    enabled_by_key: dict[str, bool],
) -> tuple[CurrentValueSensorDescription, ...]:
    """Beschreibungen der Stationssensoren für die Istwerte am Standort ableiten."""
    source = {description.key: description for description in SENSORS}
    return tuple(
        replace(
            source[key],
            key=f"{key}_location",
            translation_key=f"{key}_location",
            entity_registry_enabled_default=enabled,
        )
        for key, enabled in enabled_by_key.items()
    )


# Istwerte an den Koordinaten aus der INCA-Analyse (#113). Der Druck auf
# Meereshöhe ist hier an: INCA liefert keinen Stationsdruck.
LOCATION_SENSORS = _location_sensors({
    "temperature": True,
    "humidity": True,
    "dew_point": True,
    "wind_speed": True,
    "wind_direction": True,
    "pressure_reduced": True,
    "global_radiation": False,
})


@dataclass(frozen=True)
class AirQualitySensorDescription(SensorEntityDescription):
    """SensorEntityDescription für Schadstoff-Sensoren."""
    param: str = ""


AIR_QUALITY_SENSORS: tuple[AirQualitySensorDescription, ...] = (
    AirQualitySensorDescription(
        key="no2",            translation_key="no2",
        param="no2surf",
        native_unit_of_measurement=_MICROGRAMS_PER_CUBIC_METER,
        device_class=SensorDeviceClass.NITROGEN_DIOXIDE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:molecule",
    ),
    AirQualitySensorDescription(
        key="o3",             translation_key="o3",
        param="o3surf",
        native_unit_of_measurement=_MICROGRAMS_PER_CUBIC_METER,
        device_class=SensorDeviceClass.OZONE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:sun-wireless",
    ),
    AirQualitySensorDescription(
        key="pm10",           translation_key="pm10",
        param="pm10surf",
        native_unit_of_measurement=_MICROGRAMS_PER_CUBIC_METER,
        device_class=SensorDeviceClass.PM10,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:air-filter",
    ),
    AirQualitySensorDescription(
        key="pm25",           translation_key="pm25",
        param="pm25surf",
        native_unit_of_measurement=_MICROGRAMS_PER_CUBIC_METER,
        device_class=SensorDeviceClass.PM25,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:air-filter",
    ),
)

_AQI_ATTR_KEY: dict[str, str] = {
    "no2surf":  "no2_index",
    "o3surf":   "o3_index",
    "pm10surf": "pm10_index",
    "pm25surf": "pm25_index",
}


@dataclass(frozen=True, kw_only=True)
class RainNowcastSensorDescription(SensorEntityDescription):
    """Sensor aus dem Regen-Nowcast (#131)."""

    value_fn: Callable[[RainOutlook], datetime | float | None]


# Ohne state_class: Es sind Prognosen, keine Messwerte.
RAIN_NOWCAST_SENSORS: tuple[RainNowcastSensorDescription, ...] = (
    RainNowcastSensorDescription(
        key="rain_start",
        translation_key="rain_start",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda outlook: outlook.start,
    ),
    RainNowcastSensorDescription(
        key="rain_end",
        translation_key="rain_end",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda outlook: outlook.end,
    ),
    RainNowcastSensorDescription(
        key="precipitation_next_hour",
        translation_key="precipitation_next_hour",
        device_class=SensorDeviceClass.PRECIPITATION,
        native_unit_of_measurement=UnitOfLength.MILLIMETERS,
        value_fn=lambda outlook: outlook.amount,
    ),
)


def _compute_aqi_level(value: float, param: str) -> int:
    """EU-Luftqualitätsstufe (1–6) für einen einzelnen Schadstoff berechnen.

    Der Wert zählt auf ganze µg/m³ gerundet: 5,4 gehört bei PM2.5 noch zu 0–5.
    So rechnet auch der Tagesindex von GeoSphere (chem_aqi-v1-1d-3km, #137).
    """
    for i, upper in enumerate(AQI_BREAKPOINTS[param]):
        if value < upper + 0.5:
            return i + 1
    return 6


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Sensoren aller eingerichteten Quellen registrieren."""
    coordinators = hass.data[DOMAIN][entry.entry_id]
    entry_id = entry.entry_id
    location_name = (
        entry.options.get(CONF_NAME)
        or entry.data.get(CONF_NAME)
        or entry.title
    )

    entities: list[SensorEntity] = []

    # TAWES-Sensoren nur wenn Station konfiguriert und erreichbar
    current_coordinator = coordinators.get(DATA_CURRENT)
    if current_coordinator is not None:
        entities += [
            CurrentValueSensor(current_coordinator, description, entry_id, location_name)
            for description in SENSORS
        ]

    location_coordinator = coordinators.get(DATA_LOCATION_CURRENT)
    if location_coordinator is not None:
        entities += [
            CurrentValueSensor(location_coordinator, description, entry_id, location_name)
            for description in LOCATION_SENSORS
        ]
        entities.append(
            LocationAnalysisTimeSensor(location_coordinator, entry_id, location_name)
        )

    precip_today_coordinator = coordinators.get(DATA_PRECIPITATION_TODAY)
    if precip_today_coordinator is not None:
        entities += [
            GeoSpherePrecipitationTodaySensor(
                precip_today_coordinator, entry_id, location_name
            ),
            GeoSpherePrecipitationTotalSensor(
                precip_today_coordinator, entry_id, location_name
            ),
        ]

    precip_location_coordinator = coordinators.get(DATA_PRECIPITATION_LOCATION)
    if precip_location_coordinator is not None:
        entities += [
            GeoSpherePrecipitationLocationSensor(
                precip_location_coordinator, entry_id, location_name
            ),
            GeoSpherePrecipitationLocationTotalSensor(
                precip_location_coordinator, entry_id, location_name
            ),
        ]

    rain_coordinator = coordinators.get(DATA_RAIN_NOWCAST)
    if rain_coordinator is not None:
        entities += [
            RainNowcastSensor(rain_coordinator, description, entry_id, location_name)
            for description in RAIN_NOWCAST_SENSORS
        ]

    warnings_coordinator = coordinators.get(DATA_WARNINGS)
    if warnings_coordinator is not None:
        entities += [
            GeoSphereWarningSensor(warnings_coordinator, entry_id, location_name),
            GeoSphereCurrentWarningSensor(warnings_coordinator, entry_id, location_name),
            GeoSphereUpcomingWarningSensor(warnings_coordinator, entry_id, location_name),
        ]

    aq_coordinator = coordinators.get(DATA_AIR_QUALITY)
    if aq_coordinator is not None:
        for description in AIR_QUALITY_SENSORS:
            entities.append(
                AirQualitySensor(aq_coordinator, description, entry_id, location_name)
            )
        entities.append(
            AirQualityIndexSensor(aq_coordinator, entry_id, location_name)
        )

    # Aktive unique_ids für spätere Cleanup-Logik registrieren
    coordinators.setdefault("_active_unique_ids", set()).update(
        e.unique_id for e in entities
    )

    async_add_entities(entities)


class CurrentValueSensor(CoordinatorEntity[DataUpdateCoordinator[dict[str, Any]]], SensorEntity):
    """Einzelner Istwert als HA-Sensor.

    Der Koordinator liefert ein flaches Dict mit TAWES-Parameternamen: die
    Messwerte der Station oder die INCA-Analyse an den Koordinaten (#113).
    """

    _attr_has_entity_name = True
    _attr_attribution = ATTRIBUTION
    # Narrow the inherited attribute type so mypy sees the custom .param field.
    entity_description: CurrentValueSensorDescription

    def __init__(
        self,
        coordinator: DataUpdateCoordinator[dict[str, Any]],
        description: CurrentValueSensorDescription,
        entry_id: str,
        location_name: str,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"geosphere_plus_{entry_id}_{description.key}"
        self._attr_device_info = _make_device_info(entry_id, location_name)

    @property
    def available(self) -> bool:
        """Return False when the source does not provide this parameter at all.

        Distinguishes two cases:
        - param key absent from coordinator.data → station has no sensor for it,
          or the INCA record is empty because the analysis is too old →
          entity shows as 'unavailable' (Nicht verfügbar)
        - param key present but value is None → sensor exists but had a null reading →
          entity shows as 'unknown' (Unbekannt)
        """
        if not getattr(super(), "available", True):
            return False
        # Defensive None-check: at runtime coordinator.data is None before the
        # first refresh completes (mypy treats DataUpdateCoordinator.data as
        # non-Optional, but it's only populated after the first successful
        # update — getattr defeats the static check while keeping the guard).
        data = getattr(self.coordinator, "data", None)
        if data is None:
            return False
        return self.entity_description.param in data

    @property
    def native_value(self) -> float | None:
        data = getattr(self.coordinator, "data", None)
        if data is None:
            return None
        v: float | None = data.get(self.entity_description.param)
        return v


class LocationAnalysisTimeSensor(
    CoordinatorEntity[GeoSphereLocationCurrentCoordinator], SensorEntity
):
    """Zeitstempel der INCA-Analyse, aus der die Istwerte am Standort stammen (#113)."""

    _attr_has_entity_name = True
    _attr_attribution = ATTRIBUTION
    _attr_translation_key = "analysis_time_location"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        coordinator: GeoSphereLocationCurrentCoordinator,
        entry_id: str,
        location_name: str,
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"geosphere_plus_{entry_id}_analysis_time_location"
        self._attr_device_info = _make_device_info(entry_id, location_name)

    @property
    def available(self) -> bool:
        """Auch bei veralteter Analyse oder API-Fehler verfügbar.

        Der Zeitstempel erklärt dann, warum die Messwerte fehlen. Der Zustand
        des letzten Abrufs zählt deshalb bewusst nicht.
        """
        return self.coordinator.analysis_time is not None

    @property
    def native_value(self) -> datetime | None:
        return self.coordinator.analysis_time


class RainNowcastSensor(CoordinatorEntity[GeoSphereRainNowcastCoordinator], SensorEntity):
    """Regenbeginn, Regenende oder Menge der nächsten 60 Minuten (#131)."""

    _attr_has_entity_name = True
    _attr_attribution = ATTRIBUTION
    entity_description: RainNowcastSensorDescription

    def __init__(
        self,
        coordinator: GeoSphereRainNowcastCoordinator,
        description: RainNowcastSensorDescription,
        entry_id: str,
        location_name: str,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"geosphere_plus_{entry_id}_{description.key}"
        self._attr_device_info = _make_device_info(entry_id, location_name)

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.usable

    @property
    def native_value(self) -> datetime | float | None:
        return self.entity_description.value_fn(self.coordinator.outlook)


class GeoSpherePrecipitationTodaySensor(
    CoordinatorEntity[GeoSpherePrecipitationTodayCoordinator], SensorEntity
):
    """Tages-Niederschlagssumme (seit lokaler Mitternacht) der TAWES-Station.

    Kurz nach Mitternacht zeigt der Sensor noch die Vortagssumme mit dem
    `last_reset` des Vortags; der Koordinator setzt erst zurück, wenn das
    letzte Intervall des Vortags veröffentlicht ist (#101).

    Hinweis: Gemessen wird am Standort der konfigurierten TAWES-Station,
    nicht an den konfigurierten Koordinaten.
    """

    _attr_has_entity_name = True
    _attr_attribution = ATTRIBUTION
    _attr_translation_key = "precipitation_today"
    _attr_device_class = SensorDeviceClass.PRECIPITATION
    _attr_native_unit_of_measurement = UnitOfLength.MILLIMETERS
    _attr_state_class = SensorStateClass.TOTAL
    _attr_entity_registry_enabled_default = True

    def __init__(
        self,
        coordinator: GeoSpherePrecipitationTodayCoordinator,
        entry_id: str,
        location_name: str,
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"geosphere_plus_{entry_id}_precipitation_today"
        self._attr_device_info = _make_device_info(entry_id, location_name)

    def _current_day_data(self) -> PrecipitationTodayData | None:
        """Koordinatordaten nur liefern, wenn sie jetzt gelten.

        Das sind die Daten des laufenden lokalen Tages und, bis zur
        Rücksetzfrist des Koordinators, die des Vortags: Nach Mitternacht
        bleibt die Vortagssumme stehen, bis ihr letztes Intervall
        veröffentlicht ist (#101).
        """
        data: PrecipitationTodayData | None = getattr(self.coordinator, "data", None)
        if data is None:
            return None
        if not precipitation_day_is_current(
            data["day_start"],
            dt_util.utcnow(),
            self.coordinator.reset_deadline_minutes,
        ):
            return None
        return data

    @property
    def available(self) -> bool:
        if not getattr(super(), "available", True):
            return False
        data: PrecipitationTodayData | None = getattr(self.coordinator, "data", None)
        if data is None:
            return False
        return bool(data["available"])

    @property
    def native_value(self) -> float | None:
        data = self._current_day_data()
        if data is None or not data["available"]:
            return None
        return data["value"]

    @property
    def last_reset(self) -> datetime | None:
        data = self._current_day_data()
        if data is None or not data["available"]:
            return None
        return data["day_start"]


class GeoSpherePrecipitationLocationSensor(GeoSpherePrecipitationTodaySensor):
    """Tages-Niederschlagssumme (seit lokaler Mitternacht) an den Koordinaten.

    Quelle ist die INCA-Analyse (1 km, Stundensummen aus Stationen, Radar und
    Geländemodell), keine Messung. Eigene Entität statt Ersatz für den
    Stationssensor: Beide Quellen unter einer Unique-ID würden sich in der
    Langzeitstatistik vermischen, sobald eine Station hinzukommt oder entfällt.
    """

    _attr_translation_key = "precipitation_today_location"

    def __init__(
        self,
        coordinator: GeoSpherePrecipitationTodayCoordinator,
        entry_id: str,
        location_name: str,
    ) -> None:
        super().__init__(coordinator, entry_id, location_name)
        self._attr_unique_id = f"geosphere_plus_{entry_id}_precipitation_today_location"


class _PrecipitationTotalStoredData(ExtraStoredData):
    """Zählerstand samt Buchungen, gemeinsam gespeichert."""

    def __init__(self, counter: PrecipitationTotal) -> None:
        self._counter = counter

    def as_dict(self) -> dict[str, Any]:
        return self._counter.as_dict()


class GeoSpherePrecipitationTotalSensor(
    CoordinatorEntity[GeoSpherePrecipitationTodayCoordinator],
    RestoreEntity,
    SensorEntity,
):
    """Fortlaufende Niederschlagssumme der TAWES-Station (#116).

    Zählt ab der Einrichtung und setzt nie zurück. Gebucht wird aus den
    Tagessummen des Koordinators (`day_sums`), siehe `PrecipitationTotal`.

    Verfügbar erst, wenn nach dem Hinzufügen Summen gebucht sind: HA speichert
    den Zustand nur alle 15 Minuten, nach einem Absturz wäre der
    wiederhergestellte Stand zu klein und sähe für die Statistik wie ein
    Zurücksetzen aus. Danach bleibt der Stand auch bei einem Ausfall stehen.
    """

    _attr_has_entity_name = True
    _attr_attribution = ATTRIBUTION
    _attr_translation_key = "precipitation_total"
    _attr_device_class = SensorDeviceClass.PRECIPITATION
    _attr_native_unit_of_measurement = UnitOfLength.MILLIMETERS
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(
        self,
        coordinator: GeoSpherePrecipitationTodayCoordinator,
        entry_id: str,
        location_name: str,
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"geosphere_plus_{entry_id}_precipitation_total"
        self._attr_device_info = _make_device_info(entry_id, location_name)
        self._counter = PrecipitationTotal()
        self._counting = False

    async def async_added_to_hass(self) -> None:
        """Erst wiederherstellen, dann buchen, dann den Zustand schreiben."""
        if (stored := await self.async_get_last_extra_data()) is not None:
            try:
                self._counter = PrecipitationTotal.from_dict(stored.as_dict())
            except ValueError as err:
                _LOGGER.warning(
                    "%s: Gespeicherter Zählerstand ist nicht lesbar, der Zähler "
                    "beginnt bei 0: %s",
                    self.entity_id,
                    describe_error(err),
                )
        await super().async_added_to_hass()
        self._book()

    @property
    def extra_restore_state_data(self) -> ExtraStoredData:
        return _PrecipitationTotalStoredData(self._counter)

    def _book(self) -> None:
        """Die Summen des letzten erfolgreichen Abrufs buchen."""
        data: PrecipitationTodayData | None = getattr(self.coordinator, "data", None)
        if data is None or not self.coordinator.last_update_success:
            return
        if all(value is None for value in data["day_sums"].values()):
            return
        # Die Zeitzone legt fest, welche Intervalle zu einem Datum gehören
        source_key = f"{self.coordinator.source_id}@{self.hass.config.time_zone}"
        self._counter.update(source_key, data["day_sums"])
        self._counting = True

    @callback
    def _handle_coordinator_update(self) -> None:
        self._book()
        super()._handle_coordinator_update()

    @property
    def available(self) -> bool:
        # Bewusst ohne super().available: Der Zähler bleibt bei einem Ausfall
        data: PrecipitationTodayData | None = getattr(self.coordinator, "data", None)
        return self._counting and data is not None and data["has_rr"]

    @property
    def native_value(self) -> float:
        return self._counter.total


class GeoSpherePrecipitationLocationTotalSensor(GeoSpherePrecipitationTotalSensor):
    """Fortlaufende Niederschlagssumme an den Koordinaten (INCA-Analyse)."""

    _attr_translation_key = "precipitation_total_location"

    @property
    def available(self) -> bool:
        if isinstance(self.coordinator, IncaDomainMixin) and self.coordinator.out_of_domain:
            return False
        return super().available

    def __init__(
        self,
        coordinator: GeoSpherePrecipitationTodayCoordinator,
        entry_id: str,
        location_name: str,
    ) -> None:
        super().__init__(coordinator, entry_id, location_name)
        self._attr_unique_id = f"geosphere_plus_{entry_id}_precipitation_total_location"


class GeoSphereWarningSensor(
    CoordinatorEntity[GeoSphereWarningsCoordinator], SensorEntity
):
    """Höchste Stufe aller gültigen Warnungen (0 = keine, 1–3 = gelb/orange/rot).

    Laufende und angekündigte Warnungen zählen gemeinsam.
    """

    _attr_has_entity_name = True
    _attr_attribution = ATTRIBUTION
    _attr_translation_key = "warning_level"
    # Lange Texte, die sich kaum ändern: nur am Zustand, nicht in der Datenbank
    _unrecorded_attributes = frozenset({"warnings"})

    def __init__(
        self,
        coordinator: GeoSphereWarningsCoordinator,
        entry_id: str,
        location_name: str,
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"geosphere_plus_{entry_id}_{self._attr_translation_key}"
        self._attr_device_info = _make_device_info(entry_id, location_name)

    @staticmethod
    def _includes(warning: dict[str, Any], now: float) -> bool:
        """Zählt diese gültige Warnung bei diesem Sensor?"""
        return True

    def _active_warnings(self) -> list[dict[str, Any]]:
        """Warnungen, deren Ende noch nicht erreicht ist (ohne Ende: gültig).

        Die API liefert nur laufende und kommende Warnungen; der Filter greift,
        wenn der Coordinator bei einem Ausfall noch zwischengespeicherte Daten
        ausliefert.
        """
        now = self.coordinator.evaluation_time
        return [
            w for w in (self.coordinator.data or [])
            if w["level"] is not None
            and (w.get("end") is None or w["end"] > now) and self._includes(w, now)
        ]

    @property
    def native_value(self) -> int | None:
        """Höchste Stufe der Warnungen dieses Sensors (0 ohne Warnung).

        „Unbekannt“, wenn nur eine nicht lesbare Warnung vorliegt: Sie könnte für
        diesen Sensor gelten, 0 wäre eine falsche Entwarnung.
        """
        warnings = self._active_warnings()
        if not warnings:
            unreadable = any(w["level"] is None for w in self.coordinator.data or [])
            return None if unreadable else 0
        return int(max(w["level"] for w in warnings))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Die Warnungen dieses Sensors als strukturierte Attribute."""
        warnings = self._active_warnings()
        result = []
        for w in warnings:
            entry: dict[str, Any] = {
                "type": WARNING_TYPES.get(w["type_id"], str(w["type_id"])),
                "level": w["level"],
                "level_name": WARNING_LEVELS.get(w["level"], str(w["level"])),
                "text": w["text"],
            }
            if w.get("begin") is not None:
                entry["begin"] = datetime.fromtimestamp(
                    w["begin"], tz=timezone.utc
                ).isoformat()
            if w.get("end") is not None:
                entry["end"] = datetime.fromtimestamp(
                    w["end"], tz=timezone.utc
                ).isoformat()
            if w.get("effects"):
                entry["effects"] = w["effects"]
            if w.get("recommendations"):
                entry["recommendations"] = w["recommendations"]
            result.append(entry)
        return {"warnings": result}


class GeoSphereCurrentWarningSensor(GeoSphereWarningSensor):
    """Höchste Stufe der Warnungen, die gerade gelten (#138)."""

    _attr_translation_key = "current_warning_level"

    @staticmethod
    def _includes(warning: dict[str, Any], now: float) -> bool:
        """Begonnen. Eine Warnung ohne Beginn gilt als laufend."""
        begin = warning.get("begin")
        return begin is None or begin <= now


class GeoSphereUpcomingWarningSensor(GeoSphereWarningSensor):
    """Höchste Stufe der Warnungen, die erst beginnen (#138)."""

    _attr_translation_key = "upcoming_warning_level"

    @staticmethod
    def _includes(warning: dict[str, Any], now: float) -> bool:
        """Der Beginn liegt noch vor uns."""
        begin = warning.get("begin")
        return begin is not None and begin > now


class _AirQualityBase(
    CoordinatorEntity[GeoSphereAirQualityCoordinator], SensorEntity
):
    """Gemeinsame Basisklasse für Luftqualitäts-Sensoren."""

    _attr_has_entity_name = True
    _attr_attribution = ATTRIBUTION

    def __init__(self, coordinator: GeoSphereAirQualityCoordinator) -> None:
        super().__init__(coordinator)
        # Cache: (data-Objekt, Stunde, index). Wird invalidiert, sobald
        # coordinator.data ein neues Objekt referenziert (= neuer Update-Zyklus)
        # oder eine neue Stunde beginnt — liefert der Coordinator bei einem
        # Ausfall denselben Cache weiter, rückt der Index trotzdem vor. Die
        # Stunde als Schlüssel setzt chem-Zeitstempel zur vollen Stunde voraus.
        self._cached_idx: tuple[Any, datetime, int | None] | None = None

    def _current_index(self) -> int | None:
        """Index des ersten aktuellen/zukünftigen Vorhersagepunkts.

        None, wenn die Reihe keinen solchen Zeitschritt mehr enthält (alle
        Zeitstempel mindestens eine Stunde alt, z. B. nach längerem API-Ausfall).

        Innerhalb eines Update-Zyklus wird das Ergebnis gecacht, weil
        `native_value` und `extra_state_attributes` denselben Wert je
        State-Update zweimal anfordern.
        """
        data = self.coordinator.data
        now = datetime.now(timezone.utc)
        hour = now.replace(minute=0, second=0, microsecond=0)
        if (
            self._cached_idx is not None
            and self._cached_idx[0] is data
            and self._cached_idx[1] == hour
        ):
            return self._cached_idx[2]

        timestamps: list[str] = (data or {}).get("timestamps", [])
        idx: int | None = None
        for i, ts_str in enumerate(timestamps):
            try:
                dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
            except ValueError:
                continue
            if dt > now - timedelta(hours=1):
                idx = i
                break

        self._cached_idx = (data, hour, idx)
        return idx


class AirQualitySensor(_AirQualityBase):
    """Stündlicher Schadstoffwert (erste Vorhersagestunde) als HA-Sensor."""

    # Narrow the inherited attribute type so mypy sees the custom .param field.
    entity_description: AirQualitySensorDescription
    # 24 Werte je Zustand: nur am Zustand, nicht in der Datenbank
    _unrecorded_attributes = frozenset({"forecast"})

    def __init__(
        self,
        coordinator: GeoSphereAirQualityCoordinator,
        description: AirQualitySensorDescription,
        entry_id: str,
        location_name: str,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"geosphere_plus_{entry_id}_aq_{description.param}"
        self._attr_device_info = _make_device_info(entry_id, location_name)

    @property
    def native_value(self) -> float | None:
        """Wert der aktuellen Vorhersagestunde (gerundet auf 1 Dezimalstelle)."""
        data = self.coordinator.data
        if not data:
            return None
        values = data.get(self.entity_description.param)
        if not values:
            return None
        idx = self._current_index()
        if idx is None or idx >= len(values):
            return None
        v = values[idx]
        return round(v, 1) if v is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """24-Stunden-Vorhersage ab aktueller Stunde als Liste von {time, value}-Dicts."""
        data = self.coordinator.data or {}
        timestamps: list[str] = data.get("timestamps", [])
        values: list[float | None] = data.get(self.entity_description.param, [])
        start = self._current_index()
        if start is None:
            return {"forecast": []}
        forecast = [
            {"time": ts, "value": round(v, 1)}
            for ts, v in zip(timestamps[start:start + 24], values[start:start + 24])
            if v is not None
        ]
        return {"forecast": forecast}


class AirQualityIndexSensor(_AirQualityBase):
    """EU-Luftqualitätsindex (1–6) aggregiert aus NO₂, O₃, PM10 und PM2.5."""

    _attr_translation_key = "aqi"

    def __init__(
        self,
        coordinator: GeoSphereAirQualityCoordinator,
        entry_id: str,
        location_name: str,
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"geosphere_plus_{entry_id}_aqi"
        self._attr_device_info = _make_device_info(entry_id, location_name)

    def _levels(self) -> dict[str, int]:
        """EU-Luftqualitätsstufe je Schadstoff, der für die laufende Stunde einen Wert hat."""
        data = self.coordinator.data or {}
        idx = self._current_index()
        if idx is None:
            return {}
        return {
            param: _compute_aqi_level(values[idx], param)
            for param in AQI_BREAKPOINTS
            if (values := data.get(param)) and idx < len(values) and values[idx] is not None
        }

    @property
    def native_value(self) -> int | None:
        """Höchster EU-Luftqualitätsindex aller Schadstoffe (1=Gut, 6=Extrem schlecht)."""
        return max(self._levels().values(), default=None)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """EU-Luftqualitätsstufe je Schadstoff."""
        return {_AQI_ATTR_KEY[param]: level for param, level in self._levels().items()}
