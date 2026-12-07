"""DataUpdateCoordinator für GeoSphere Austria Plus."""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, TypedDict, cast

import aiohttp
from homeassistant.core import CALLBACK_TYPE, CoreState, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_call_later, async_track_time_change
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import GeoSphereApi, GeoSphereApiError, PrecipitationTodayReading
from .const import (
    DOMAIN,
    INCA_MAX_CACHE_AGE,
    INCA_UPDATE_INTERVAL,
    AIR_QUALITY_MAX_CACHE_AGE,
    CURRENT_MAX_CACHE_AGE,
    FORECAST_MAX_CACHE_AGE,
    NOWCAST_MAX_CACHE_AGE,
    OPEN_METEO_MAX_CACHE_AGE,
    WARNINGS_MAX_CACHE_AGE,
    CURRENT_UPDATE_INTERVAL,
    FORECAST_UPDATE_INTERVAL,
    WARNINGS_UPDATE_INTERVAL,
    AIR_QUALITY_UPDATE_INTERVAL,
    DEFAULT_FORECAST_MODEL,
    OPEN_METEO_UPDATE_INTERVAL,
    ALIGNMENT_SAME_POINT_DEG,
)
from .open_meteo_api import fetch_open_meteo_daily

_LOGGER = logging.getLogger(__name__)

# Fibonacci-artige Retry-Abstände in Minuten (letzter Wert = Maximum)
_RETRY_INTERVALS = (1, 2, 3, 5, 8, 13, 21, 30)


def _monotonic() -> float:
    """Monotone Zeit in Sekunden; immun gegen Sprünge der Systemuhr (NTP)."""
    return time.monotonic()


def _current_day_bounds() -> tuple[datetime, datetime]:
    """Einheitlicher Zeitanker (now_utc, day_start) aus einem einzigen Aufruf.

    `start_of_local_day` übernimmt bei einer übergebenen `datetime` deren
    Datum ohne Zeitzonen-Konvertierung — daher zwingend zuerst `as_local`.
    """
    now_utc = dt_util.utcnow()
    day_start = dt_util.start_of_local_day(dt_util.as_local(now_utc))
    return now_utc, day_start


class PrecipitationTodayData(TypedDict):
    """Koordinatordaten für die tägliche Niederschlagssumme einer TAWES-Station."""

    value: float | None
    day_start: datetime
    available: bool
    last_valid_ts: datetime | None


class _RetryMixin:
    """Fibonacci-Backoff-Retry für DataUpdateCoordinator-Subklassen.

    Erwartet, dass die Subklasse folgende Attribute setzt, bevor _retry_init()
    aufgerufen wird:
        self._last_good_data  – wird hier nicht initialisiert (Typ variiert)
        self.hass             – gesetzt durch DataUpdateCoordinator.__init__

    Der Cache überbrückt Fehler nur bis zum Höchstalter max_cache_age (ab dem
    letzten erfolgreichen Abruf). Danach liefert _retry_on_failure None, der
    Aufrufer wirft UpdateFailed und die Entitäten werden „nicht verfügbar".
    Die beschleunigten Retries laufen weiter.
    """

    # Type-only stubs for attributes / methods provided by DataUpdateCoordinator
    # at runtime — declared here so mypy --strict knows about them without
    # adding a Protocol or making the mixin abstract.
    hass: HomeAssistant
    _last_good_data: Any
    _last_good_time: float | None
    _max_cache_age: timedelta
    _serving_cache: bool
    _expiry_logged: bool

    if TYPE_CHECKING:
        # Nur für mypy: Zur Laufzeit stünde die Methode in der MRO vor
        # DataUpdateCoordinator.async_refresh und machte jeden Aufruf zum No-op.
        async def async_refresh(self) -> None: ...

    def _retry_init(self, max_cache_age_minutes: int) -> None:
        self._max_cache_age = timedelta(minutes=max_cache_age_minutes)
        self._last_good_time = None
        self._serving_cache = False
        self._expiry_logged = False
        self._retry_step: int = 0
        self._cancel_retry: Any = None
        self._pending_retry_task: asyncio.Task[Any] | None = None

    def _cancel_pending_retry(self) -> None:
        """Geplanten Retry-Timer **und** bereits gestarteten Refresh-Task abbrechen.

        Wird bei Coordinator-Shutdown aufgerufen (siehe __init__.async_unload_entry),
        damit kein Refresh auf einem zerstörten Coordinator läuft.
        """
        if self._cancel_retry is not None:
            self._cancel_retry()
            self._cancel_retry = None
        task = self._pending_retry_task
        # Läuft der Aufruf im Retry-Task selbst (Erfolg oder erneuter Fehler des
        # Retry-Abrufs), darf er sich nicht abbrechen: Der Task endete sonst als
        # abgebrochen statt mit den frisch geholten Daten.
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()
        self._pending_retry_task = None

    def _retry_on_success(self, data: Any) -> Any:
        """Daten cachen, Retry-Zähler zurücksetzen, geplante Retries abbrechen."""
        self._cancel_pending_retry()
        self._retry_step = 0
        self._last_good_data = data
        self._last_good_time = _monotonic()
        self._serving_cache = False
        self._expiry_logged = False
        return data

    @property
    def data_age(self) -> timedelta | None:
        """Alter der zuletzt erfolgreich abgerufenen Daten (None ohne Abruf)."""
        if self._last_good_time is None:
            return None
        return timedelta(seconds=_monotonic() - self._last_good_time)

    def _cache_expired(self) -> bool:
        age = self.data_age
        return age is None or age > self._max_cache_age

    def _retry_on_failure(self, label: str, err: Exception) -> Any | None:
        """Nächsten Retry planen und gecachte Daten zurückgeben.

        Gibt None zurück, wenn kein Cache vorhanden oder er älter als das
        Höchstalter ist → Aufrufer soll UpdateFailed werfen.
        """
        self._cancel_pending_retry()

        if self._last_good_data is None:
            self._serving_cache = False
            return None

        expired = self._cache_expired()
        self._serving_cache = not expired
        cached = None if expired else self._last_good_data

        # Während HA-Shutdown keinen Retry mehr planen — sonst läuft der Refresh
        # auf einem zerstörten Coordinator.
        if self.hass.state == CoreState.stopping:
            return cached

        delay = _RETRY_INTERVALS[self._retry_step]
        self._retry_step = min(self._retry_step + 1, len(_RETRY_INTERVALS) - 1)
        if expired:
            log = _LOGGER.debug if self._expiry_logged else _LOGGER.warning
            self._expiry_logged = True
            log(
                "%s nicht erreichbar, letzte Daten älter als %d min, Cache "
                "abgelaufen (Retry in %d min): %s",
                label, int(self._max_cache_age.total_seconds() // 60), delay, err,
            )
        else:
            _LOGGER.warning(
                "%s nicht erreichbar, verwende letzte bekannte Daten (Retry in %d min): %s",
                label, delay, err,
            )

        # @callback ist Pflicht: ohne Markierung führt HA den Timer-Callback im
        # Executor-Thread aus, und async_create_task wirft dort RuntimeError (#53).
        @callback
        def _trigger_retry(_now: Any) -> None:
            """Timer-Callback: Refresh als trackbaren Task starten."""
            self._cancel_retry = None
            self._pending_retry_task = self.hass.async_create_task(self.async_refresh())

        self._cancel_retry = async_call_later(self.hass, delay * 60, _trigger_retry)
        return cached


class GeoSphereCurrentCoordinator(_RetryMixin, DataUpdateCoordinator[dict[str, Any]]):
    """Koordinator für aktuelle TAWES-Messwerte."""

    def __init__(self, hass: HomeAssistant, station_id: str) -> None:
        self.station_id = station_id
        self._api = GeoSphereApi(async_get_clientsession(hass))
        self._last_good_data: dict[str, Any] | None = None
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_current_{station_id}",
            update_interval=timedelta(minutes=CURRENT_UPDATE_INTERVAL),
        )
        self._retry_init(CURRENT_MAX_CACHE_AGE)

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            data = await self._api.get_current(self.station_id)
            self._retry_on_success(data)
            return data
        except GeoSphereApiError as err:
            cached = self._retry_on_failure("GeoSphere TAWES", err)
            if cached is not None:
                return cast("dict[str, Any]", cached)
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="tawes_api_error",
                translation_placeholders={"error": str(err)},
            ) from err


class GeoSpherePrecipitationTodayCoordinator(
    _RetryMixin, DataUpdateCoordinator[PrecipitationTodayData]
):
    """Koordinator für die TAWES-Niederschlagssumme seit lokaler Mitternacht.

    Quelle, Bezeichnung und Fehlertext stehen als Klassenattribute bzw.
    Methoden bereit, damit GeoSpherePrecipitationLocationCoordinator (INCA)
    Tageswechsel, Cache und Frischeprüfung unverändert übernimmt.
    """

    _source_label = "GeoSphere Niederschlag heute"
    _error_translation_key = "precipitation_today_api_error"

    def __init__(self, hass: HomeAssistant, station_id: str) -> None:
        self.station_id = station_id
        self._api = GeoSphereApi(async_get_clientsession(hass))
        self._last_good_data: PrecipitationTodayData | None = None
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_precipitation_today_{station_id}",
            update_interval=timedelta(minutes=CURRENT_UPDATE_INTERVAL),
        )
        self._retry_init(CURRENT_MAX_CACHE_AGE)
        self._cancel_midnight_listener: CALLBACK_TYPE | None = None
        self._missing_rr_logged: bool = False

    def start_midnight_listener(self) -> None:
        """Lokalen Mitternachts-Timer starten (erst nach erfolgreichem Setup, idempotent)."""
        if self._cancel_midnight_listener is not None:
            return

        @callback
        def _on_midnight(_now: datetime) -> None:
            """Punkt Mitternacht Listener wecken, damit kein Vortageswert stehen bleibt."""
            self.async_update_listeners()

        self._cancel_midnight_listener = async_track_time_change(
            self.hass, _on_midnight, hour=0, minute=0, second=0
        )

    def cancel_midnight_listener(self) -> None:
        """Mitternachts-Timer beim Unload abmelden (idempotent)."""
        if self._cancel_midnight_listener is not None:
            self._cancel_midnight_listener()
            self._cancel_midnight_listener = None

    def _cache_expired(self) -> bool:
        """Cache gilt nicht über Mitternacht oder bei veralteten Messwerten."""
        if super()._cache_expired():
            return True
        if self._last_good_data is None:
            return True
        now_utc, today_start = _current_day_bounds()
        if self._last_good_data["day_start"] != today_start:
            return True
        if not self._last_good_data["available"]:
            return True
        last_valid_ts = self._last_good_data["last_valid_ts"]
        freshness_ref = (
            last_valid_ts
            if last_valid_ts is not None
            else today_start.astimezone(timezone.utc)
        )
        return (now_utc - freshness_ref) > self._max_cache_age

    async def _fetch_reading(
        self, day_start: datetime, now_utc: datetime
    ) -> PrecipitationTodayReading:
        """Summe seit `day_start` von der Quelle dieses Koordinators holen."""
        return await self._api.get_precipitation_today(
            self.station_id, day_start, now_utc
        )

    def _log_missing_rr(self) -> None:
        _LOGGER.info(
            "TAWES-Station %s liefert keinen Niederschlagsparameter (RR) — "
            "Sensor 'Niederschlag heute' bleibt nicht verfügbar",
            self.station_id,
        )

    async def _async_update_data(self) -> PrecipitationTodayData:
        now_utc, day_start = _current_day_bounds()
        try:
            reading = await self._fetch_reading(day_start, now_utc)
        except GeoSphereApiError as err:
            cached = self._retry_on_failure(self._source_label, err)
            if cached is not None:
                return cast("PrecipitationTodayData", cached)
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key=self._error_translation_key,
                translation_placeholders={"error": str(err)},
            ) from err

        # Post-Request-Prüfung: Lief der Request über Mitternacht hinweg,
        # darf das Vortagesergebnis nicht mehr als heutiger Zustand landen.
        _post_now_utc, post_day_start = _current_day_bounds()
        if post_day_start != day_start:
            result: PrecipitationTodayData = {
                "value": None,
                "day_start": post_day_start,
                "available": reading["has_rr"],
                "last_valid_ts": None,
            }
            self._retry_on_success(result)
            return result

        if not reading["has_rr"]:
            if not self._missing_rr_logged:
                self._log_missing_rr()
                self._missing_rr_logged = True
            result = {
                "value": None,
                "day_start": day_start,
                "available": False,
                "last_valid_ts": None,
            }
            self._retry_on_success(result)
            return result

        self._missing_rr_logged = False
        last_valid_ts = reading["last_valid_ts"]
        freshness_ref = (
            last_valid_ts
            if last_valid_ts is not None
            else day_start.astimezone(timezone.utc)
        )
        # Der historische TAWES-Feed läuft nahezu in Echtzeit (gemessene Latenz
        # wenige Minuten gegenüber /current), sodass 60 min reichlich Puffer bieten.
        is_stale = (now_utc - freshness_ref) > self._max_cache_age
        result = {
            "value": None if is_stale else reading["total"],
            "day_start": day_start,
            "available": not is_stale,
            "last_valid_ts": last_valid_ts,
        }
        self._retry_on_success(result)
        return result


class GeoSpherePrecipitationLocationCoordinator(GeoSpherePrecipitationTodayCoordinator):
    """Niederschlagssumme seit lokaler Mitternacht an den Koordinaten (INCA-Analyse).

    INCA liefert Stundensummen, die erst einige Zeit nach der vollen Stunde
    erscheinen (in Stichproben innerhalb von rund 40 min). Die Stunde, die um Mitternacht endet, erscheint deshalb erst
    nach dem Tageswechsel und fehlt in der Summe des alten Tages.
    """

    _source_label = "GeoSphere INCA-Niederschlag heute"
    _error_translation_key = "precipitation_location_api_error"

    def __init__(self, hass: HomeAssistant, lat: float, lon: float) -> None:
        self.lat = lat
        self.lon = lon
        self._api = GeoSphereApi(async_get_clientsession(hass))
        self._last_good_data: PrecipitationTodayData | None = None
        # Bewusst nicht super().__init__: Die Elternklasse erwartet eine Station.
        DataUpdateCoordinator.__init__(
            self,
            hass,
            _LOGGER,
            name=f"{DOMAIN}_precipitation_location_{lat}_{lon}",
            update_interval=timedelta(minutes=INCA_UPDATE_INTERVAL),
        )
        self._retry_init(INCA_MAX_CACHE_AGE)
        self._cancel_midnight_listener: CALLBACK_TYPE | None = None
        self._missing_rr_logged: bool = False

    async def _fetch_reading(
        self, day_start: datetime, now_utc: datetime
    ) -> PrecipitationTodayReading:
        return await self._api.get_precipitation_today_location(
            self.lat, self.lon, day_start, now_utc
        )

    def _log_missing_rr(self) -> None:
        _LOGGER.info(
            "INCA-Analyse liefert für %s, %s keinen Niederschlag (RR) — "
            "Sensor 'Niederschlag heute (Standort)' bleibt nicht verfügbar",
            self.lat, self.lon,
        )


# Marker: Stationsreihe wurde in diesem Lauf noch nicht abgerufen
_NOT_FETCHED: Any = object()


class GeoSphereForecastCoordinator(_RetryMixin, DataUpdateCoordinator[list[dict[str, Any]]]):
    """Koordinator für NWP/Ensemble-Vorhersagen.

    Mit station_point (Angleichung an TAWES, #92) holt er zusätzlich die
    Vorhersage desselben Modells am Stationspunkt und hält sie in
    station_forecast. Scheitert nur dieser Zusatzabruf, bleibt die Haupt-
    vorhersage gültig und die letzte Stationsreihe erhalten; der Abruf wird
    beim nächsten TAWES-Update nachgeholt (async_retry_station_forecast).
    """

    def __init__(
        self,
        hass: HomeAssistant,
        lat: float,
        lon: float,
        model: str = DEFAULT_FORECAST_MODEL,
        station_point: Callable[[], tuple[float, float] | None] | None = None,
    ) -> None:
        self.lat = lat
        self.lon = lon
        self.model = model
        self._station_point = station_point
        self.station_forecast: list[dict[str, Any]] | None = None
        # True, wenn die Stationsreihe fehlt oder ihr letzter Abruf scheiterte
        self._station_forecast_stale: bool = False
        self._station_retry_running: bool = False
        self._api = GeoSphereApi(async_get_clientsession(hass))
        self._last_good_data: list[dict[str, Any]] | None = None
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_forecast_{model}_{lat}_{lon}",
            update_interval=timedelta(minutes=FORECAST_UPDATE_INTERVAL),
        )
        self._retry_init(
            NOWCAST_MAX_CACHE_AGE if "nowcast" in model else FORECAST_MAX_CACHE_AGE
        )

    async def _async_update_data(self) -> list[dict[str, Any]]:
        # Die Stationsreihe läuft parallel zum Hauptabruf, damit sie die
        # Vorhersage nicht um einen zweiten Abruf (bis 30 s Timeout) verzögert.
        kind, point = self._station_target()
        series: Any = _NOT_FETCHED
        data: list[dict[str, Any]]
        try:
            if kind == "fetch" and point is not None:
                data, series = await asyncio.gather(
                    self._api.get_forecast(self.lat, self.lon, self.model),
                    self._fetch_station_series(point),
                )
            else:
                data = await self._api.get_forecast(self.lat, self.lon, self.model)
            self._retry_on_success(data)
        except GeoSphereApiError as err:
            cached = self._retry_on_failure(f"GeoSphere Vorhersage ({self.model})", err)
            if cached is not None:
                return cast("list[dict[str, Any]]", cached)
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="forecast_api_error",
                translation_placeholders={"model": self.model, "error": str(err)},
            ) from err
        await self._update_station_forecast(data, series)
        return data

    def _station_target(self) -> tuple[str, tuple[float, float] | None]:
        """Was für die Stationsreihe zu tun ist: off, missing, same oder fetch."""
        station_point = getattr(self, "_station_point", None)
        if station_point is None:
            return "off", None
        point = station_point()
        if point is None:
            return "missing", None
        st_lat, st_lon = point
        if (
            abs(st_lat - self.lat) < ALIGNMENT_SAME_POINT_DEG
            and abs(st_lon - self.lon) < ALIGNMENT_SAME_POINT_DEG
        ):
            return "same", None
        return "fetch", point

    async def _fetch_station_series(
        self, point: tuple[float, float]
    ) -> list[dict[str, Any]] | None:
        """Vorhersage am Stationspunkt; None bei jedem Fehler (wirft nie)."""
        try:
            return await self._api.get_forecast(point[0], point[1], self.model)
        except Exception as err:  # noqa: BLE001
            # Der Zusatzabruf darf die Hauptvorhersage nie scheitern lassen,
            # auch nicht bei einer unerwarteten Antwortform.
            _LOGGER.debug(
                "Vorhersage am Stationspunkt (%s) nicht abrufbar, letzte Reihe bleibt: %s",
                self.model, err,
            )
            return None

    async def _update_station_forecast(
        self, data: list[dict[str, Any]], series: Any = _NOT_FETCHED
    ) -> None:
        """Stationsreihe für die Angleichung an TAWES übernehmen (#92).

        series ist das Ergebnis eines schon gelaufenen Abrufs; ohne Angabe
        wird hier abgerufen.
        """
        kind, point = self._station_target()
        if kind == "off":
            self.station_forecast = None
            self._station_forecast_stale = False
        elif kind == "missing":
            # TAWES hat (noch) keine Koordinaten geliefert: nachholen, sobald
            # die Station Daten hat (async_retry_station_forecast).
            self.station_forecast = None
            self._station_forecast_stale = True
        elif kind == "same":
            self.station_forecast = data
            self._station_forecast_stale = False
        elif point is not None:
            if series is _NOT_FETCHED:
                series = await self._fetch_station_series(point)
            if series is None:
                self._station_forecast_stale = True
            else:
                self.station_forecast = series
                self._station_forecast_stale = False

    async def async_retry_station_forecast(self) -> None:
        """Fehlende Stationsreihe nachholen, ohne auf den nächsten Stundenabruf zu warten.

        Wird bei jedem TAWES-Update angestoßen (__init__.py). Tut nichts, solange
        die Reihe aktuell ist oder die Hauptvorhersage selbst nicht gültig ist.
        """
        if (
            not getattr(self, "_station_forecast_stale", False)
            or getattr(self, "_station_retry_running", False)
            or not self.last_update_success
            or self.data is None
        ):
            return
        self._station_retry_running = True
        try:
            await self._update_station_forecast(self.data)
        finally:
            self._station_retry_running = False
        if not self._station_forecast_stale:
            self.async_update_listeners()


class GeoSphereWarningsCoordinator(_RetryMixin, DataUpdateCoordinator[list[dict[str, Any]]]):
    """Koordinator für Wetterwarnungen (warnungen.zamg.at)."""

    def __init__(self, hass: HomeAssistant, lat: float, lon: float) -> None:
        self.lat = lat
        self.lon = lon
        self._api = GeoSphereApi(async_get_clientsession(hass))
        self._last_good_data: list[dict[str, Any]] | None = None
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_warnings_{lat}_{lon}",
            update_interval=timedelta(minutes=WARNINGS_UPDATE_INTERVAL),
        )
        self._retry_init(WARNINGS_MAX_CACHE_AGE)

    async def _async_update_data(self) -> list[dict[str, Any]]:
        try:
            data = await self._api.get_warnings(self.lat, self.lon)
            self._retry_on_success(data)
            return data
        except GeoSphereApiError as err:
            cached = self._retry_on_failure("Warnungs-API", err)
            if cached is not None:
                return cast("list[dict[str, Any]]", cached)
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="warnings_api_error",
                translation_placeholders={"error": str(err)},
            ) from err


class GeoSphereAirQualityCoordinator(_RetryMixin, DataUpdateCoordinator[dict[str, Any]]):
    """Koordinator für die stündliche Schadstoffvorhersage (chem-v2-1h-3km)."""

    def __init__(self, hass: HomeAssistant, lat: float, lon: float) -> None:
        self.lat = lat
        self.lon = lon
        self._api = GeoSphereApi(async_get_clientsession(hass))
        self._last_good_data: dict[str, Any] | None = None
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_air_quality_{lat}_{lon}",
            update_interval=timedelta(minutes=AIR_QUALITY_UPDATE_INTERVAL),
        )
        self._retry_init(AIR_QUALITY_MAX_CACHE_AGE)

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            data = await self._api.get_air_quality(self.lat, self.lon)
            self._retry_on_success(data)
            return data
        except GeoSphereApiError as err:
            cached = self._retry_on_failure("Luftqualitäts-API", err)
            if cached is not None:
                return cast("dict[str, Any]", cached)
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="air_quality_api_error",
                translation_placeholders={"error": str(err)},
            ) from err


class GeoSphereOpenMeteoDailyCoordinator(_RetryMixin, DataUpdateCoordinator[list[dict[str, Any]]]):
    """Coordinator for the Open-Meteo daily forecast tail extension."""

    def __init__(self, hass: HomeAssistant, lat: float, lon: float) -> None:
        self.lat = lat
        self.lon = lon
        self._session = async_get_clientsession(hass)
        self._last_good_data: list[dict[str, Any]] | None = None
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_open_meteo_{lat}_{lon}",
            update_interval=timedelta(minutes=OPEN_METEO_UPDATE_INTERVAL),
        )
        self._retry_init(OPEN_METEO_MAX_CACHE_AGE)

    async def _async_update_data(self) -> list[dict[str, Any]]:
        try:
            data = await fetch_open_meteo_daily(self._session, self.lat, self.lon)
            self._retry_on_success(data)
            return data
        # TimeoutError (ClientTimeout total) ist kein aiohttp.ClientError.
        except (aiohttp.ClientError, TimeoutError, ValueError, KeyError) as err:
            cached = self._retry_on_failure("Open-Meteo", err)
            if cached is not None:
                return cast("list[dict[str, Any]]", cached)
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="open_meteo_api_error",
                translation_placeholders={"error": str(err)},
            ) from err
