"""Config Flow für GeoSphere Austria Plus."""
from __future__ import annotations

import asyncio
import logging
import math
from datetime import datetime, timezone
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from . import _async_update_listener
from .api import (
    GeoSphereApi,
    GeoSphereApiError,
    GeoSphereOutOfDomainError,
    describe_error,
)
from .const import (
    DEFAULT_ENABLE_RAIN_NOWCAST,
    DOMAIN,
    CONF_NAME,
    CONF_STATION_ID,
    CONF_FORECAST_MODELS,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_ENABLE_WARNINGS,
    CONF_ENABLE_AIR_QUALITY,
    CONF_ENABLE_OPEN_METEO,
    CONF_ENABLE_LOCATION_CURRENT,
    CONF_ENABLE_PRECIPITATION_LOCATION,
    CONF_ENABLE_RAIN_NOWCAST,
    CONF_OPEN_METEO_FORECAST_DAYS,
    CONF_FORECAST_ALIGNMENT,
    CONF_REFERENCE_SENSOR,
    FORECAST_MODELS,
    inca_location_enabled,
    DEFAULT_FORECAST_MODEL,
    FORECAST_MODEL_LABELS,
    OPEN_METEO_FORECAST_DAYS_MIN,
    OPEN_METEO_FORECAST_DAYS_MAX,
    OPEN_METEO_FORECAST_DAYS_DEFAULT,
)

_LOGGER = logging.getLogger(__name__)

_NO_STATION = ""
_INCA_PROBE_TIMEOUT = 5
# Schalter der Quellen aus der INCA-Analyse; alle nutzen dasselbe Gebiet
_INCA_SWITCHES = (CONF_ENABLE_PRECIPITATION_LOCATION, CONF_ENABLE_LOCATION_CURRENT)
_EARTH_RADIUS_KM = 6371.0
_HOME_MATCH_RADIUS_KM = 1.0


def _to_float(value: Any) -> float | None:
    """Wert in endlichen float umwandeln (schließt bool, None, NaN und Inf aus)."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        result = float(value)
        return result if math.isfinite(result) else None
    if isinstance(value, str):
        try:
            result = float(value)
        except ValueError:
            return None
        return result if math.isfinite(result) else None
    return None


def _valid_coords(lat: Any, lon: Any) -> tuple[float, float] | None:
    """Koordinatenpaar prüfen und als `(lat, lon)` liefern, sonst `None`."""
    lat_f = _to_float(lat)
    lon_f = _to_float(lon)
    if lat_f is None or lon_f is None:
        return None
    if not (-90.0 <= lat_f <= 90.0 and -180.0 <= lon_f <= 180.0):
        return None
    return (lat_f, lon_f)


def _distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Großkreisentfernung zwischen zwei Koordinaten in Kilometern (Haversine)."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = (
        math.sin(d_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    )
    return 2.0 * _EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def _reference_elevation(
    hass: HomeAssistant, ref_lat: float, ref_lon: float
) -> float | None:
    """HA-Heimhöhe liefern, wenn Koordinaten am Heimstandort liegen und elevation > 0."""
    elevation = _to_float(getattr(hass.config, "elevation", None))
    if elevation is None or elevation <= 0:
        return None
    ref_coords = _valid_coords(ref_lat, ref_lon)
    home_coords = _valid_coords(
        getattr(hass.config, "latitude", None),
        getattr(hass.config, "longitude", None),
    )
    if ref_coords is None or home_coords is None:
        return None
    if _distance_km(ref_coords[0], ref_coords[1], home_coords[0], home_coords[1]) > _HOME_MATCH_RADIUS_KM:
        return None
    return elevation


def _format_altitude(altitude: float, ref_elevation: float | None) -> str:
    """Stationshöhe und optionale Differenz zur Referenzhöhe formatieren."""
    alt_rounded = round(altitude)
    if ref_elevation is None:
        return f"{alt_rounded} m"
    diff = alt_rounded - round(ref_elevation)
    if diff > 0:
        return f"{alt_rounded} m (+{diff} m)"
    if diff < 0:
        return f"{alt_rounded} m (\u2212{abs(diff)} m)"
    return f"{alt_rounded} m (\u00b10 m)"


def _format_station_label(
    station: dict[str, Any],
    dist_km: float | None,
    ref_elevation: float | None,
) -> str:
    """Dropdown-Label einer Station inkl. Entfernung und Höhe erzeugen."""
    base = f"{station['name']} ({station['id']})"
    details: list[str] = []
    if dist_km is not None:
        details.append("< 1 km" if dist_km < 1.0 else f"{round(dist_km)} km")
    altitude = _to_float(station.get("altitude"))
    if altitude is not None:
        details.append(_format_altitude(altitude, ref_elevation))
    if details:
        return f"{base} \u2013 {', '.join(details)}"
    return base


def _station_options(
    stations: list[dict[str, Any]],
    ref_lat: float | None = None,
    ref_lon: float | None = None,
    ref_elevation: float | None = None,
) -> list[SelectOptionDict]:
    """Stations-Dropdown-Optionen nach Entfernung sortiert inkl. Leer-Eintrag aufbauen."""
    ref_coords = _valid_coords(ref_lat, ref_lon)
    elev = _to_float(ref_elevation)
    entries: list[tuple[float | None, dict[str, Any]]] = []
    for station in stations:
        dist_km: float | None = None
        if ref_coords is not None:
            station_coords = _valid_coords(station.get("lat"), station.get("lon"))
            if station_coords is not None:
                dist_km = _distance_km(
                    ref_coords[0], ref_coords[1], station_coords[0], station_coords[1]
                )
        entries.append((dist_km, station))

    entries.sort(
        key=lambda item: (
            item[0] is None,
            item[0] if item[0] is not None else 0.0,
            item[1]["name"],
            item[1]["id"],
        )
    )
    return [SelectOptionDict(value=_NO_STATION, label="— keine Station —")] + [
        SelectOptionDict(
            value=s["id"],
            label=_format_station_label(s, dist_km, elev),
        )
        for dist_km, s in entries
    ]


def _alignment_schema(enable_alignment: bool, reference_sensor: str | None) -> dict[Any, Any]:
    """Felder der experimentellen Angleichung (#92) für beide Schemas.

    Der Sensor nutzt suggested_value statt default, damit man ihn wieder
    leeren kann (ein Default würde beim Leeren erneut eingesetzt).
    """
    return {
        vol.Optional(CONF_FORECAST_ALIGNMENT, default=enable_alignment): BooleanSelector(),
        vol.Optional(
            CONF_REFERENCE_SENSOR,
            description={"suggested_value": reference_sensor},
        ): EntitySelector(
            EntitySelectorConfig(domain="sensor", device_class="temperature")
        ),
    }


def _parse_alignment_input(user_input: dict[str, Any]) -> dict[str, Any]:
    return {
        CONF_FORECAST_ALIGNMENT: bool(user_input.get(CONF_FORECAST_ALIGNMENT, False)),
        CONF_REFERENCE_SENSOR: user_input.get(CONF_REFERENCE_SENSOR) or None,
    }


def _parse_user_input(user_input: dict[str, Any], default_name: str) -> dict[str, Any]:
    """User-Input in das gespeicherte entry.data-Format normalisieren.

    Wird für Ersteinrichtung, Optionen und Rekonfiguration verwendet.
    """
    name = (user_input.get(CONF_NAME) or "").strip() or default_name
    lat = float(user_input[CONF_LATITUDE])
    lon = float(user_input[CONF_LONGITUDE])
    station_raw = user_input.get(CONF_STATION_ID) or _NO_STATION
    station_id: str | None = station_raw.strip() or None
    raw_models = user_input.get(CONF_FORECAST_MODELS) or []
    models = [m for m in raw_models if m in FORECAST_MODELS]
    data = {
        CONF_NAME: name,
        CONF_LATITUDE: lat,
        CONF_LONGITUDE: lon,
        CONF_STATION_ID: station_id,
        CONF_FORECAST_MODELS: models,
        CONF_ENABLE_WARNINGS: bool(user_input.get(CONF_ENABLE_WARNINGS, True)),
        CONF_ENABLE_AIR_QUALITY: bool(user_input.get(CONF_ENABLE_AIR_QUALITY, True)),
        CONF_ENABLE_OPEN_METEO: bool(user_input.get(CONF_ENABLE_OPEN_METEO, False)),
        CONF_OPEN_METEO_FORECAST_DAYS: int(
            user_input.get(CONF_OPEN_METEO_FORECAST_DAYS, OPEN_METEO_FORECAST_DAYS_DEFAULT)
        ),
        **_parse_alignment_input(user_input),
    }
    # Die Ersteinrichtung fragt die INCA-Schalter nicht ab (die Station wird im
    # selben Formular gewählt). Ohne Schlüssel gilt der stationsabhängige Standardwert.
    # Der Regen-Nowcast fehlt dort ebenso; ohne Schlüssel ist er aus.
    data.update({
        key: bool(user_input[key])
        for key in (*_INCA_SWITCHES, CONF_ENABLE_RAIN_NOWCAST)
        if key in user_input
    })
    return data


def _location_unique_id(lat: float, lon: float) -> str:
    """Kennung eines Standorts, zugleich unique_id des Eintrags."""
    # + 0.0 macht aus -0.0 eine 0.0
    return f"{round(lat, 5) + 0.0}_{round(lon, 5) + 0.0}"


def _entry_location_id(entry: config_entries.ConfigEntry) -> str | None:
    """Kennung des Orts, an dem ein Eintrag wirklich steht (Options vor Data).

    Sie kann von seiner unique_id abweichen: Bis v3.4 blieb diese beim
    Verschieben über die Optionen unverändert.
    """
    coords = _valid_coords(*(
        entry.options.get(key, entry.data.get(key)) for key in (CONF_LATITUDE, CONF_LONGITUDE)
    ))
    return None if coords is None else _location_unique_id(*coords)


def _location_taken(
    hass: HomeAssistant, location_id: str, own_entry_id: str | None = None
) -> bool:
    """Gehört der Ort einem anderen Eintrag, nach unique_id oder nach Koordinaten?"""
    return any(
        location_id in (entry.unique_id, _entry_location_id(entry))
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.entry_id != own_entry_id
    )


def _move_blocked(
    hass: HomeAssistant, entry: config_entries.ConfigEntry, location_id: str
) -> bool:
    """Würde der Eintrag an einen belegten Ort verschoben?

    Zwei Einträge, die schon am selben Ort stehen, bleiben änderbar.
    """
    return location_id != _entry_location_id(entry) and _location_taken(
        hass, location_id, entry.entry_id
    )


def _new_unique_id(
    hass: HomeAssistant, entry: config_entries.ConfigEntry, location_id: str
) -> str | None:
    """unique_id beim Speichern: die des Orts, bei einem Doppel die bisherige."""
    if _location_taken(hass, location_id, entry.entry_id):
        return entry.unique_id
    return location_id


async def _outside_inca_domain(hass: HomeAssistant, data: dict[str, Any]) -> bool:
    """Nur eine eindeutige Gebietsantwort darf die Auswahl ändern."""
    if not any(
        inca_location_enabled(data.get(key), data[CONF_STATION_ID]) for key in _INCA_SWITCHES
    ):
        return False

    api = GeoSphereApi(async_get_clientsession(hass))
    now = datetime.now(timezone.utc)
    try:
        # Der API-Client ergänzt den INCA-Vorlauf auch bei start == end.
        async with asyncio.timeout(_INCA_PROBE_TIMEOUT):
            await api.get_precipitation_today_location(
                data[CONF_LATITUDE], data[CONF_LONGITUDE], now, now
            )
    except GeoSphereOutOfDomainError:
        return True
    except Exception as err:
        # Auch unerwartete Antwortfehler dürfen das Speichern nicht verhindern.
        # Ein externer Abbruch (CancelledError) wird weiterhin propagiert.
        _LOGGER.debug("INCA-Gebietsprüfung fehlgeschlagen: %s", describe_error(err))
    return False


def _form_defaults(data: dict[str, Any]) -> dict[str, Any]:
    """Eingaben für ein erneut gezeigtes Formular (Optionen, Neu konfigurieren)."""
    return {
        "name": data[CONF_NAME],
        "lat": data[CONF_LATITUDE],
        "lon": data[CONF_LONGITUDE],
        "station": data[CONF_STATION_ID] or _NO_STATION,
        "models": data[CONF_FORECAST_MODELS],
        "enable_warnings": data[CONF_ENABLE_WARNINGS],
        "enable_air_quality": data[CONF_ENABLE_AIR_QUALITY],
        "enable_open_meteo": data[CONF_ENABLE_OPEN_METEO],
        "open_meteo_forecast_days": data[CONF_OPEN_METEO_FORECAST_DAYS],
        "enable_alignment": data[CONF_FORECAST_ALIGNMENT],
        "reference_sensor": data[CONF_REFERENCE_SENSOR],
        "enable_precipitation_location": data.get(CONF_ENABLE_PRECIPITATION_LOCATION, False),
        "enable_location_current": data.get(CONF_ENABLE_LOCATION_CURRENT, False),
        "enable_rain_nowcast": data.get(CONF_ENABLE_RAIN_NOWCAST, DEFAULT_ENABLE_RAIN_NOWCAST),
    }


class GeoSphereOptionsFlowHandler(config_entries.OptionsFlow):
    """Einstellungen nach der Ersteinrichtung ändern."""

    _stations: list[dict[str, Any]] | None = None

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._stations is None:
            api = GeoSphereApi(async_get_clientsession(self.hass))
            try:
                self._stations = await api.get_stations()
            except GeoSphereApiError:
                self._stations = []

        if user_input is not None:
            data = _parse_user_input(user_input, self.config_entry.title)
            for key in _INCA_SWITCHES:
                data[key] = inca_location_enabled(data.get(key), data[CONF_STATION_ID])
            location_id = _location_unique_id(data[CONF_LATITUDE], data[CONF_LONGITUDE])
            error: str | None = None
            if _move_blocked(self.hass, self.config_entry, location_id):
                error = "already_configured"
            elif await _outside_inca_domain(self.hass, data):
                data.update(dict.fromkeys(_INCA_SWITCHES, False))
                error = "inca_out_of_domain"
            elif _move_blocked(self.hass, self.config_entry, location_id):
                # Ein anderer Flow war während der INCA-Abfrage schneller.
                error = "already_configured"
            if error is not None:
                return self.async_show_form(
                    step_id="init",
                    data_schema=self._build_schema(**_form_defaults(data)),
                    errors={"base": error},
                )
            # Alles in einem Aufruf, damit der Eintrag nur einmal neu lädt: Beim
            # Abschluss des Flows findet Home Assistant keine Änderung mehr.
            self.hass.config_entries.async_update_entry(
                self.config_entry,
                title=data[CONF_NAME],
                unique_id=_new_unique_id(self.hass, self.config_entry, location_id),
                options=data,
            )
            return self.async_create_entry(title="", data=data)

        # Aktuelle Werte — Options haben Vorrang vor Data
        current_name = (
            self.config_entry.options.get(CONF_NAME)
            or self.config_entry.data.get(CONF_NAME)
            or self.config_entry.title
        )
        current_lat = (
            self.config_entry.options[CONF_LATITUDE]
            if CONF_LATITUDE in self.config_entry.options
            else self.config_entry.data.get(CONF_LATITUDE, self.hass.config.latitude)
        )
        current_lon = (
            self.config_entry.options[CONF_LONGITUDE]
            if CONF_LONGITUDE in self.config_entry.options
            else self.config_entry.data.get(CONF_LONGITUDE, self.hass.config.longitude)
        )
        current_station = (
            self.config_entry.options[CONF_STATION_ID]
            if CONF_STATION_ID in self.config_entry.options
            else self.config_entry.data.get(CONF_STATION_ID)
        ) or _NO_STATION
        if CONF_FORECAST_MODELS in self.config_entry.options:
            current_models = self.config_entry.options[CONF_FORECAST_MODELS]
        elif CONF_FORECAST_MODELS in self.config_entry.data:
            current_models = self.config_entry.data[CONF_FORECAST_MODELS]
        else:
            current_models = [DEFAULT_FORECAST_MODEL]

        current_enable_warnings: bool = self.config_entry.options.get(
            CONF_ENABLE_WARNINGS,
            self.config_entry.data.get(CONF_ENABLE_WARNINGS, True),
        )
        current_enable_air_quality: bool = self.config_entry.options.get(
            CONF_ENABLE_AIR_QUALITY,
            self.config_entry.data.get(CONF_ENABLE_AIR_QUALITY, True),
        )
        current_enable_open_meteo: bool = self.config_entry.options.get(
            CONF_ENABLE_OPEN_METEO,
            self.config_entry.data.get(CONF_ENABLE_OPEN_METEO, False),
        )
        current_om_forecast_days: int = int(self.config_entry.options.get(
            CONF_OPEN_METEO_FORECAST_DAYS,
            self.config_entry.data.get(CONF_OPEN_METEO_FORECAST_DAYS, OPEN_METEO_FORECAST_DAYS_DEFAULT),
        ))

        current_alignment: bool = self.config_entry.options.get(
            CONF_FORECAST_ALIGNMENT,
            self.config_entry.data.get(CONF_FORECAST_ALIGNMENT, False),
        )
        current_reference: str | None = self.config_entry.options.get(
            CONF_REFERENCE_SENSOR,
            self.config_entry.data.get(CONF_REFERENCE_SENSOR),
        )

        current_precipitation_location, current_location_current = (
            inca_location_enabled(
                self.config_entry.options.get(key, self.config_entry.data.get(key)),
                current_station or None,
            )
            for key in _INCA_SWITCHES
        )

        schema = self._build_schema(
            current_name, current_lat, current_lon, current_station,
            current_models, current_enable_warnings, current_enable_air_quality,
            current_enable_open_meteo, current_om_forecast_days,
            current_alignment, current_reference,
            enable_precipitation_location=current_precipitation_location,
            enable_location_current=current_location_current,
            enable_rain_nowcast=self.config_entry.options.get(
                CONF_ENABLE_RAIN_NOWCAST,
                self.config_entry.data.get(CONF_ENABLE_RAIN_NOWCAST, DEFAULT_ENABLE_RAIN_NOWCAST),
            ),
        )
        return self.async_show_form(step_id="init", data_schema=schema)

    def _build_schema(
        self,
        name: str,
        lat: float,
        lon: float,
        station: str,
        models: list[str],
        enable_warnings: bool = True,
        enable_air_quality: bool = True,
        enable_open_meteo: bool = False,
        open_meteo_forecast_days: int = OPEN_METEO_FORECAST_DAYS_DEFAULT,
        enable_alignment: bool = False,
        reference_sensor: str | None = None,
        enable_precipitation_location: bool = False,
        enable_location_current: bool = False,
        enable_rain_nowcast: bool = DEFAULT_ENABLE_RAIN_NOWCAST,
    ) -> vol.Schema:
        station_field: Any
        if self._stations:
            station_field = SelectSelector(
                SelectSelectorConfig(
                    options=_station_options(
                        self._stations,
                        lat,
                        lon,
                        _reference_elevation(self.hass, lat, lon),
                    ),
                    mode=SelectSelectorMode.DROPDOWN,
                )
            )
        else:
            station_field = TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT))

        return vol.Schema({
            vol.Required(CONF_NAME, default=name): TextSelector(
                TextSelectorConfig(type=TextSelectorType.TEXT)
            ),
            vol.Required(CONF_LATITUDE, default=lat): NumberSelector(
                NumberSelectorConfig(min=-90, max=90, step=0.001, mode=NumberSelectorMode.BOX)
            ),
            vol.Required(CONF_LONGITUDE, default=lon): NumberSelector(
                NumberSelectorConfig(min=-180, max=180, step=0.001, mode=NumberSelectorMode.BOX)
            ),
            vol.Optional(
                CONF_STATION_ID, description={"suggested_value": station}
            ): station_field,
            vol.Optional(CONF_FORECAST_MODELS, default=models): SelectSelector(
                SelectSelectorConfig(
                    options=[
                        SelectOptionDict(value=k, label=FORECAST_MODEL_LABELS[k])
                        for k in FORECAST_MODELS
                    ],
                    multiple=True,
                    mode=SelectSelectorMode.LIST,
                )
            ),
            vol.Optional(CONF_ENABLE_WARNINGS, default=enable_warnings): BooleanSelector(),
            vol.Optional(CONF_ENABLE_AIR_QUALITY, default=enable_air_quality): BooleanSelector(),
            vol.Optional(
                CONF_ENABLE_PRECIPITATION_LOCATION, default=enable_precipitation_location
            ): BooleanSelector(),
            vol.Optional(
                CONF_ENABLE_LOCATION_CURRENT, default=enable_location_current
            ): BooleanSelector(),
            vol.Optional(
                CONF_ENABLE_RAIN_NOWCAST, default=enable_rain_nowcast
            ): BooleanSelector(),
            vol.Optional(CONF_ENABLE_OPEN_METEO, default=enable_open_meteo): BooleanSelector(),
            vol.Optional(
                CONF_OPEN_METEO_FORECAST_DAYS, default=open_meteo_forecast_days
            ): NumberSelector(
                NumberSelectorConfig(
                    min=OPEN_METEO_FORECAST_DAYS_MIN,
                    max=OPEN_METEO_FORECAST_DAYS_MAX,
                    step=1,
                    mode=NumberSelectorMode.SLIDER,
                )
            ),
            **_alignment_schema(enable_alignment, reference_sensor),
        })


class GeoSphereAustriaPlusConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Config Flow Handler."""

    # v2: Modell-IDs nwp-/ensemble-v1 → v2 migriert (siehe __init__.async_migrate_entry)
    VERSION = 2
    _stations: list[dict[str, Any]] | None = None

    @staticmethod
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> GeoSphereOptionsFlowHandler:
        return GeoSphereOptionsFlowHandler()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._stations is None:
            api = GeoSphereApi(async_get_clientsession(self.hass))
            try:
                self._stations = await api.get_stations()
            except GeoSphereApiError as err:
                # Bleibt None: Das Absenden versucht es erneut.
                _LOGGER.debug("Keine Verbindung zu GeoSphere: %s", describe_error(err))
        errors = {"base": "cannot_connect"} if self._stations is None else {}

        if user_input is not None:
            data = _parse_user_input(user_input, self.hass.config.location_name)
            location_id = _location_unique_id(data[CONF_LATITUDE], data[CONF_LONGITUDE])
            await self.async_set_unique_id(location_id)
            self._abort_if_unique_id_configured()
            if _location_taken(self.hass, location_id):
                return self.async_abort(reason="already_configured")
            if errors:
                # INCA-Schalter und Regen-Nowcast fragt die Ersteinrichtung nicht ab.
                defaults: dict[str, Any] = _form_defaults(data) | {
                    "enable_precipitation_location": None,
                    "enable_location_current": None,
                    "enable_rain_nowcast": None,
                }
                return self.async_show_form(
                    step_id="user",
                    data_schema=self._schema_from_defaults(**defaults),
                    errors=errors,
                )
            if await _outside_inca_domain(self.hass, data):
                data.update(dict.fromkeys(_INCA_SWITCHES, False))
            # Ein anderer Flow kann während der INCA-Abfrage schneller gewesen sein.
            if _location_taken(self.hass, location_id):
                return self.async_abort(reason="already_configured")
            return self.async_create_entry(title=data[CONF_NAME], data=data)

        return self.async_show_form(
            step_id="user",
            data_schema=self._build_schema(),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Bestehenden Eintrag rekonfigurieren (Gold-Quality-Scale Anforderung).

        Ermöglicht User-Änderungen an Standort, Station und Forecast-Modellen
        nach der Ersteinrichtung — ohne den Eintrag löschen zu müssen.
        """
        if self._stations is None:
            api = GeoSphereApi(async_get_clientsession(self.hass))
            try:
                self._stations = await api.get_stations()
            except GeoSphereApiError:
                self._stations = []

        entry = self._get_reconfigure_entry()

        if user_input is not None:
            data = _parse_user_input(user_input, entry.title)
            location_id = _location_unique_id(data[CONF_LATITUDE], data[CONF_LONGITUDE])
            # Weist nur gleichzeitige Flows zum selben Ort ab. Ob ein anderer
            # Eintrag dort steht, entscheidet _move_blocked.
            await self.async_set_unique_id(location_id)
            if _move_blocked(self.hass, entry, location_id):
                return self.async_abort(reason="reconfigure_unique_id_mismatch")
            if await _outside_inca_domain(self.hass, data):
                data.update(dict.fromkeys(_INCA_SWITCHES, False))
                return self.async_show_form(
                    step_id="reconfigure",
                    data_schema=self._schema_from_defaults(**_form_defaults(data)),
                    errors={"base": "inca_out_of_domain"},
                )
            # Ein anderer Flow kann während der INCA-Abfrage schneller gewesen sein.
            if _move_blocked(self.hass, entry, location_id):
                return self.async_abort(reason="reconfigure_unique_id_mismatch")
            # Überall haben Options Vorrang vor Data. Hat der Options-Flow
            # schon Werte gespeichert, müssen sie mitgezogen werden, sonst
            # bliebe die Rekonfiguration wirkungslos.
            changed = self.hass.config_entries.async_update_entry(
                entry,
                unique_id=_new_unique_id(self.hass, entry, location_id),
                data=data,
                title=data[CONF_NAME],
                options={
                    **entry.options,
                    **{k: v for k, v in data.items() if k in entry.options},
                },
            )
            # Bei Änderungen lädt der registrierte Listener den Eintrag bereits neu.
            if not changed or _async_update_listener not in entry.update_listeners:
                self.hass.config_entries.async_schedule_reload(entry.entry_id)
            return self.async_abort(reason="reconfigure_successful")

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self._build_schema_with_defaults(entry),
        )

    def _build_schema_with_defaults(self, entry: config_entries.ConfigEntry) -> vol.Schema:
        """Schema mit Default-Werten aus dem bestehenden Entry (für Reconfigure)."""
        def _current(key: str, fallback: Any) -> Any:
            if key in entry.options:
                return entry.options[key]
            return entry.data.get(key, fallback)

        current_name = entry.title
        current_lat = _current(CONF_LATITUDE, self.hass.config.latitude)
        current_lon = _current(CONF_LONGITUDE, self.hass.config.longitude)
        current_station = _current(CONF_STATION_ID, None) or _NO_STATION
        if CONF_FORECAST_MODELS in entry.options:
            current_models = entry.options[CONF_FORECAST_MODELS]
        elif CONF_FORECAST_MODELS in entry.data:
            current_models = entry.data[CONF_FORECAST_MODELS]
        else:
            current_models = [DEFAULT_FORECAST_MODEL]

        return self._schema_from_defaults(
            current_name, current_lat, current_lon, current_station, current_models,
            _current(CONF_ENABLE_WARNINGS, True),
            _current(CONF_ENABLE_AIR_QUALITY, True),
            _current(CONF_ENABLE_OPEN_METEO, False),
            int(_current(CONF_OPEN_METEO_FORECAST_DAYS, OPEN_METEO_FORECAST_DAYS_DEFAULT)),
            bool(_current(CONF_FORECAST_ALIGNMENT, False)),
            _current(CONF_REFERENCE_SENSOR, None),
            enable_precipitation_location=inca_location_enabled(
                _current(CONF_ENABLE_PRECIPITATION_LOCATION, None),
                current_station or None,
            ),
            enable_location_current=inca_location_enabled(
                _current(CONF_ENABLE_LOCATION_CURRENT, None),
                current_station or None,
            ),
            enable_rain_nowcast=_current(CONF_ENABLE_RAIN_NOWCAST, DEFAULT_ENABLE_RAIN_NOWCAST),
        )

    def _build_schema(self) -> vol.Schema:
        """Schema mit HA-System-Defaults für Erstkonfiguration."""
        return self._schema_from_defaults(
            self.hass.config.location_name,
            self.hass.config.latitude,
            self.hass.config.longitude,
            _NO_STATION,
            [DEFAULT_FORECAST_MODEL],
            True, True, False, OPEN_METEO_FORECAST_DAYS_DEFAULT,
        )

    def _schema_from_defaults(
        self,
        name: str,
        lat: float,
        lon: float,
        station: str,
        models: list[str],
        enable_warnings: bool,
        enable_air_quality: bool,
        enable_open_meteo: bool,
        open_meteo_forecast_days: int,
        enable_alignment: bool = False,
        reference_sensor: str | None = None,
        enable_precipitation_location: bool | None = None,
        enable_location_current: bool | None = None,
        enable_rain_nowcast: bool | None = None,
    ) -> vol.Schema:
        """Gemeinsame Schema-Konstruktion für user- und reconfigure-Step.

        None (Ersteinrichtung) lässt einen Schalter weg. Bei den INCA-Schaltern
        hängt der Standardwert von der Station ab, die erst in diesem Formular
        gewählt wird; der Regen-Nowcast ist ohne Auswahl aus.
        """
        location_fields: dict[Any, Any] = {
            vol.Optional(key, default=enabled): BooleanSelector()
            for key, enabled in (
                (CONF_ENABLE_PRECIPITATION_LOCATION, enable_precipitation_location),
                (CONF_ENABLE_LOCATION_CURRENT, enable_location_current),
                (CONF_ENABLE_RAIN_NOWCAST, enable_rain_nowcast),
            )
            if enabled is not None
        }
        station_field: Any
        if self._stations:
            station_field = SelectSelector(
                SelectSelectorConfig(
                    options=_station_options(
                        self._stations,
                        lat,
                        lon,
                        _reference_elevation(self.hass, lat, lon),
                    ),
                    mode=SelectSelectorMode.DROPDOWN,
                )
            )
        else:
            station_field = TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT))

        return vol.Schema({
            vol.Required(CONF_NAME, default=name): TextSelector(
                TextSelectorConfig(type=TextSelectorType.TEXT)
            ),
            vol.Required(CONF_LATITUDE, default=lat): NumberSelector(
                NumberSelectorConfig(min=-90, max=90, step=0.001, mode=NumberSelectorMode.BOX)
            ),
            vol.Required(CONF_LONGITUDE, default=lon): NumberSelector(
                NumberSelectorConfig(min=-180, max=180, step=0.001, mode=NumberSelectorMode.BOX)
            ),
            vol.Optional(
                CONF_STATION_ID, description={"suggested_value": station}
            ): station_field,
            vol.Optional(CONF_FORECAST_MODELS, default=models): SelectSelector(
                SelectSelectorConfig(
                    options=[
                        SelectOptionDict(value=k, label=FORECAST_MODEL_LABELS[k])
                        for k in FORECAST_MODELS
                    ],
                    multiple=True,
                    mode=SelectSelectorMode.LIST,
                )
            ),
            vol.Optional(CONF_ENABLE_WARNINGS, default=enable_warnings): BooleanSelector(),
            vol.Optional(CONF_ENABLE_AIR_QUALITY, default=enable_air_quality): BooleanSelector(),
            **location_fields,
            vol.Optional(CONF_ENABLE_OPEN_METEO, default=enable_open_meteo): BooleanSelector(),
            vol.Optional(
                CONF_OPEN_METEO_FORECAST_DAYS, default=open_meteo_forecast_days
            ): NumberSelector(
                NumberSelectorConfig(
                    min=OPEN_METEO_FORECAST_DAYS_MIN,
                    max=OPEN_METEO_FORECAST_DAYS_MAX,
                    step=1,
                    mode=NumberSelectorMode.SLIDER,
                )
            ),
            **_alignment_schema(enable_alignment, reference_sensor),
        })
