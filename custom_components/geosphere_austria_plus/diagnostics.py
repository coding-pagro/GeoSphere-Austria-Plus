"""Diagnostics-Support für GeoSphere Austria Plus."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import (
    CONF_LATITUDE,
    CONF_LONGITUDE,
    DATA_AIR_QUALITY,
    DATA_CURRENT,
    DATA_FORECASTS,
    DATA_LOCATION_CURRENT,
    DATA_OPEN_METEO_DAILY,
    DATA_PRECIPITATION_LOCATION,
    DATA_PRECIPITATION_TODAY,
    DATA_RAIN_NOWCAST,
    DATA_WARNINGS,
    DOMAIN,
)
from .coordinator import rounded_location

# Vollredaktion für Felder, die nicht für Diagnose nötig sind.
TO_REDACT = {"station_id"}

# Marker: Der Coordinator kennt diesen Zeitpunkt nicht
_MISSING: Any = object()


def _round_coords(data: dict[str, Any]) -> dict[str, Any]:
    """Lat/Lon auf 2 Dezimalen runden (~1 km Auflösung) — Privacy-Kompromiss."""
    result = dict(data)
    for key in (CONF_LATITUDE, CONF_LONGITUDE):
        if key in result and isinstance(result[key], (int, float)):
            result[key] = round(float(result[key]), 2)
    return result


def _seconds(value: Any) -> int | None:
    """timedelta als ganze Sekunden, sonst None."""
    if isinstance(value, timedelta):
        return round(value.total_seconds())
    return None


def _name_without_location(coord: Any) -> Any:
    """Name des Coordinators ohne die Koordinaten bzw. die Stations-ID am Ende."""
    name = getattr(coord, "name", None)
    if not isinstance(name, str):
        return name
    lat, lon = getattr(coord, "lat", None), getattr(coord, "lon", None)
    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
        rounded_lat, rounded_lon = rounded_location(lat, lon)
        name = name.removesuffix(f"_{rounded_lat}_{rounded_lon}")
    return name.removesuffix(f"_{getattr(coord, 'station_id', None)}")


def _coordinator_snapshot(coord: Any) -> dict[str, Any]:
    """Minimaler Coordinator-State ohne Rohdaten (die enthalten ggf. Stationskoords)."""
    data = getattr(coord, "data", None)
    snapshot: dict[str, Any] = {
        "name": _name_without_location(coord),
        "last_update_success": getattr(coord, "last_update_success", None),
        "update_interval_seconds": (
            coord.update_interval.total_seconds()
            if getattr(coord, "update_interval", None) is not None
            else None
        ),
        "retry_step": getattr(coord, "_retry_step", None),
        "has_cached_data": getattr(coord, "_last_good_data", None) is not None,
        # Alter seit dem letzten erfolgreichen Abruf und ob der Coordinator
        # gerade wegen eines API-Fehlers den Cache ausliefert (#74).
        "data_age_seconds": _seconds(getattr(coord, "data_age", None)),
        "max_cache_age_seconds": _seconds(getattr(coord, "_max_cache_age", None)),
        "serving_cached_data": getattr(coord, "_serving_cache", None) is True,
        "data_present": data is not None,
    }
    # Typ-abhängige Größenangabe (Sensoren sind ggf. an exakter Datenform interessiert)
    if isinstance(data, dict):
        snapshot["data_keys"] = sorted(data.keys())
    elif isinstance(data, list):
        snapshot["data_entries"] = len(data)
    # Vorhersage am TAWES-Stationspunkt für die Angleichung (#92)
    station_forecast = getattr(coord, "station_forecast", None)
    if isinstance(station_forecast, list):
        snapshot["station_forecast_entries"] = len(station_forecast)
    # Zeitpunkt und Alter der Quelldaten, getrennt vom Alter des Abrufs: INCA-Analyse
    # hinter den Istwerten am Standort (#113), Modelllauf des Regen-Nowcasts (#131)
    for attribute, age_key in (
        ("analysis_time", "analysis_age_seconds"),
        ("reference_time", "reference_age_seconds"),
    ):
        moment = getattr(coord, attribute, _MISSING)
        if moment is None:
            snapshot[attribute] = snapshot[age_key] = None
        elif isinstance(moment, datetime):
            snapshot[attribute] = moment.isoformat()
            snapshot[age_key] = _seconds(dt_util.utcnow() - moment)
    return snapshot


def _alignment_snapshot(coordinators: dict[str, Any]) -> dict[str, Any]:
    """Referenz, Versatz, Messzeitpunkt und Modellwert je Wetterentität."""
    result: dict[str, Any] = {}
    for entity in coordinators.get("_weather_entities", []):
        getter = getattr(entity, "alignment_diagnostics", None)
        if callable(getter):
            result[getattr(entity, "_model", "?")] = getter()
    return result


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Diagnose-Daten für einen Config-Entry liefern.

    Enthält redaktierte Config-Daten und einen Coordinator-Statusüberblick —
    aber **keine** Rohdaten der GeoSphere-/Open-Meteo-Antworten, weil dort
    teils präzise Stationskoordinaten enthalten sind.
    """
    coordinators: dict[str, Any] = hass.data.get(DOMAIN, {}).get(entry.entry_id, {})

    coord_diagnostics: dict[str, Any] = {}

    current = coordinators.get(DATA_CURRENT)
    if current is not None:
        coord_diagnostics[DATA_CURRENT] = _coordinator_snapshot(current)

    forecasts = coordinators.get(DATA_FORECASTS, {})
    if forecasts:
        coord_diagnostics[DATA_FORECASTS] = {
            model: _coordinator_snapshot(coord) for model, coord in forecasts.items()
        }

    for key in (
        DATA_PRECIPITATION_TODAY,
        DATA_PRECIPITATION_LOCATION,
        DATA_LOCATION_CURRENT,
        DATA_RAIN_NOWCAST,
        DATA_WARNINGS,
        DATA_AIR_QUALITY,
        DATA_OPEN_METEO_DAILY,
    ):
        coord = coordinators.get(key)
        if coord is not None:
            coord_diagnostics[key] = _coordinator_snapshot(coord)

    return {
        "config_entry": {
            "title": entry.title,
            "version": entry.version,
            "data": async_redact_data(_round_coords(dict(entry.data)), TO_REDACT),
            "options": async_redact_data(_round_coords(dict(entry.options)), TO_REDACT),
        },
        "coordinators": coord_diagnostics,
        "forecast_alignment": _alignment_snapshot(coordinators),
    }
