"""GeoSphere Austria Plus – WeatherEntity mit Conditions & Forecast."""
from __future__ import annotations

import logging
import math
from datetime import date, datetime, timezone, timedelta
from typing import Any, cast

from astral import Observer
from astral.sun import elevation as solar_elevation
from homeassistant.components.weather import Forecast, WeatherEntity
from homeassistant.components.weather.const import WeatherEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    UnitOfPressure,
    UnitOfSpeed,
    UnitOfTemperature,
    UnitOfLength,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_utc_time_change,
)
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    ALIGNMENT_EDGE_TOLERANCE,
    ALIGNMENT_MAX_OFFSET,
    ALIGNMENT_PUSH_INTERVAL,
    ALIGNMENT_SENSOR_MAX,
    ALIGNMENT_SENSOR_MAX_AGE,
    ALIGNMENT_SENSOR_MIN,
    ALIGNMENT_TAU_HOURS,
    ALIGNMENT_TAWES_HOLD,
    ATTRIBUTION,
    CONF_FORECAST_ALIGNMENT,
    CONF_REFERENCE_SENSOR,
    OPEN_METEO_ATTRIBUTION,
    DOMAIN,
    CONF_NAME,
    CONF_FORECAST_MODEL,
    CONF_FORECAST_MODELS,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_OPEN_METEO_FORECAST_DAYS,
    DATA_CURRENT,
    DATA_FORECASTS,
    DATA_LOCATION_CURRENT,
    DATA_OPEN_METEO_DAILY,
    DEFAULT_FORECAST_MODEL,
    FORECAST_MODEL_LABELS,
    NOWCAST_PT_FREEZING_RAIN,
    OPEN_METEO_FORECAST_DAYS_DEFAULT,
)
from .conditions import THUNDER_SY, WIND_STRONG_MS, coerce_sy, nwp_to_condition
from .daily_forecast import DaySummary, summarize_days
from .daily_window import local_day
from .forecast_alignment import (
    Alignment,
    apply_alignment,
    compute_alignment,
    hours_from,
    parse_time,
    temperature_series,
)
from .precipitation_phase import phase_from_wet_bulb, wet_bulb_temperature
from .wind import wind_direction_from_uv, wind_speed_from_uv
from .coordinator import (
    GeoSphereCurrentCoordinator,
    GeoSphereForecastCoordinator,
    GeoSphereLocationCurrentCoordinator,
    GeoSphereOpenMeteoDailyCoordinator,
)

_LOGGER = logging.getLogger(__name__)

# Alle Daten werden zentral pro Coordinator abgerufen — Entities pollen nicht
# selbst. Daher kein Limit auf parallele State-Updates nötig.
PARALLEL_UPDATES = 0

# Schwellenwerte für Conditions aus Stationsdaten
_RAIN_THRESHOLD_MM = 0.2      # RR > 0.2 mm/10min → Regen
_HEAVY_RAIN_MM = 1.0           # > 1.0 mm/10min → Starkregen
# Die Art des Niederschlags kommt aus der Feuchttemperatur (precipitation_phase).
# Die Schneehöhe (SCHNEE) misst liegenden Schnee, nicht Schneefall.
_NOWCAST_STEP = timedelta(minutes=15)
_FOG_VISIBILITY_HUM = 97       # RF > 97 % → potentiell Nebel
_CLOUD_FULL = 0.875            # Als bewölkt gilt > 87.5 % SO-Ausfall
_SUN_SECONDS_MAX = 600         # SO max. 600 s Sonnenschein je 10-Minuten-Intervall
# Sonnenhöhe, ab der SO etwas über die Bewölkung aussagt. Darunter ist SO auch
# bei klarem Himmel 0: Am wolkenlosen Morgen des 2026-11-14 zählte Wien Hohe
# Warte ab rund 3° Sonnenhöhe, volle 600 s ab 4,4°. Abschattung durch Berge
# deckt die Schwelle nicht ab.
_SUNSHINE_MIN_ELEVATION_DEG = 5.0

# Modelle, die dem Nowcast die Bewölkung liefern, in der Reihenfolge ihres Vorrangs.
_CLOUD_COVER_MODELS = ("nwp", "ensemble")

# Tag/Nacht einer Vorhersagestunde wird in ihrer Mitte beurteilt, damit eine
# überwiegend dunkle Stunde als Nacht zählt.
_HOURLY_ROW_MIDPOINT = timedelta(minutes=30)


def _parse_dt(ts: Any) -> datetime | None:
    """ISO-Zeitstempel der API (mit Z) in ein aware datetime umwandeln."""
    if not isinstance(ts, str):
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else None


def _step_span(dt: datetime, *, nowcast: bool) -> tuple[datetime, datetime]:
    """Beginn und Ende des Zeitschritts mit dem Zeitstempel dt.

    NWP und Ensemble beschreiben die Stunde ab dem Zeitstempel, der Nowcast die
    15 Minuten bis zum Zeitstempel.
    """
    return (dt - _NOWCAST_STEP, dt) if nowcast else (dt, dt + timedelta(hours=1))


def _running_step(
    entries: list[dict[str, Any]], now: datetime, *, nowcast: bool
) -> dict[str, Any] | None:
    """Eintrag, dessen Zeitschritt gerade läuft, sonst None (#155).

    Genau an einer Grenze gilt der Schritt, der beginnt (wie rain_outlook).
    Passen mehrere, gilt der erste.
    """
    for entry in entries:
        dt = _parse_dt(entry.get("datetime"))
        if dt is None:
            continue
        start, end = _step_span(dt, nowcast=nowcast)
        if start <= now < end:
            return entry
    return None


def _cloud_cover_at(series: list[list[dict[str, Any]]], moment: datetime) -> float | None:
    """Bewölkungsanteil (0–1) der Modellstunde, in der moment liegt, sonst None.

    series sind Stundenreihen in der Reihenfolge ihres Vorrangs. Die nächste
    springt ein, wenn einer die Stunde oder der Wert fehlt (#158).
    """
    for entries in series:
        hour = _running_step(entries, moment, nowcast=False)
        if hour is not None and hour.get("tcc") is not None:
            return cast("float", hour["tcc"])
    return None


def _valid_data(coord: Any) -> Any:
    """Daten eines Coordinators, solange sein letzter Abruf gültig war, sonst None.

    Nach einem Fehler (auch nach Ablauf des Last-known-good-Caches) behält
    coordinator.data den alten Wert; nur last_update_success zeigt, dass er
    nicht mehr gilt.
    """
    if coord is None or not coord.last_update_success:
        return None
    return coord.data


def _with_freezing_rain(condition: str | None, entry: dict[str, Any]) -> str | None:
    """Gefrierender Regen (Nowcast-pt 3) als snowy-rainy, wie in der TAWES-Condition.

    In rain_acc zählt er als Regen (er fällt flüssig); Home Assistant hat keine
    eigene Bedingung dafür, snowy-rainy kommt der Glättegefahr am nächsten.
    Nur Nowcast-Einträge tragen pt.
    """
    if entry.get("pt") == NOWCAST_PT_FREEZING_RAIN and (entry.get("rain_acc") or 0.0) > 0.1:
        return "snowy-rainy"
    return condition


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Eine Wetterentität pro gewähltem Modell registrieren."""
    coordinators = hass.data[DOMAIN][entry.entry_id]
    entry_id = entry.entry_id
    location_name = (
        entry.options.get(CONF_NAME)
        or entry.data.get(CONF_NAME)
        or entry.title
    )
    lon: float = (
        entry.options[CONF_LONGITUDE]
        if CONF_LONGITUDE in entry.options
        else entry.data.get(CONF_LONGITUDE, 14.0)
    )
    lat: float = (
        entry.options[CONF_LATITUDE]
        if CONF_LATITUDE in entry.options
        else entry.data.get(CONF_LATITUDE, 47.5)
    )

    # Options haben Vorrang (OptionsFlow), dann Data, dann Rückwärtskompatibilität
    # Explizite Schlüsselprüfung, damit eine leere Liste (0 Modelle) nicht übergangen wird
    if CONF_FORECAST_MODELS in entry.options:
        models: list[str] = entry.options[CONF_FORECAST_MODELS]
    elif CONF_FORECAST_MODELS in entry.data:
        models = entry.data[CONF_FORECAST_MODELS]
    else:
        models = [entry.data.get(CONF_FORECAST_MODEL, DEFAULT_FORECAST_MODEL)]

    current_coordinator: GeoSphereCurrentCoordinator | None = coordinators.get(DATA_CURRENT)
    location_coordinator: GeoSphereLocationCurrentCoordinator | None = coordinators.get(
        DATA_LOCATION_CURRENT
    )
    open_meteo_coordinator: GeoSphereOpenMeteoDailyCoordinator | None = coordinators.get(DATA_OPEN_METEO_DAILY)

    all_forecast_coordinators: dict[str, GeoSphereForecastCoordinator] = coordinators[DATA_FORECASTS]

    open_meteo_forecast_days: int = int(
        entry.options.get(
            CONF_OPEN_METEO_FORECAST_DAYS,
            entry.data.get(CONF_OPEN_METEO_FORECAST_DAYS, OPEN_METEO_FORECAST_DAYS_DEFAULT),
        )
    )
    alignment_enabled = bool(
        entry.options.get(
            CONF_FORECAST_ALIGNMENT, entry.data.get(CONF_FORECAST_ALIGNMENT, False)
        )
    )
    reference_sensor: str | None = (
        entry.options.get(CONF_REFERENCE_SENSOR, entry.data.get(CONF_REFERENCE_SENSOR))
        or None
    )

    entities = [
        GeoSphereWeatherEntity(
            current_coordinator=current_coordinator,
            forecast_coordinator=all_forecast_coordinators[model],
            entry_id=entry_id,
            model=model,
            location_name=location_name,
            lon=lon,
            lat=lat,
            all_forecast_coordinators=all_forecast_coordinators,
            open_meteo_coordinator=open_meteo_coordinator,
            open_meteo_forecast_days=open_meteo_forecast_days,
            alignment_enabled=alignment_enabled,
            reference_sensor=reference_sensor,
            location_coordinator=location_coordinator,
        )
        for model in models
    ]
    # Für die Diagnose (Referenz und Versatz der Angleichung, #92)
    coordinators["_weather_entities"] = entities

    # Aktive unique_ids für spätere Cleanup-Logik registrieren
    coordinators.setdefault("_active_unique_ids", set()).update(
        e.unique_id for e in entities
    )

    async_add_entities(entities)


class GeoSphereWeatherEntity(
    CoordinatorEntity[GeoSphereForecastCoordinator], WeatherEntity
):
    """Wetter-Entität mit Conditions und stündlicher/täglicher Vorhersage.

    Der Forecast-Koordinator ist immer verfügbar (primär).
    Der Current-Koordinator (TAWES-Station) ist optional — ohne ihn kommen
    die aktuellen Werte aus der INCA-Analyse am Standort (#128), soweit
    vorhanden, sonst wie die Condition aus dem laufenden Vorhersageschritt.
    """

    _attr_has_entity_name = True
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_native_pressure_unit = UnitOfPressure.HPA
    _attr_native_wind_speed_unit = UnitOfSpeed.METERS_PER_SECOND
    _attr_native_precipitation_unit = UnitOfLength.MILLIMETERS

    def __init__(
        self,
        current_coordinator: GeoSphereCurrentCoordinator | None,
        forecast_coordinator: GeoSphereForecastCoordinator,
        entry_id: str,
        model: str,
        location_name: str,
        lon: float = 14.0,
        all_forecast_coordinators: dict[str, GeoSphereForecastCoordinator] | None = None,
        open_meteo_coordinator: GeoSphereOpenMeteoDailyCoordinator | None = None,
        open_meteo_forecast_days: int = OPEN_METEO_FORECAST_DAYS_DEFAULT,
        lat: float = 47.5,
        alignment_enabled: bool = False,
        reference_sensor: str | None = None,
        location_coordinator: GeoSphereLocationCurrentCoordinator | None = None,
    ) -> None:
        super().__init__(forecast_coordinator)
        # Experimentelle Angleichung der Temperaturvorhersage (#92)
        self._alignment_enabled = alignment_enabled
        self._reference_sensor = reference_sensor if alignment_enabled else None
        self._last_alignment_push: datetime | None = None
        self._cancel_alignment_push: Any = None
        self._last_tawes_alignment: Alignment | None = None
        self._last_tawes_station_forecast: list[dict[str, Any]] | None = None
        self._current_coordinator = current_coordinator
        self._location_coordinator = location_coordinator
        self._open_meteo_coordinator = open_meteo_coordinator
        self._open_meteo_forecast_days = open_meteo_forecast_days
        self._model = model
        self._lon = lon
        self._lat = lat
        # Nowcast-Schritte sind nur 15 min lang — dort gilt der Zeitstempel selbst.
        self._row_midpoint = (
            timedelta(0) if "nowcast" in model else _HOURLY_ROW_MIDPOINT
        )
        # All active forecast coordinators keyed by model name.
        # Used by Nowcast entities to resolve cloud cover (tcc) from NWP or Ensemble data.
        self._all_forecast_coordinators: dict[str, GeoSphereForecastCoordinator] = (
            all_forecast_coordinators or {}
        )
        self._attr_unique_id = f"geosphere_plus_{entry_id}_{model}"

        self._attr_name = FORECAST_MODEL_LABELS.get(model, model)

        # Nowcast liefert nur kurzfristige Stundendaten — kein Daily-Forecast.
        if "nowcast" in model:
            self._attr_supported_features = WeatherEntityFeature.FORECAST_HOURLY
        else:
            self._attr_supported_features = (
                WeatherEntityFeature.FORECAST_HOURLY | WeatherEntityFeature.FORECAST_DAILY
            )

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            name=location_name,
            manufacturer="GeoSphere Austria",
            model="DataHub API v1",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url="https://dataset.api.hub.geosphere.at/v1",
        )

    @property
    def attribution(self) -> str | None:
        if _valid_data(self._open_meteo_coordinator):
            return f"{ATTRIBUTION}. {OPEN_METEO_ATTRIBUTION}"
        return ATTRIBUTION

    # ------------------------------------------------------------------
    # Koordinator-Daten
    # ------------------------------------------------------------------

    @property
    def _current(self) -> dict[str, Any]:
        """Messwerte der TAWES-Station. Nur sie bestimmen Condition und Angleichung."""
        return cast("dict[str, Any]", _valid_data(self._current_coordinator) or {})

    @property
    def _location_current(self) -> dict[str, Any]:
        """INCA-Istwerte am Standort, nur ohne konfigurierte Station (#128).

        Für eine ausgefallene Station springt INCA bewusst nicht ein.
        """
        if self._current_coordinator is not None:
            return {}
        return cast("dict[str, Any]", _valid_data(self._location_coordinator) or {})

    @property
    def _observed(self) -> dict[str, Any]:
        """Datensatz für die aktuellen Werte: Station oder INCA-Analyse.

        Nicht für die Condition: Der Stationspfad braucht RR und SO, die INCA
        nicht liefert.
        """
        return self._current or self._location_current

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Quelle der aktuellen Werte, bei INCA mit der Zeit der Analyse.

        Felder, die der Datensatz nicht hat, kommen trotzdem aus dem Modell.
        """
        if self._current:
            return {"current_source": "tawes"}
        if self._location_current and self._location_coordinator is not None:
            attributes = {"current_source": "inca"}
            analysis_time = self._location_coordinator.analysis_time
            if analysis_time is not None:
                attributes["current_analysis_time"] = analysis_time.isoformat()
            return attributes
        return {"current_source": "model"}

    @property
    def _open_meteo_data(self) -> list[dict[str, Any]]:
        return cast("list[dict[str, Any]]", _valid_data(self._open_meteo_coordinator) or [])

    @property
    def _forecast_raw(self) -> list[dict[str, Any]]:
        return cast("list[dict[str, Any]]", _valid_data(self.coordinator) or [])

    @property
    def _running_forecast_entry(self) -> dict[str, Any] | None:
        """Laufender Vorhersageschritt; fehlt er, springt kein Nachbarschritt ein."""
        return _running_step(
            self._forecast_raw,
            datetime.now(timezone.utc),
            nowcast="nowcast" in self._model,
        )

    # ------------------------------------------------------------------
    # Aktuelle Werte – aus TAWES, ohne konfigurierte Station aus der
    # INCA-Analyse (_observed); fehlende Felder aus dem laufenden Vorhersageschritt.
    # Kein Forecast-Äquivalent: Taupunkt. Böen und Niederschlag liefert INCA
    # nicht, sie lesen nur die Station.
    # ------------------------------------------------------------------

    @property
    def native_temperature(self) -> float | None:
        v: float | None = self._observed.get("TL")
        if v is not None:
            return v
        entry = self._running_forecast_entry
        return cast("float | None", entry.get("t2m")) if entry else None

    @property
    def native_dew_point(self) -> float | None:
        v: float | None = self._observed.get("TP")
        return v

    @property
    def humidity(self) -> float | None:
        v: float | None = self._observed.get("RF")
        if v is not None:
            return v
        entry = self._running_forecast_entry
        return cast("float | None", entry.get("rh2m")) if entry else None

    @property
    def native_pressure(self) -> float | None:
        v: float | None = self._observed.get("PRED") or self._observed.get("P")
        if v is not None:
            return v
        entry = self._running_forecast_entry
        return cast("float | None", entry.get("pressure")) if entry else None

    @property
    def wind_bearing(self) -> float | None:
        v: float | None = self._observed.get("DD")
        if v is not None:
            return v
        entry = self._running_forecast_entry
        if entry is None:
            return None
        # Nowcast liefert dd direkt; NWP/Ensemble: aus u10m/v10m berechnen
        if entry.get("dd") is not None:
            return float(entry["dd"])
        u10 = entry.get("u10m") or 0.0
        v10 = entry.get("v10m") or 0.0
        if u10 or v10:
            return wind_direction_from_uv(u10, v10)
        return None

    @property
    def native_wind_speed(self) -> float | None:
        v: float | None = self._observed.get("FF")
        if v is not None:
            return v
        entry = self._running_forecast_entry
        if entry is None:
            return None
        # Nowcast liefert ff direkt; NWP/Ensemble: aus u10m/v10m berechnen
        if entry.get("ff") is not None:
            return float(entry["ff"])
        u10 = entry.get("u10m") or 0.0
        v10 = entry.get("v10m") or 0.0
        if u10 or v10:
            return wind_speed_from_uv(u10, v10)
        return None

    @property
    def native_wind_gust_speed(self) -> float | None:
        v: float | None = self._current.get("FFX")
        if v is not None:
            return v
        entry = self._running_forecast_entry
        return cast("float | None", entry.get("wind_gust_speed")) if entry else None

    @property
    def native_precipitation(self) -> float | None:
        v: float | None = self._current.get("RR")
        if v is not None:
            return v
        entry = self._running_forecast_entry
        if entry is None:
            return None
        # Nach Normalisierung in api.py liefern alle Modelle rain_acc/snow_acc als mm/Zeitschritt:
        #   - Nowcast: aus rr+pt abgeleitet (_normalize_nowcast_params)
        #   - NWP/Ensemble: rain/sf (bzw. _p50) sind Intervallwerte (_normalize_v2_params)
        rain = entry.get("rain_acc") or 0.0
        snow = entry.get("snow_acc") or 0.0
        if rain == 0.0 and snow == 0.0:
            return None
        return rain + snow

    # ------------------------------------------------------------------
    # Condition – aus TAWES abgeleitet wenn vorhanden, sonst aus Forecast
    # ------------------------------------------------------------------

    @property
    def condition(self) -> str | None:
        if self._current:
            return self._condition_from_tawes()
        return self._condition_from_forecast()

    def _condition_from_tawes(self) -> str | None:
        """
        Ableitung der HA-Wetterbedingung aus TAWES-Messwerten.

        Priorität (höchste zuerst):
          1. Niederschlag (RR ≥ minimaler Schwellenwert); die Art bestimmt
             _precipitation_condition
          2. Nebel (RF sehr hoch)
          3. Bewölkt / Teilweise bewölkt (über Sonnenscheindauer SO; bei zu
             tiefer Sonne oder ohne SO über die Bewölkung der laufenden
             Vorhersagestunde)
          4. Windig
          5. Sonnig / Klare Nacht, aber None bei unbekannter Bewölkung: Das ist
             kein klarer Himmel (#158)
        """
        d = self._current
        rr = d.get("RR") or 0.0
        rf = d.get("RF") or 0.0
        ff = d.get("FF") or 0.0

        if rr >= _RAIN_THRESHOLD_MM:
            return self._precipitation_condition(rr)
        if rf >= _FOG_VISIBILITY_HUM and ff < 2.0:
            return "fog"
        cloud_fraction = self._sunshine_cloud_fraction()
        if cloud_fraction is None:
            cloud_fraction = self._forecast_cloud_fraction_now()
        if cloud_fraction is not None:
            if cloud_fraction >= _CLOUD_FULL:
                if ff >= WIND_STRONG_MS:
                    return "windy-variant"
                return "cloudy"
            if cloud_fraction >= 0.5:
                return "partlycloudy"
        if ff >= WIND_STRONG_MS:
            return "windy"
        if cloud_fraction is None:
            return None
        is_day = self._is_daytime()
        if is_day:
            return "sunny"
        return "clear-night"

    def _precipitation_condition(self, rr: float) -> str:
        """Art des Niederschlags, den die Station gerade misst.

        Gewitter sieht keine Messung; es kommt aus dem NWP-Symbol sy der
        laufenden Stunde. Gefrierenden Regen erkennt die Bodenmessung ebenso
        wenig (er braucht eine warme Schicht in der Höhe); er kommt aus dem
        Nowcast-Typ pt 3 und wird zu snowy-rainy, der nächsten HA-Bedingung.
        Sonst entscheidet die Feuchttemperatur aus TL, TP (oder RF) und P der
        Station; ohne sie gilt Regen.
        """
        if self._nwp_sy_now() in THUNDER_SY:
            return "lightning-rainy"
        if self._nowcast_pt_now() == NOWCAST_PT_FREEZING_RAIN:
            return "snowy-rainy"
        d = self._current
        phase = phase_from_wet_bulb(
            wet_bulb_temperature(d.get("TL"), d.get("TP"), d.get("RF"), d.get("P"))
        )
        if phase == "snow":
            return "snowy"
        if phase == "sleet":
            return "snowy-rainy"
        if rr >= _HEAVY_RAIN_MM:
            return "pouring"
        return "rainy"

    def _model_data(self, family: str) -> list[dict[str, Any]]:
        """Daten des ersten konfigurierten Modells einer Familie (nwp/ensemble/nowcast)."""
        if family in self._model:
            return self._forecast_raw
        for name, coord in self._all_forecast_coordinators.items():
            data = _valid_data(coord)
            if family in name and data:
                return cast("list[dict[str, Any]]", data)
        return []

    def _cloud_cover_series(self) -> list[list[dict[str, Any]]]:
        """Stundenreihen für _cloud_cover_at; ohne gültige Daten ist eine Reihe leer."""
        return [self._model_data(family) for family in _CLOUD_COVER_MODELS]

    def _nowcast_pt_now(self) -> int | None:
        """pt-Code des Nowcast-Schritts, der jetzt am nächsten liegt (max. 15 min).

        Bewusst nicht der laufende Schritt: Der Code bestimmt die Art von Regen,
        den die Station in den 10 Minuten davor gemessen hat.
        """
        now = datetime.now(timezone.utc)
        best: tuple[timedelta, Any] | None = None
        for entry in self._model_data("nowcast"):
            dt = _parse_dt(entry.get("datetime"))
            if dt is None:
                continue
            gap = abs(dt - now)
            if gap <= _NOWCAST_STEP and (best is None or gap < best[0]):
                best = (gap, entry.get("pt"))
        if best is None or best[1] is None:
            return None
        try:
            return int(best[1])
        except (TypeError, ValueError):
            return None

    def _nwp_sy_now(self) -> int | None:
        """sy-Code der laufenden NWP-Stunde (Eintrag beschreibt die Stunde ab Zeitstempel)."""
        entry = _running_step(
            self._model_data("nwp"), datetime.now(timezone.utc), nowcast=False
        )
        return coerce_sy(entry.get("sy")) if entry else None

    def _condition_from_forecast(self) -> str | None:
        """Aktuellen Zustand aus dem laufenden Vorhersageschritt ableiten.

        None ohne laufenden Schritt und, wenn es trocken und schwach windig ist,
        ohne bekannte Bewölkung (Nowcast ohne NWP und Ensemble).
        """
        entry = self._running_forecast_entry
        if entry is None:
            return None
        wind_speed = wind_speed_from_uv(entry.get("u10m") or 0.0, entry.get("v10m") or 0.0)
        # sy (symbol code) is only available in NWP model output; Ensemble and
        # Nowcast do not provide it, so we only pass it for NWP entries.
        sy = entry.get("sy") if "nwp" in self._model else None
        condition = nwp_to_condition(
            self._forecast_cloud_fraction_now(),
            entry.get("rain_acc") or 0.0,
            entry.get("snow_acc") or 0.0,
            wind_speed,
            self._is_daytime(),
            sy,
        )
        return _with_freezing_rain(condition, entry)

    def _sunshine_is_measurable(self) -> bool:
        """True, wenn die Sonne hoch genug steht, dass SO Bewölkung anzeigt."""
        now = datetime.now(timezone.utc)
        elevation = solar_elevation(Observer(self._lat, self._lon), now)
        return bool(elevation >= _SUNSHINE_MIN_ELEVATION_DEG)

    def _sunshine_cloud_fraction(self) -> float | None:
        """Bewölkungsanteil (0–1) aus der TAWES-Sonnenscheindauer, sonst None.

        None auch bei zu tiefer Sonne: Dann ist SO bei jedem Himmel 0 und
        ergäbe volle Bewölkung.
        """
        so = self._current.get("SO")
        if so is None or not self._sunshine_is_measurable():
            return None
        return 1.0 - min(float(so) / _SUN_SECONDS_MAX, 1.0)

    def _forecast_cloud_fraction_now(self) -> float | None:
        """Bewölkungsanteil (0–1) der laufenden Vorhersagestunde, sonst None.

        Der Nowcast liefert keine Bewölkung; für ihn gilt die laufende Stunde aus
        NWP, sonst aus Ensemble.
        """
        if "nowcast" in self._model:
            return _cloud_cover_at(self._cloud_cover_series(), datetime.now(timezone.utc))
        entry = self._running_forecast_entry
        return cast("float | None", entry.get("tcc")) if entry else None

    def _is_daytime(self) -> bool:
        """Tag/Nacht aus sun.sun-Entity ableiten; Fallback auf berechneten Sonnenstand."""
        hass = getattr(self, "hass", None)
        if hass is not None:
            sun_state = hass.states.get("sun.sun")
            if sun_state is not None:
                return bool(sun_state.state == "above_horizon")
        return self._is_dt_daytime(datetime.now(timezone.utc))

    # ------------------------------------------------------------------
    # Stündliche Vorhersage
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Angleichung der Temperaturvorhersage an eine Messung (experimentell, #92)
    # ------------------------------------------------------------------

    def _aligned_forecast(self) -> list[dict[str, Any]]:
        """Vorhersagepunkte mit angeglichenem t2m (ohne Angleichung unverändert)."""
        raw = self._forecast_raw
        if not getattr(self, "_alignment_enabled", False):
            return raw
        return apply_alignment(raw, self.current_alignment(), ALIGNMENT_TAU_HOURS)

    def current_alignment(self) -> Alignment | None:
        """Referenz wählen: eigener Sensor, sonst TAWES-Station, sonst keine."""
        if not getattr(self, "_alignment_enabled", False):
            return None
        return self._sensor_alignment() or self._tawes_alignment()

    def _sensor_reading(self) -> tuple[float, datetime] | None:
        """Gültiger Wert des eigenen Außensensors in °C samt Messzeitpunkt."""
        if not self._reference_sensor or getattr(self, "hass", None) is None:
            return None
        state = self.hass.states.get(self._reference_sensor)
        if state is None or state.state in ("unknown", "unavailable", None, ""):
            return None
        try:
            value = float(state.state)
        except (TypeError, ValueError):
            return None
        unit = state.attributes.get("unit_of_measurement")
        if unit == "°F":
            value = (value - 32.0) * 5.0 / 9.0
        elif unit == "K":
            value -= 273.15
        elif unit not in (None, "°C"):
            return None
        if not math.isfinite(value) or not (
            ALIGNMENT_SENSOR_MIN <= value <= ALIGNMENT_SENSOR_MAX
        ):
            return None
        # last_reported zählt auch Meldungen ohne Wertänderung. Viele Sensoren
        # melden aber nur bei Änderung: Bei gleichbleibender Temperatur (Nebel,
        # Inversion) bleibt der Stand lange alt und gilt trotzdem. Das
        # Höchstalter fängt nur ausgefallene Sensoren ab, die nicht
        # „unavailable" werden.
        reported = parse_time(
            getattr(state, "last_reported", None) or getattr(state, "last_updated", None)
        )
        if reported is None:
            return None
        now = datetime.now(timezone.utc)
        if now - reported > timedelta(minutes=ALIGNMENT_SENSOR_MAX_AGE):
            return None
        # Der Zustand ist der aktuell gültige Wert, also gegen das Modell von
        # jetzt vergleichen, nicht gegen das vom Zeitpunkt der letzten Meldung.
        return value, now

    def _sensor_alignment(self) -> Alignment | None:
        """Eigener Sensor: Versatz am konfigurierten Standort."""
        reading = self._sensor_reading()
        if reading is None:
            return None
        value, reported = reading
        return compute_alignment(
            value,
            reported,
            temperature_series(hours_from(self._forecast_raw, self.coordinator.running_hour)),
            "sensor",
            ALIGNMENT_MAX_OFFSET,
            timedelta(minutes=ALIGNMENT_EDGE_TOLERANCE),
        )

    def _tawes_alignment(self) -> Alignment | None:
        """TAWES: Versatz am Stationspunkt, angewendet auf den Standort.

        Fehlt in einem einzelnen Zyklus der Messwert, gilt der letzte Versatz
        noch ALIGNMENT_TAWES_HOLD Minuten ab seinem Messzeitpunkt, damit die
        Vorhersage nicht für 10 min auf das rohe Modell zurückspringt. Ohne
        gültige TAWES-Daten (_valid_data), ohne gültige Stationsreihe oder nach
        einem Austausch der Stationsreihe gilt er nicht.
        """
        station_forecast: list[dict[str, Any]] | None = getattr(
            self.coordinator, "station_forecast", None
        )
        if _valid_data(self._current_coordinator) is None or not station_forecast:
            self._last_tawes_alignment = None
            self._last_tawes_station_forecast = None
            return None
        alignment = self._compute_tawes_alignment(station_forecast)
        if alignment is not None:
            self._last_tawes_alignment = alignment
            self._last_tawes_station_forecast = station_forecast
            return alignment
        held: Alignment | None = getattr(self, "_last_tawes_alignment", None)
        held_series: list[dict[str, Any]] | None = getattr(
            self, "_last_tawes_station_forecast", None
        )
        if (
            held is not None
            and held_series is station_forecast
            and datetime.now(timezone.utc) - held.reference_time
            <= timedelta(minutes=ALIGNMENT_TAWES_HOLD)
        ):
            return held
        self._last_tawes_alignment = None
        self._last_tawes_station_forecast = None
        return None

    def _compute_tawes_alignment(
        self, station_forecast: list[dict[str, Any]]
    ) -> Alignment | None:
        current = self._current
        tl = current.get("TL")
        measured_at = parse_time(current.get("_time"))
        if not isinstance(tl, (int, float)) or measured_at is None:
            return None
        station_series = temperature_series(station_forecast)
        return compute_alignment(
            float(tl),
            measured_at,
            station_series,
            "tawes",
            ALIGNMENT_MAX_OFFSET,
            timedelta(minutes=ALIGNMENT_EDGE_TOLERANCE),
        )

    def alignment_diagnostics(self) -> dict[str, Any]:
        """Zustand der Angleichung für die Diagnose."""
        alignment = self.current_alignment()
        result: dict[str, Any] = {
            "enabled": self._alignment_enabled,
            "reference_sensor_configured": bool(self._reference_sensor),
            "source": alignment.source if alignment else None,
        }
        if alignment is not None:
            result.update(
                offset=round(alignment.offset, 2),
                measured=round(alignment.measured, 2),
                model=round(alignment.model, 2),
                reference_time=alignment.reference_time.isoformat(),
                tau_hours=ALIGNMENT_TAU_HOURS,
            )
        return result

    @callback
    def _handle_reference_sensor_change(self, event: Event[Any]) -> None:
        """Eigener Sensor hat sich geändert: Abonnenten höchstens alle 10 min neu beliefern."""
        if self._cancel_alignment_push is not None:
            return  # nachlaufende Aktualisierung ist schon geplant
        now = datetime.now(timezone.utc)
        interval = timedelta(minutes=ALIGNMENT_PUSH_INTERVAL)
        if self._last_alignment_push is None or now - self._last_alignment_push >= interval:
            self._last_alignment_push = now
            self._push_forecast_listeners()
            return
        delay = (self._last_alignment_push + interval - now).total_seconds()

        @callback
        def _delayed_push(_now: Any) -> None:
            self._cancel_alignment_push = None
            self._last_alignment_push = datetime.now(timezone.utc)
            self._push_forecast_listeners()

        self._cancel_alignment_push = async_call_later(self.hass, delay, _delayed_push)

    def _cancel_pending_alignment_push(self) -> None:
        if self._cancel_alignment_push is not None:
            self._cancel_alignment_push()
            self._cancel_alignment_push = None

    async def async_forecast_hourly(self) -> list[Forecast] | None:
        """Stündliche Vorhersage aus NWP-Daten."""
        if not self.coordinator.last_update_success:
            return None
        return self._build_hourly_forecasts()

    def _build_hourly_forecasts(self) -> list[Forecast]:
        forecasts: list[Forecast] = []
        now = datetime.now(timezone.utc)
        is_nowcast = "nowcast" in self._model

        # Nowcast tcc-Kontext einmal pro Build vorbereiten (vermeidet, dass
        # jeder Forecast-Eintrag erneut über alle Forecast-Koordinatoren iteriert).
        nowcast_tcc_ctx = self._prepare_nowcast_tcc_context() if is_nowcast else None

        for entry in self._aligned_forecast():
            ts_str = entry.get("datetime")
            if not ts_str:
                continue

            try:
                dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
            except ValueError:
                _LOGGER.debug("Ungültiger Zeitstempel: %s", ts_str)
                continue

            # Beendete Schritte sind keine Vorhersage. Für einen Nowcast-Schritt
            # der letzten Stunde fehlte auch die Bewölkung: Die API liefert NWP
            # erst ab der laufenden Stunde.
            if _step_span(dt, nowcast=is_nowcast)[1] <= now:
                continue

            t2m = entry.get("t2m")
            rain = entry.get("rain_acc") or 0.0
            snow = entry.get("snow_acc") or 0.0
            rh = entry.get("rh2m")
            u10 = entry.get("u10m") or 0.0
            v10 = entry.get("v10m") or 0.0
            # Alle Modelle liefern die Böe skalar (NWP/Ensemble: 10fg, Nowcast: fx)
            wind_gust: float | None = entry.get("wind_gust_speed")
            tcc = entry.get("tcc")
            # Nowcast never provides tcc; resolve from model/TAWES blend when available.
            if tcc is None and nowcast_tcc_ctx is not None:
                tcc = self._resolve_tcc_with_context(dt, nowcast_tcc_ctx, now)
            wind_speed = wind_speed_from_uv(u10, v10)
            wind_bearing = wind_direction_from_uv(u10, v10)

            is_day = self._is_dt_daytime(dt + self._row_midpoint)
            # sy (symbol code) is only present in NWP model output.
            sy = entry.get("sy") if "nwp" in self._model else None
            cond = _with_freezing_rain(
                nwp_to_condition(tcc, rain, snow, wind_speed, is_day, sy), entry
            )

            forecast_entry = Forecast(
                datetime=dt.isoformat(),
                condition=cond,
                native_temperature=t2m,
                native_precipitation=rain + snow,
                humidity=rh,
                native_wind_speed=wind_speed,
                wind_bearing=wind_bearing,
                native_wind_gust_speed=wind_gust,
                native_pressure=entry.get("pressure"),
                cloud_coverage=round(tcc * 100) if tcc is not None else None,
                is_daytime=is_day,
            )
            # Forecast ist ein TypedDict — HA preserved zusätzliche Keys beim
            # Übergeben an den Frontend-Service (verifiziert mit HA 2024.4+).
            # `type: ignore` ist nötig weil das TypedDict diese Keys nicht
            # deklariert; sollte HA das Verhalten je ändern, ist hier der
            # zentrale Ort für eine Anpassung (z.B. via extra_state_attributes).
            grad = entry.get("grad")
            if grad is not None:
                forecast_entry["solar_irradiance"] = round(grad, 1)  # type: ignore[typeddict-unknown-key]
            # Schneefallgrenze (m) — hochrelevant für österreichisches Bergland
            snowlmt = entry.get("snowlmt")
            if snowlmt is not None:
                forecast_entry["snow_altitude"] = round(snowlmt)  # type: ignore[typeddict-unknown-key]
            # CAPE (m²/s²) — quantitatives Gewitterpotenzial
            cape = entry.get("cape")
            if cape is not None:
                forecast_entry["cape"] = round(cape)  # type: ignore[typeddict-unknown-key]
            forecasts.append(forecast_entry)

        return forecasts[:48]

    # ------------------------------------------------------------------
    # Tägliche Vorhersage
    # ------------------------------------------------------------------

    async def async_forecast_daily(self) -> list[Forecast] | None:
        """Tägliche Zusammenfassung aus den Stunden von NWP oder Ensemble."""
        if not self.coordinator.last_update_success:
            return None
        return self._build_daily_forecasts()

    def _build_daily_forecasts(self) -> list[Forecast]:
        """Ganze GeoSphere-Tage ab heute; mit Open-Meteo füllt es die übrigen Tage."""
        now = datetime.now(timezone.utc)
        gs_days = {
            summary.day: self._daily_forecast(summary)
            for summary in summarize_days(
                # Das Wettersymbol (sy) liefert nur NWP.
                self._aligned_forecast(), now, self._lon, symbols="nwp" in self._model
            )
        }

        om_data = self._open_meteo_data
        om_days: dict[date, dict[str, Any]] = {}
        for om_entry in om_data or []:
            try:
                om_day = datetime.fromisoformat(om_entry.get("datetime", "")).date()
            except (ValueError, TypeError):
                continue
            om_days[om_day] = om_entry

        # Je Tag zuerst GeoSphere, sonst Open-Meteo. Fehlt ein Tag in beiden Quellen,
        # endet die Vorhersage davor statt mit einer Lücke.
        today = local_day(now)
        result: list[Forecast] = []
        for offset in range(self._open_meteo_forecast_days if om_data else 7):
            day = today + timedelta(days=offset)
            day_entry = gs_days.get(day) or om_days.get(day)
            if day_entry is not None:
                result.append(day_entry)  # type: ignore[arg-type]
            elif result:
                break
        return result

    @staticmethod
    def _daily_forecast(summary: DaySummary) -> Forecast:
        """Tageswerte als Forecast-Eintrag.

        datetime trägt das Datum des Ortstags mit 0 Uhr UTC, wie bei Open-Meteo.
        Die lokale Mitternacht läge in UTC am Vortag, und wer nur das Datum
        abliest, bekäme den falschen Tag.
        """
        day = summary.day
        entry = Forecast(
            datetime=datetime(day.year, day.month, day.day, tzinfo=timezone.utc).isoformat(),
            condition=summary.condition,
            native_temperature=summary.temperature_max,
            native_templow=summary.temperature_min,
            native_precipitation=summary.precipitation,
            humidity=summary.humidity,
            native_wind_speed=summary.wind_speed,
            native_wind_gust_speed=summary.wind_gust_speed,
            native_pressure=summary.pressure,
            cloud_coverage=(
                round(summary.cloud_cover * 100) if summary.cloud_cover is not None else None
            ),
            is_daytime=True,
        )
        if summary.snow_altitude is not None:
            entry["snow_altitude"] = round(summary.snow_altitude)  # type: ignore[typeddict-unknown-key]
        if summary.cape is not None:
            entry["cape"] = round(summary.cape)  # type: ignore[typeddict-unknown-key]
        return entry

    # ------------------------------------------------------------------
    # Nowcast tcc resolution
    # ------------------------------------------------------------------

    def _prepare_nowcast_tcc_context(
        self,
    ) -> tuple[list[list[dict[str, Any]]], float | None]:
        """Vorberechnung für Nowcast-tcc-Auflösung — einmal pro Forecast-Build.

        Cacht die Modellreihen und den TAWES-tcc-Proxy, damit nicht jeder
        Forecast-Eintrag erneut über alle Forecast-Koordinatoren iteriert.

        Liefert: (series, tcc_tawes)
        """
        # TAWES-tcc-Proxy aus aktueller Sonnenscheindauer (konstant pro Build)
        return self._cloud_cover_series(), self._sunshine_cloud_fraction()

    def _resolve_tcc_with_context(
        self,
        dt: datetime,
        context: tuple[list[list[dict[str, Any]]], float | None],
        now: datetime,
    ) -> float | None:
        """Cloud-cover fraction (0–1) for the Nowcast entry stamped dt.

        Nowcast provides no tcc (cloud cover) parameter. The context from
        _prepare_nowcast_tcc_context carries the external sources. The model
        value is the tcc of the hour the entry lies in, from NWP or else from
        Ensemble (#158). The entry covers the 15 minutes up to dt, so 11:00
        belongs to hour 10. Sources are used with the following priority:

        1. Model + TAWES both available
           → time-weighted blend: at t=now 100 % TAWES ground-truth,
             fading linearly to 100 % model over the 3-hour Nowcast horizon.
             This gives a smooth transition that honours the current sky
             state while following the model's cloud trend.

        2. Model only (no TAWES station, or its sunshine duration says nothing)
           → model tcc used as-is.

        3. TAWES only (neither NWP nor Ensemble knows the hour)
           → constant proxy derived from TAWES sunshine duration SO:
             tcc_proxy = 1 − SO / 600.  Kept constant because we have
             no directional information.

        4. Neither available
           → None: a dry, calm entry then has no condition (#155).
        """
        series, tcc_tawes = context
        _NOWCAST_HORIZON_S = 3 * 3600  # 3 hours in seconds

        tcc_model = _cloud_cover_at(series, dt - _NOWCAST_STEP)

        if tcc_model is not None and tcc_tawes is not None:
            elapsed = max((dt - now).total_seconds(), 0.0)
            w_model = min(elapsed / _NOWCAST_HORIZON_S, 1.0)
            return (1.0 - w_model) * tcc_tawes + w_model * tcc_model

        return tcc_model if tcc_model is not None else tcc_tawes

    # ------------------------------------------------------------------
    # Hilfsmethoden
    # ------------------------------------------------------------------

    def _is_dt_daytime(self, dt: datetime) -> bool:
        """True, wenn die Sonne zum Zeitpunkt dt am Standort über dem Horizont steht."""
        return bool(solar_elevation(Observer(self._lat, self._lon), dt) > 0.0)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        is_nowcast = "nowcast" in self._model
        if self._current_coordinator is not None:
            # Der TAWES-tcc-Proxy fließt in die Nowcast-Stundenkacheln ein; für
            # NWP/Ensemble ändert TAWES nur den aktuellen Zustand.
            # Mit Angleichung verschiebt jede neue Messung die Vorhersage.
            tawes_cb = (
                self._handle_secondary_update
                if is_nowcast or self._alignment_enabled
                else self.async_write_ha_state
            )
            self.async_on_remove(
                self._current_coordinator.async_add_listener(tawes_cb)
            )
        elif self._location_coordinator is not None:
            # INCA ändert nur die aktuellen Werte, nie die Vorhersage.
            self.async_on_remove(
                self._location_coordinator.async_add_listener(self.async_write_ha_state)
            )
        for name, coord in self._all_forecast_coordinators.items():
            if coord is self.coordinator:
                continue
            if is_nowcast and any(family in name for family in _CLOUD_COVER_MODELS):
                # Die Bewölkung aus NWP oder Ensemble fließt in die
                # Nowcast-Stundenkacheln und die aktuelle Bedingung ein — auch
                # ohne konfigurierte Station.
                self.async_on_remove(
                    coord.async_add_listener(self._handle_secondary_update)
                )
            elif self._current_coordinator is not None and (
                "nwp" in name or "nowcast" in name
            ):
                # NWP (Gewitter-sy) und Nowcast (pt 3) fließen in die
                # Stations-Condition ein; auf fremde Modell-Koordinatoren
                # hören vermeidet Zeitversatz.
                self.async_on_remove(
                    coord.async_add_listener(self.async_write_ha_state)
                )
        if self._open_meteo_coordinator is not None:
            self.async_on_remove(
                self._open_meteo_coordinator.async_add_listener(
                    self._handle_secondary_update
                )
            )
        if self._reference_sensor:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass,
                    [self._reference_sensor],
                    self._handle_reference_sensor_change,
                )
            )
            self.async_on_remove(self._cancel_pending_alignment_push)
        # In UTC, weil die Zeitschritte auf dem UTC-Raster liegen.
        self.async_on_remove(
            async_track_utc_time_change(
                self.hass,
                self._handle_step_boundary,
                minute=[0, 15, 30, 45] if is_nowcast else 0,
                second=0,
            )
        )

    @callback
    def _handle_step_boundary(self, _now: datetime) -> None:
        """Ein neuer Zeitschritt beginnt: ohne Abruf neu berechnen (#155).

        Auch die Vorhersage, denn sie lässt den beendeten Schritt weg.
        """
        self._handle_secondary_update()

    # HA liefert Vorhersagen an abonnierte Karten (weather/subscribe_forecast)
    # nur über async_update_listeners aus — ein reines State-Update reicht nicht.

    @callback
    def _handle_coordinator_update(self) -> None:
        super()._handle_coordinator_update()
        self._push_forecast_listeners()

    @callback
    def _handle_secondary_update(self) -> None:
        """Update einer Nebenquelle: State und Forecast-Abonnenten.

        TAWES, Open-Meteo und beim Nowcast NWP und Ensemble (Bewölkung).
        """
        self.async_write_ha_state()
        self._push_forecast_listeners()

    def _push_forecast_listeners(self) -> None:
        self.hass.async_create_task(self.async_update_listeners(None))
