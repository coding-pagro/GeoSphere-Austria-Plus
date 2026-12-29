"""GeoSphere Austria Plus – Custom Integration mit Conditions & Forecast."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .api import describe_error
from .const import (
    DEFAULT_ENABLE_RAIN_NOWCAST,
    DOMAIN,
    CONF_STATION_ID,
    CONF_FORECAST_MODEL,
    CONF_FORECAST_MODELS,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_ENABLE_WARNINGS,
    CONF_ENABLE_AIR_QUALITY,
    CONF_ENABLE_OPEN_METEO,
    CONF_ENABLE_LOCATION_CURRENT,
    CONF_ENABLE_PRECIPITATION_LOCATION,
    CONF_ENABLE_RAIN_NOWCAST,
    CONF_FORECAST_ALIGNMENT,
    DEFAULT_FORECAST_MODEL,
    LEGACY_FORECAST_MODEL_MAP,
    inca_location_enabled,
)
from .coordinator import (
    IncaDomainMixin,
    GeoSphereCurrentCoordinator,
    GeoSphereLocationCurrentCoordinator,
    GeoSpherePrecipitationLocationCoordinator,
    GeoSpherePrecipitationTodayCoordinator,
    GeoSphereRainNowcastCoordinator,
    GeoSphereForecastCoordinator,
    GeoSphereWarningsCoordinator,
    GeoSphereAirQualityCoordinator,
    GeoSphereOpenMeteoDailyCoordinator,
)
from .forecast_history import ForecastHistory, async_remove_history
from .runtime import GeoSphereConfigEntry, GeoSphereRuntimeData

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.WEATHER, Platform.SENSOR, Platform.BINARY_SENSOR]


async def _async_update_listener(hass: HomeAssistant, entry: GeoSphereConfigEntry) -> None:
    """Eintrag bei Optionsänderung neu laden."""
    await hass.config_entries.async_reload(entry.entry_id)


def _migrate_model_ids(models: list[str]) -> list[str]:
    """Eingestellte Modell-IDs durch Nachfolger ersetzen (Reihenfolge bleibt, keine Duplikate)."""
    migrated: list[str] = []
    for model in models:
        new_model = LEGACY_FORECAST_MODEL_MAP.get(model, model)
        if new_model not in migrated:
            migrated.append(new_model)
    return migrated


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Config-Eintrag auf die aktuelle Version migrieren.

    v1 → v2: GeoSphere stellt nwp-v1-1h-2500m und ensemble-v1-1h-2500m am
    04.11.2026 ein. Modell-IDs in data/options werden auf die v2-Nachfolger
    umgestellt, ebenso die Unique-IDs der Weather-Entities — sonst würde die
    Cleanup-Logik in async_setup_entry die alten Entities löschen und neue mit
    anderer entity_id anlegen.
    """
    if entry.version > 2:
        # Downgrade von einer neueren Version wird nicht unterstützt
        return False

    if entry.version == 1:
        data = dict(entry.data)
        options = dict(entry.options)
        if CONF_FORECAST_MODELS in data:
            data[CONF_FORECAST_MODELS] = _migrate_model_ids(data[CONF_FORECAST_MODELS])
        if CONF_FORECAST_MODEL in data:
            data[CONF_FORECAST_MODEL] = LEGACY_FORECAST_MODEL_MAP.get(
                data[CONF_FORECAST_MODEL], data[CONF_FORECAST_MODEL]
            )
        if CONF_FORECAST_MODELS in options:
            options[CONF_FORECAST_MODELS] = _migrate_model_ids(options[CONF_FORECAST_MODELS])

        @callback
        def _migrate_unique_id(reg_entry: er.RegistryEntry) -> dict[str, Any] | None:
            for old_model, new_model in LEGACY_FORECAST_MODEL_MAP.items():
                suffix = f"_{old_model}"
                if reg_entry.unique_id.endswith(suffix):
                    return {
                        "new_unique_id": reg_entry.unique_id[: -len(suffix)] + f"_{new_model}"
                    }
            return None

        await er.async_migrate_entries(hass, entry.entry_id, _migrate_unique_id)
        hass.config_entries.async_update_entry(
            entry, data=data, options=options, version=2
        )
        _LOGGER.info(
            "Config-Eintrag %s auf Version 2 migriert (Vorhersagemodelle v1 → v2)",
            entry.entry_id,
        )

    return True


async def _async_refresh_optional(
    coordinator: DataUpdateCoordinator[Any], source: str
) -> None:
    """Ersten Abruf einer optionalen Quelle versuchen, ohne die Einrichtung abzubrechen.

    Der Coordinator bleibt auch bei einem Fehler bestehen: Seine Entitäten sind
    dann „nicht verfügbar“ und erholen sich bei einem der beschleunigten Versuche.
    Würde er verworfen, legten die Plattformen keine Entitäten an und die
    Aufräum-Logik in async_setup_entry entfernte sie bis zum nächsten Neuladen.
    """
    await coordinator.async_refresh()
    if isinstance(coordinator, IncaDomainMixin) and coordinator.out_of_domain:
        return  # Die konkrete Ursache wurde bereits protokolliert.
    _warn_if_unavailable(coordinator, source)


def _warn_if_unavailable(coordinator: DataUpdateCoordinator[Any], source: str) -> None:
    """Melden, dass eine Quelle beim Start noch keine Daten geliefert hat."""
    if not coordinator.last_update_success:
        _LOGGER.warning(
            "%s beim Start nicht erreichbar – die Entitäten bleiben bis zum "
            "ersten erfolgreichen Abruf nicht verfügbar",
            source,
        )


async def async_setup_entry(hass: HomeAssistant, entry: GeoSphereConfigEntry) -> bool:
    """Eintrag einrichten; scheitert das, bleibt kein Zeitgeber zurück."""
    data = GeoSphereRuntimeData()
    try:
        await _async_setup_coordinators_and_platforms(hass, entry, data)
    except BaseException:
        # Selbst aufräumen: Home Assistant ruft die Unload-Callbacks bei einem
        # Abbruch oder einer unerwarteten Ausnahme nicht auf.
        cleanups: list[Callable[[], Awaitable[Any]]] = [
            c.async_shutdown for c in data.coordinators()
        ]
        if data.platforms_forwarded:
            del entry.runtime_data
            # Schon angelegte Entitäten haben eigene Zeitgeber.
            cleanups.append(
                partial(hass.config_entries.async_unload_platforms, entry, PLATFORMS)
            )
        try:
            _stop_coordinators(data)
            for cleanup in cleanups:
                try:
                    await cleanup()
                except Exception as err:  # noqa: BLE001
                    # Weitergereicht wird der Grund, aus dem die Einrichtung scheiterte.
                    _LOGGER.warning("Aufräumen unvollständig: %s", describe_error(err))
        finally:
            # Zuletzt, weil es auf ein laufendes Schreiben wartet: Es darf der nächsten
            # Einrichtung oder dem Entfernen nicht in die Quere kommen.
            if data.forecast_history is not None:
                await data.forecast_history.async_close()
        raise
    return True


async def _async_setup_coordinators_and_platforms(
    hass: HomeAssistant, entry: GeoSphereConfigEntry, data: GeoSphereRuntimeData
) -> None:
    """Coordinatoren anlegen, erstmals abrufen und die Plattformen einrichten.

    Jeder Coordinator steht vor seinem ersten Abruf in `data`: Schon der
    kann einen Zeitgeber hinterlassen, den async_setup_entry im Fehlerfall abräumt.
    """
    # Koordinaten: Options haben Vorrang vor Data
    lat: float = (
        entry.options[CONF_LATITUDE]
        if CONF_LATITUDE in entry.options
        else entry.data[CONF_LATITUDE]
    )
    lon: float = (
        entry.options[CONF_LONGITUDE]
        if CONF_LONGITUDE in entry.options
        else entry.data[CONF_LONGITUDE]
    )

    # Station ist optional
    if CONF_STATION_ID in entry.options:
        station_id: str | None = entry.options[CONF_STATION_ID] or None
    else:
        station_id = entry.data.get(CONF_STATION_ID) or None

    # Vorhersagemodelle: Options → Data → Rückwärtskompatibilität (leere Liste = kein Forecast)
    using_legacy_model_key = False
    if CONF_FORECAST_MODELS in entry.options:
        models: list[str] = entry.options[CONF_FORECAST_MODELS]
    elif CONF_FORECAST_MODELS in entry.data:
        models = entry.data[CONF_FORECAST_MODELS]
    else:
        models = [entry.data.get(CONF_FORECAST_MODEL, DEFAULT_FORECAST_MODEL)]
        using_legacy_model_key = CONF_FORECAST_MODEL in entry.data

    # Deprecation-Issue (sichtbar in HA Repairs) für veraltete forecast_model-Konfig.
    # Issue wird beim nächsten Reload nach Migration automatisch wieder entfernt.
    issue_id = f"deprecated_forecast_model_{entry.entry_id}"
    if using_legacy_model_key:
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="deprecated_forecast_model",
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, issue_id)

    # Optionale Features: Options haben Vorrang vor Data, Default = aktiviert
    enable_warnings: bool = entry.options.get(
        CONF_ENABLE_WARNINGS,
        entry.data.get(CONF_ENABLE_WARNINGS, True),
    )
    enable_air_quality: bool = entry.options.get(
        CONF_ENABLE_AIR_QUALITY,
        entry.data.get(CONF_ENABLE_AIR_QUALITY, True),
    )
    enable_open_meteo: bool = entry.options.get(
        CONF_ENABLE_OPEN_METEO,
        entry.data.get(CONF_ENABLE_OPEN_METEO, False),
    )

    enable_rain_nowcast: bool = entry.options.get(
        CONF_ENABLE_RAIN_NOWCAST,
        entry.data.get(CONF_ENABLE_RAIN_NOWCAST, DEFAULT_ENABLE_RAIN_NOWCAST),
    )

    # Experimentelle Angleichung der Temperaturvorhersage (#92), Default = aus
    enable_alignment: bool = entry.options.get(
        CONF_FORECAST_ALIGNMENT,
        entry.data.get(CONF_FORECAST_ALIGNMENT, False),
    )

    # TAWES-Koordinatoren nur wenn Station konfiguriert
    current_coordinator: GeoSphereCurrentCoordinator | None = None
    if station_id:
        current_coordinator = GeoSphereCurrentCoordinator(hass, station_id)
        data.current = current_coordinator
        await _async_refresh_optional(current_coordinator, f"TAWES-Station {station_id}")

        precip_today_coordinator = GeoSpherePrecipitationTodayCoordinator(hass, station_id)
        data.precipitation_today = precip_today_coordinator
        await _async_refresh_optional(
            precip_today_coordinator, f"TAWES-Tagessumme {station_id}"
        )

    # Tagessumme an den Koordinaten (INCA, #97): ohne gespeicherte Auswahl an,
    # wenn keine Station konfiguriert ist, sonst aus.
    if inca_location_enabled(
        entry.options.get(
            CONF_ENABLE_PRECIPITATION_LOCATION,
            entry.data.get(CONF_ENABLE_PRECIPITATION_LOCATION),
        ),
        station_id,
    ):
        precip_location_coordinator = GeoSpherePrecipitationLocationCoordinator(hass, lat, lon)
        data.precipitation_today_location = precip_location_coordinator
        await _async_refresh_optional(precip_location_coordinator, "INCA-Tagessumme")

    # Istwerte an den Koordinaten (INCA, #113): gleiche Regel, eigener Schalter
    if inca_location_enabled(
        entry.options.get(
            CONF_ENABLE_LOCATION_CURRENT,
            entry.data.get(CONF_ENABLE_LOCATION_CURRENT),
        ),
        station_id,
    ):
        location_coordinator = GeoSphereLocationCurrentCoordinator(hass, lat, lon)
        data.location_current = location_coordinator
        await _async_refresh_optional(location_coordinator, "INCA-Istwerte")

    # Regen-Nowcast an den Koordinaten (#131), unabhängig von den Vorhersagemodellen
    if enable_rain_nowcast:
        rain_coordinator = GeoSphereRainNowcastCoordinator(hass, lat, lon)
        data.rain_nowcast = rain_coordinator
        await _async_refresh_optional(rain_coordinator, "Regen-Nowcast")

    # Für die Angleichung an TAWES braucht jeder Vorhersage-Koordinator auch
    # die Modellreihe am Stationspunkt.
    station_point = (
        _station_point_getter(current_coordinator)
        if enable_alignment and current_coordinator is not None
        else None
    )

    # Vorhersage-Koordinatoren (immer, basierend auf konfigurierten Koordinaten)
    # Ein ausgefallenes Modell hält die übrigen Quellen nicht auf (#167).
    # Auch ohne passendes Modell laden, damit alte Stunden aus der Datei verschwinden.
    history = ForecastHistory(hass, entry.entry_id, lat, lon, models)
    data.forecast_history = history
    await history.async_load()
    for model in models:
        fc = GeoSphereForecastCoordinator(
            hass, lat, lon, model, station_point=station_point, history=history
        )
        data.forecasts[model] = fc
        await fc.async_first_refresh()
        _warn_if_unavailable(fc, f"Vorhersage {model}")

    # Fehlt eine Stationsreihe (TAWES beim Start ohne Daten oder Abruf
    # gescheitert), holt jedes TAWES-Update sie nach statt erst der nächste
    # reguläre Abruf der Vorhersage.
    if station_point is not None and current_coordinator is not None:
        data.cancel_station_retrier = current_coordinator.async_add_listener(
            _station_forecast_retrier(hass, data.forecasts)
        )

    # Warnungs-Koordinator (optional, konfigurierbar)
    if enable_warnings:
        warnings_coordinator = GeoSphereWarningsCoordinator(hass, lat, lon)
        data.warnings = warnings_coordinator
        await _async_refresh_optional(warnings_coordinator, "Warnungs-API")

    # Luftqualitäts-Koordinator (optional, konfigurierbar)
    if enable_air_quality:
        aq_coordinator = GeoSphereAirQualityCoordinator(hass, lat, lon)
        data.air_quality = aq_coordinator
        await _async_refresh_optional(aq_coordinator, "Schadstoff-API")

    # Open-Meteo daily tail extension (optional, configurable)
    if enable_open_meteo:
        om_coordinator = GeoSphereOpenMeteoDailyCoordinator(hass, lat, lon)
        data.open_meteo_daily = om_coordinator
        await _async_refresh_optional(om_coordinator, "Open-Meteo")

    # Ohne Modelle bleibt der Eintrag geladen, dort gab es nie einen Abbruch.
    if models:
        await _async_wait_for_first_source(data)
        if not _any_source_delivered(data):
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN, translation_key="no_source_available"
            )

    entry.runtime_data = data
    data.platforms_forwarded = True
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Timer für die Rücksetzfrist der Tagessummen erst nach erfolgreichem Setup
    # starten, damit ein fehlgeschlagenes Setup (ConfigEntryNotReady) keinen
    # Timer leakt.
    for precip_coord in (data.precipitation_today, data.precipitation_today_location):
        if precip_coord is not None:
            precip_coord.start_reset_listener()
            entry.async_on_unload(precip_coord.cancel_reset_listener)

    if data.rain_nowcast is not None:
        data.rain_nowcast.start_quarter_listener()
        entry.async_on_unload(data.rain_nowcast.cancel_quarter_listener)

    if data.warnings is not None:
        # Zuerst abmelden lassen: Der Start benachrichtigt sofort die Sensoren.
        entry.async_on_unload(data.warnings.cancel_boundary_listener)
        data.warnings.start_boundary_listener()

    # Veraltete Entities entfernen (z.B. nach Modell-Deaktivierung oder Station-Entfernung).
    # Bei 0 aktiven Entities wird der Set leer → alle veralteten Entities werden entfernt.
    ent_reg = er.async_get(hass)
    for reg_entry in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
        if reg_entry.unique_id not in data.active_unique_ids:
            _LOGGER.debug("Veraltete Entity entfernen: %s", reg_entry.entity_id)
            ent_reg.async_remove(reg_entry.entity_id)

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))


def _any_source_delivered(data: GeoSphereRuntimeData) -> bool:
    """True, wenn mindestens ein Coordinator gültige Daten hat."""
    return any(
        coord.last_update_success and coord.data is not None
        for coord in data.coordinators()
    )


async def _async_wait_for_first_source(data: GeoSphereRuntimeData) -> None:
    """Ohne Daten auf noch laufende erste Abrufe warten, bis einer liefert (#167).

    Ein Abbruch der Einrichtung begänne sie von vorn, und ein langsames Modell als
    einzige Quelle startete nie.
    """
    pending = {
        fc.running_first_refresh
        for fc in data.forecasts.values()
        if fc.running_first_refresh is not None
    }
    while pending and not _any_source_delivered(data):
        _, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)


def _station_point_getter(
    current: GeoSphereCurrentCoordinator,
) -> Callable[[], tuple[float, float] | None]:
    """Koordinaten der TAWES-Station aus der letzten Antwort (None ohne Daten)."""

    def _point() -> tuple[float, float] | None:
        data = current.data or {}
        lat, lon = data.get("_lat"), data.get("_lon")
        if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
            return float(lat), float(lon)
        return None

    return _point


def _station_forecast_retrier(
    hass: HomeAssistant, forecasts: dict[str, GeoSphereForecastCoordinator]
) -> Callable[[], None]:
    """Listener für TAWES-Updates: fehlende Stationsreihen nachholen."""

    @callback
    def _retry() -> None:
        for fc in forecasts.values():
            if getattr(fc, "_station_forecast_stale", False) is True:
                hass.async_create_task(fc.async_retry_station_forecast())

    return _retry


def _stop_coordinators(data: GeoSphereRuntimeData) -> None:
    """Retries, eigene Zeitgeber und den TAWES-Listener abmelden (idempotent).

    Danach läuft kein Refresh oder Callback mehr auf einem zerstörten Coordinator.
    Scheitert eine Abmeldung, laufen die übrigen trotzdem.
    """
    # Danach leeren: Home Assistant wirft beim zweiten Abmelden desselben Listeners.
    cancels: list[Any] = [data.cancel_station_retrier]
    data.cancel_station_retrier = None
    for coord in data.coordinators():
        cancels.append(coord.stop_retries)
        cancels.extend(
            getattr(coord, name, None)
            for name in (
                "cancel_reset_listener", "cancel_quarter_listener", "cancel_boundary_listener"
            )
        )
    for cancel in cancels:
        if not callable(cancel):
            continue
        try:
            cancel()
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Aufräumen unvollständig: %s", describe_error(err))


async def async_unload_entry(hass: HomeAssistant, entry: GeoSphereConfigEntry) -> bool:
    """Eintrag entladen."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        data = entry.runtime_data
        _stop_coordinators(data)
        if data.forecast_history is not None:
            await data.forecast_history.async_close()
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: GeoSphereConfigEntry) -> None:
    """Eintrag entfernen: gespeicherte Vorhersagestunden löschen."""
    await async_remove_history(hass, entry.entry_id)
