"""DataUpdateCoordinator für GeoSphere Austria Plus."""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, TypedDict, cast

from homeassistant.core import CALLBACK_TYPE, CoreState, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import (
    async_call_later,
    async_track_point_in_utc_time,
    async_track_time_change,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    RESPONSE_ERRORS,
    GeoSphereApi,
    GeoSphereApiError,
    GeoSphereOutOfDomainError,
    GeoSphereUnreadableWarningError,
    PrecipitationTodayReading,
    describe_error,
)
from .const import (
    DOMAIN,
    INCA_MAX_CACHE_AGE,
    INCA_PRECIPITATION_PARAM,
    INCA_RESET_DEADLINE,
    INCA_UPDATE_INTERVAL,
    PRECIPITATION_TODAY_RESET_DEADLINE,
    RAIN_NOWCAST_MAX_CACHE_AGE,
    RAIN_NOWCAST_UPDATE_INTERVAL,
    AIR_QUALITY_MAX_CACHE_AGE,
    CURRENT_MAX_CACHE_AGE,
    FORECAST_MAX_CACHE_AGE,
    FORECAST_SETUP_WAIT,
    NOWCAST_MAX_CACHE_AGE,
    NOWCAST_UPDATE_INTERVAL,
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
from .daily_window import day_start, local_day
from .forecast_alignment import hours_from
from .forecast_history import ForecastHistory
from .open_meteo_api import fetch_open_meteo_daily
from .rain_nowcast import RainOutlook, RainStep, rain_outlook

_LOGGER = logging.getLogger(__name__)

# Fibonacci-artige Retry-Abstände in Minuten (letzter Wert = Maximum)
_RETRY_INTERVALS = (1, 2, 3, 5, 8, 13, 21, 30)


def rounded_location(lat: float, lon: float) -> tuple[float, float]:
    """Koordinaten für Log und Diagnose, auf 2 Nachkommastellen (rund 1 km)."""
    # + 0.0 macht aus -0.0 eine 0.0
    return round(lat, 2) + 0.0, round(lon, 2) + 0.0


def _location_name(source: str, lat: float, lon: float) -> str:
    """Name eines Coordinators; Home Assistant schreibt ihn in jede Fehlermeldung."""
    return "_".join((DOMAIN, source, *map(str, rounded_location(lat, lon))))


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


def _previous_day_start(day_start: datetime) -> datetime:
    """Lokale Mitternacht des Tages vor `day_start`.

    Datumsarithmetik statt −24 h: Der Vortag ist bei einer Zeitumstellung
    23 oder 25 Stunden lang.
    """
    return dt_util.start_of_local_day(
        dt_util.as_local(day_start).date() - timedelta(days=1)
    )


def _reset_deadline(day_start: datetime, deadline_minutes: int) -> datetime:
    """Zeitpunkt (UTC), ab dem die Summe des Tages vor `day_start` nicht mehr gilt."""
    return day_start.astimezone(timezone.utc) + timedelta(minutes=deadline_minutes)


def precipitation_day_is_current(
    day_start: datetime, now_utc: datetime, deadline_minutes: int
) -> bool:
    """Darf eine Tagessumme mit diesem `day_start` jetzt angezeigt werden?

    Ja für den laufenden lokalen Tag und, bis `deadline_minutes` nach
    Mitternacht, für den Vortag: So lange halten die Sensoren die Vortagssumme,
    weil deren letztes Intervall erst nach Mitternacht veröffentlicht wird (#101).
    """
    today_start = dt_util.start_of_local_day(dt_util.as_local(now_utc))
    if day_start == today_start:
        return True
    if day_start != _previous_day_start(today_start):
        return False
    return now_utc < _reset_deadline(today_start, deadline_minutes)


class PrecipitationTodayData(TypedDict):
    """Koordinatordaten für die tägliche Niederschlagssumme (TAWES oder INCA).

    `day_start` ist der Tag, zu dem `value` gehört. Kurz nach Mitternacht kann
    das noch der Vortag sein (gehaltene Vortagssumme, #101).

    `day_sums` und `has_rr` speisen den Gesamtzähler (#116): die gemessenen
    Summen beider Tage des Abrufs je lokalem Datum, unabhängig davon, was
    `value` gerade zeigt. `has_rr` ist False, wenn die Quelle keinen
    Niederschlag liefert (im Unterschied zu nur veralteten Werten).
    """

    value: float | None
    day_start: datetime
    available: bool
    last_valid_ts: datetime | None
    day_sums: dict[str, float | None]
    has_rr: bool


def _day_sums(
    reading: PrecipitationTodayReading,
    previous_day_start: datetime,
    day_start: datetime,
) -> dict[str, float | None]:
    """Gemessene Summen beider Tage je lokalem Datum (ISO).

    Ohne gültigen Messzeitpunkt None, auch wenn die Summe 0,0 ist: Kurz nach
    Mitternacht setzt INCA 0,0, ohne dass ein Wert veröffentlicht ist.
    """
    previous_ts = reading.get("previous_last_valid_ts")
    return {
        previous_day_start.date().isoformat(): (
            None if previous_ts is None else reading.get("previous_total")
        ),
        day_start.date().isoformat(): (
            None if reading["last_valid_ts"] is None else reading["total"]
        ),
    }


class _RetryMixin:
    """Fibonacci-Backoff-Retry für DataUpdateCoordinator-Subklassen.

    Erwartet, dass die Subklasse folgende Attribute setzt, bevor _retry_init()
    aufgerufen wird:
        self._last_good_data  – wird hier nicht initialisiert (Typ variiert)
        self.hass             – gesetzt durch DataUpdateCoordinator.__init__

    Der Cache überbrückt Fehler nur bis zum Höchstalter max_cache_age (ab dem
    letzten erfolgreichen Abruf). Danach liefert _retry_on_failure None, der
    Aufrufer wirft UpdateFailed und die Entitäten werden „nicht verfügbar".
    Die beschleunigten Retries laufen weiter. Sie beginnen auch ohne Cache, also
    schon nach dem ersten gescheiterten Abruf.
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
    # Klassenattribute, weil Tests Koordinatoren ohne __init__ bauen
    _retries_stopped: bool = False
    # True, wenn der nächste Fehler selbst zu melden ist: Home Assistant schweigt,
    # sobald last_update_success schon False ist.
    _report_failure: bool = False
    # Quelle, deren Ausfall gemeldet ist, solange der Cache ihn überbrückt
    _outage_label: str | None = None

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
        """Geplanten Retry-Timer **und** bereits gestarteten Refresh-Task abbrechen."""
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

    def stop_retries(self) -> None:
        """Retries abbrechen und keine neuen mehr planen (Entladen, Setup-Abbruch).

        Endgültig: Ein regulärer Abruf kann beim Entladen noch laufen und erst
        danach scheitern.
        """
        self._retries_stopped = True
        self._outage_label = None  # Ein später Erfolg meldet nichts mehr.
        self._cancel_pending_retry()

    def _reset_retry_state(self) -> None:
        """Fehlerphase beenden: geplante Retries abbrechen, Zähler und Merker zurück."""
        self._cancel_pending_retry()
        self._retry_step = 0
        self._serving_cache = False
        self._expiry_logged = False
        self._report_failure = False
        self._outage_label = None

    def _retry_on_success(self, data: Any) -> Any:
        """Daten cachen, Retry-Zähler zurücksetzen, geplante Retries abbrechen."""
        if self._outage_label is not None:
            _LOGGER.info("%s wieder erreichbar", self._outage_label)
        self._reset_retry_state()
        self._last_good_data = data
        self._last_good_time = _monotonic()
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

        # Das Alter allein genügt nicht: INCA-Istwerte und Regen-Nowcast messen es an
        # der Modellzeit, die ein Verwerfen des Caches übersteht.
        has_cache = self._last_good_data is not None
        expired = self._cache_expired()
        self._serving_cache = has_cache and not expired
        cached = self._last_good_data if self._serving_cache else None

        # Nach dem Entladen und während HA-Shutdown keinen Retry mehr planen —
        # sonst läuft der Refresh auf einem zerstörten Coordinator.
        if self._retries_stopped or self.hass.state == CoreState.stopping:
            return cached

        delay = _RETRY_INTERVALS[self._retry_step]
        self._retry_step = min(self._retry_step + 1, len(_RETRY_INTERVALS) - 1)
        if not has_cache:
            # Sonst nur Debug: Den Fehler selbst meldet schon Home Assistant.
            log = _LOGGER.warning if self._report_failure else _LOGGER.debug
            self._report_failure = False
            self._outage_label = None  # Das Ende meldet Home Assistant.
            log(
                "%s nicht erreichbar, noch keine Daten zum Überbrücken (Retry in %d min): %s",
                label, delay, describe_error(err),
            )
        elif expired:
            log = _LOGGER.debug if self._expiry_logged else _LOGGER.warning
            self._expiry_logged = True
            self._outage_label = None  # Das Ende meldet jetzt Home Assistant.
            log(
                "%s nicht erreichbar, letzte Daten älter als %d min, Cache "
                "abgelaufen (Retry in %d min): %s",
                label, int(self._max_cache_age.total_seconds() // 60), delay,
                describe_error(err),
            )
        else:
            log = _LOGGER.warning if self._outage_label is None else _LOGGER.debug
            self._outage_label = label
            log(
                "%s nicht erreichbar, verwende letzte bekannte Daten (Retry in %d min): %s",
                label, delay, describe_error(err),
            )

        # @callback ist Pflicht: ohne Markierung führt HA den Timer-Callback im
        # Executor-Thread aus, und das Anlegen des Tasks wirft dort RuntimeError (#53).
        @callback
        def _trigger_retry(_now: Any) -> None:
            """Timer-Callback: Refresh als trackbaren Task starten.

            Als Hintergrund-Task: Ein Abruf kann mit zweiter Anfrage 2 Minuten
            dauern und hielte sonst den Start von Home Assistant auf.
            """
            self._cancel_retry = None
            if self._retries_stopped:
                return
            self._pending_retry_task = self.hass.async_create_background_task(
                self.async_refresh(), name=f"{DOMAIN} Retry {label}"
            )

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

    Tageswechsel (#101): Ein Wert deckt das Intervall ab, das an seinem
    Zeitstempel endet, und erscheint erst danach. Das letzte Intervall eines
    Tages (Zeitstempel = lokale Mitternacht) kommt also nach Mitternacht.
    Jeder Abruf reicht deshalb bis zur Mitternacht des Vortags zurück und
    liefert zwei Summen. Nach Mitternacht bleibt die Vortagssumme mit dem
    alten `day_start` stehen, bis sie vollständig ist und einmal so gemeldet
    wurde, längstens bis zur Frist `reset_deadline_minutes`.
    """

    _source_label = "GeoSphere Niederschlag heute"
    _error_translation_key = "precipitation_today_api_error"
    # Minuten nach lokaler Mitternacht, nach denen auch ohne das letzte
    # Intervall des Vortags zurückgesetzt wird. Öffentlich, weil der Sensor
    # damit prüft, ob eine Vortagssumme noch gilt.
    reset_deadline_minutes: int = PRECIPITATION_TODAY_RESET_DEADLINE
    # Summe eines Tages, für den die Quelle noch nichts veröffentlicht hat
    _empty_day_total: float | None = None
    # `day_start` des Tageswechsels, für den die Fristwarnung schon geschrieben
    # wurde. Klassenattribut, weil Tests Koordinatoren ohne __init__ bauen.
    _deadline_warned_day: datetime | None = None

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
        self._cancel_reset_listener: CALLBACK_TYPE | None = None
        self._missing_rr_logged: bool = False

    @property
    def source_id(self) -> str:
        """Kennung der Quelle; der Gesamtzähler beginnt bei Wechsel neu."""
        return f"tawes:{self.station_id}"

    def start_reset_listener(self) -> None:
        """Timer für die Rücksetzfrist starten (erst nach erfolgreichem Setup, idempotent).

        Um Mitternacht passiert nichts mehr: Die Vortagssumme soll stehen
        bleiben. Der Timer feuert zur Frist und holt neue Daten, falls dann
        noch die Vortagssumme gemeldet ist. Ohne ihn bliebe sie bis zum
        nächsten regulären Abruf stehen (bis zu ein Abrufintervall zu lang).
        Die Uhrzeit ist Ortszeit; ob die Frist erreicht ist, entscheidet
        der Abruf selbst.
        """
        if self._cancel_reset_listener is not None:
            return

        @callback
        def _on_deadline(_now: datetime) -> None:
            """Zur Frist neu abrufen, solange noch die Vortagssumme gemeldet ist."""
            data: PrecipitationTodayData | None = getattr(self, "data", None)
            _now_utc, today_start = _current_day_bounds()
            if data is None or data["day_start"] == today_start:
                return
            self.hass.async_create_task(self.async_refresh())

        hour, minute = divmod(self.reset_deadline_minutes, 60)
        self._cancel_reset_listener = async_track_time_change(
            self.hass, _on_deadline, hour=hour, minute=minute, second=0
        )

    def cancel_reset_listener(self) -> None:
        """Timer für die Rücksetzfrist beim Unload abmelden (idempotent)."""
        if self._cancel_reset_listener is not None:
            self._cancel_reset_listener()
            self._cancel_reset_listener = None

    def _cache_expired(self) -> bool:
        """Cache gilt nur für den laufenden Tag, für den Vortag bis zur
        Rücksetzfrist, und nie bei veralteten Messwerten."""
        if super()._cache_expired():
            return True
        if self._last_good_data is None:
            return True
        now_utc, _today_start = _current_day_bounds()
        cached_day_start = self._last_good_data["day_start"]
        if not precipitation_day_is_current(
            cached_day_start, now_utc, self.reset_deadline_minutes
        ):
            return True
        if not self._last_good_data["available"]:
            return True
        last_valid_ts = self._last_good_data["last_valid_ts"]
        if last_valid_ts is None:
            return True
        return (now_utc - last_valid_ts) > self._max_cache_age

    async def _fetch_reading(
        self, previous_day_start: datetime, day_start: datetime, now_utc: datetime
    ) -> PrecipitationTodayReading:
        """Summen des Vortags und seit `day_start` in einem Abruf holen."""
        return await self._api.get_precipitation_today(
            self.station_id, day_start, now_utc, previous_start=previous_day_start
        )

    def _log_missing_rr(self) -> None:
        _LOGGER.info(
            "TAWES-Station %s liefert keinen Niederschlagsparameter (RR) — "
            "Sensor 'Niederschlag heute' bleibt nicht verfügbar",
            self.station_id,
        )

    def _warn_incomplete_previous_day(
        self, previous_day_start: datetime, day_start: datetime
    ) -> None:
        """Einmal je Tageswechsel warnen, wenn die Frist die Vortagssumme kappt.

        Läuft die Frist ab, bevor die vollständige Vortagssumme gemeldet
        wurde, wechselt der Sensor trotzdem auf den neuen Tag. Ein später
        erscheinendes letztes Intervall wird nicht mehr gebucht; die
        Vortagssumme in der Statistik bleibt um dieses Intervall zu klein.
        Nur Protokoll, das Verhalten des Sensors ändert sich nicht.
        """
        last = self._last_good_data
        if last is None or last["day_start"] != previous_day_start:
            return  # nichts vom Vortag gemeldet (Neustart) oder schon gewechselt
        if not last["available"] or last["value"] is None:
            return  # Quelle war ausgefallen: keine Summe, die zu kurz bliebe
        last_valid_ts = last["last_valid_ts"]
        if last_valid_ts is not None and last_valid_ts >= day_start:
            # Gemeldete Summe enthält das Intervall bis Mitternacht, ist also
            # vollständig. Unabhängig von `reading`, weil der Mitternachtswert
            # aus einer späteren Antwort wieder verschwinden kann.
            return
        # Absicherung; im normalen Ablauf verhindert schon der Wechsel von
        # `_last_good_data` auf den neuen Tag eine zweite Warnung.
        if self._deadline_warned_day == day_start:
            return
        self._deadline_warned_day = day_start
        _LOGGER.warning(
            "%s (%s): Rücksetzfrist von %d min nach Mitternacht abgelaufen, "
            "ohne dass das letzte Intervall des Vortags gemeldet wurde. "
            "Wechsel auf den neuen Tag; die Vortagssumme bleibt unvollständig "
            "bei %s mm",
            self._source_label,
            getattr(self, "name", "?"),
            self.reset_deadline_minutes,
            last["value"],
        )

    def _held_previous_day(
        self,
        reading: PrecipitationTodayReading,
        previous_day_start: datetime,
        day_start: datetime,
        now_utc: datetime,
        day_sums: dict[str, float | None],
    ) -> PrecipitationTodayData | None:
        """Vortagssumme, solange sie noch gemeldet werden soll, sonst None.

        Gehalten wird, bis das letzte Intervall des Vortags veröffentlicht ist,
        längstens bis zur Frist. Zurückgesetzt wird erst, nachdem die
        vollständige Summe einmal gemeldet wurde: Die Langzeitstatistik
        schließt einen Zyklus mit dem letzten gemeldeten Zustand ab. Brächte
        derselbe Abruf das letzte Intervall und den Wechsel, ginge es verloren.
        Außerdem braucht der Wechsel einen Wert für den neuen Tag.
        """
        if now_utc >= _reset_deadline(day_start, self.reset_deadline_minutes):
            self._warn_incomplete_previous_day(previous_day_start, day_start)
            return None
        previous_total = reading.get("previous_total")
        previous_ts = reading.get("previous_last_valid_ts")
        if previous_total is None or previous_ts is None:
            return None  # kein Vortag vorhanden (z. B. erster Tag der Quelle)
        last = self._last_good_data
        if last is not None and last["day_start"] == day_start:
            # Bereits zurückgesetzt: nie zurück zum Vortag, auch wenn der
            # Mitternachtswert später wieder aus der Antwort verschwindet.
            return None
        if (now_utc - previous_ts) > self._max_cache_age:
            return None  # Quelle veraltet → regulärer Pfad meldet das
        if reading.get("previous_complete"):
            if last is None:
                # Erster Abruf nach einem Start: Unbekannt, ob vor dem Neustart
                # schon zurückgesetzt wurde. Die Vortagssumme dann noch einmal
                # zu melden, zählte in der Statistik den ganzen Vortag doppelt.
                return None
            already_reported = (
                last["day_start"] == previous_day_start
                and last["available"]
                and last["value"] == previous_total
            )
            # Solange der neue Tag noch keinen Wert hat (TAWES: bis der
            # 00:10-Wert da ist), bleibt die Vortagssumme stehen statt „unknown“.
            if already_reported and reading["total"] is not None:
                return None
        return {
            "value": previous_total,
            "day_start": previous_day_start,
            "available": True,
            "last_valid_ts": previous_ts,
            "day_sums": day_sums,
            "has_rr": True,
        }

    async def _async_update_data(self) -> PrecipitationTodayData:
        now_utc, day_start = _current_day_bounds()
        previous_day_start = _previous_day_start(day_start)
        try:
            reading = await self._fetch_reading(previous_day_start, day_start, now_utc)
        except GeoSphereApiError as err:
            cached = self._retry_on_failure(self._source_label, err)
            if cached is not None:
                return cast("PrecipitationTodayData", cached)
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key=self._error_translation_key,
                translation_placeholders={"error": str(err)},
            ) from err

        # Letzten gültigen Messzeitpunkt über beide Tagesfenster sichern, bevor ein
        # Mitternachtsübertritt `reading` auf das neue Tagespaar umschreibt.
        fallback_ts = reading["last_valid_ts"] or reading.get("previous_last_valid_ts")

        # Post-Request-Prüfung: Lief der Request über Mitternacht hinweg, ist
        # seine Tagessumme inzwischen die (noch unvollständige) Vortagssumme.
        post_now_utc, post_day_start = _current_day_bounds()
        if post_day_start != day_start:
            reading = {
                "has_rr": reading["has_rr"],
                "total": self._empty_day_total,
                "last_valid_ts": None,
                "previous_total": reading["total"],
                "previous_last_valid_ts": reading["last_valid_ts"],
                "previous_complete": False,
            }
            previous_day_start, day_start, now_utc = day_start, post_day_start, post_now_utc

        result: PrecipitationTodayData
        if not reading["has_rr"]:
            if not self._missing_rr_logged:
                self._log_missing_rr()
                self._missing_rr_logged = True
            result = {
                "value": None,
                "day_start": day_start,
                "available": False,
                "last_valid_ts": None,
                "day_sums": {},
                "has_rr": False,
            }
            self._retry_on_success(result)
            return result

        self._missing_rr_logged = False
        day_sums = _day_sums(reading, previous_day_start, day_start)
        held = self._held_previous_day(
            reading, previous_day_start, day_start, now_utc, day_sums
        )
        if held is not None:
            self._retry_on_success(held)
            return held

        last_valid_ts = (
            reading["last_valid_ts"]
            or reading.get("previous_last_valid_ts")
            or fallback_ts
        )
        # Frische über beide Tagesfenster prüfen: Ohne gültigen Messzeitpunkt
        # fehlt der Frischenachweis (z. B. Ausfall > 24 h) → nicht verfügbar.
        is_stale = (
            last_valid_ts is None
            or (now_utc - last_valid_ts) > self._max_cache_age
        )
        result = {
            "value": None if is_stale else reading["total"],
            "day_start": day_start,
            "available": not is_stale,
            "last_valid_ts": last_valid_ts,
            "day_sums": day_sums,
            "has_rr": True,
        }
        self._retry_on_success(result)
        return result


class IncaDomainMixin:
    """Weitere Abrufe nach einer eindeutigen Gebietsantwort unterbinden.

    Gilt für alle Datensätze mit begrenztem Gebiet, nicht nur für INCA.
    """

    _out_of_domain = False
    # Name des Datensatzes in den Meldungen
    _domain_label = "INCA"

    if TYPE_CHECKING:
        update_interval: timedelta | None
        last_update_success: bool
        _serving_cache: bool

        def async_update_listeners(self) -> None: ...
        def _cancel_pending_retry(self) -> None: ...

    @property
    def out_of_domain(self) -> bool:
        return self._out_of_domain

    @property
    def _outside_message(self) -> str:
        return f"Standort außerhalb des {self._domain_label}-Gebiets"

    @contextmanager
    def _inca_request(self) -> Iterator[None]:
        """Vor der allgemeinen API-Fehlerbehandlung in UpdateFailed übersetzen."""
        if self._out_of_domain:
            raise UpdateFailed(self._outside_message)
        try:
            yield
        except GeoSphereApiError as err:
            if self._out_of_domain:
                raise UpdateFailed(self._outside_message) from err
            if not isinstance(err, GeoSphereOutOfDomainError):
                raise
            self._out_of_domain = True
            self.update_interval = None
            self._serving_cache = False
            self._cancel_pending_retry()
            if self.last_update_success:
                # HA protokolliert sonst zusätzlich einen generischen Fehler.
                self.last_update_success = False
            else:
                # Bei zwei Fehlern in Folge informiert HA die Listener nicht.
                # Der Gesamtzähler war beim vorigen, temporären Ausfall noch verfügbar.
                self.async_update_listeners()
            _LOGGER.warning(
                "%s, keine weiteren Abrufe bis zum Neuladen des Eintrags: %s",
                self._outside_message, describe_error(err),
            )
            raise UpdateFailed(str(err)) from err
        # HA 2025.4 (Mindestversion) sperrt parallele Abrufe nicht: Das
        # Ergebnis eines noch laufenden Abrufs gilt nach dem Ausschluss nicht mehr.
        if self._out_of_domain:
            raise UpdateFailed(self._outside_message)


class GeoSpherePrecipitationLocationCoordinator(
    IncaDomainMixin, GeoSpherePrecipitationTodayCoordinator
):
    """Niederschlagssumme seit lokaler Mitternacht an den Koordinaten (INCA-Analyse).

    INCA liefert Stundensummen, die erst einige Zeit nach der vollen Stunde
    erscheinen (v2 meist nach 28–38 min). Die Stunde, die um
    Mitternacht endet, erscheint deshalb erst nach dem Tageswechsel; bis dahin
    (längstens INCA_RESET_DEADLINE) bleibt die Vortagssumme stehen.
    """

    _source_label = "GeoSphere INCA-Niederschlag heute"
    _error_translation_key = "precipitation_location_api_error"
    reset_deadline_minutes = INCA_RESET_DEADLINE
    # Vor der ersten veröffentlichten Stunde ist die Tagessumme 0,0
    _empty_day_total = 0.0

    @property
    def source_id(self) -> str:
        """Koordinaten wie an die API gesendet."""
        return f"inca:{self.lat},{self.lon}"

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
            name=_location_name("precipitation_location", lat, lon),
            update_interval=timedelta(minutes=INCA_UPDATE_INTERVAL),
        )
        self._retry_init(INCA_MAX_CACHE_AGE)
        self._cancel_reset_listener: CALLBACK_TYPE | None = None
        self._missing_rr_logged: bool = False

    async def _fetch_reading(
        self, previous_day_start: datetime, day_start: datetime, now_utc: datetime
    ) -> PrecipitationTodayReading:
        with self._inca_request():
            return await self._api.get_precipitation_today_location(
                self.lat, self.lon, day_start, now_utc, previous_start=previous_day_start
            )

    def _log_missing_rr(self) -> None:
        _LOGGER.info(
            "INCA-Analyse liefert für %s, %s keinen Niederschlag (%s) — "
            "Sensor 'Niederschlag heute (Standort)' bleibt nicht verfügbar",
            *rounded_location(self.lat, self.lon), INCA_PRECIPITATION_PARAM,
        )


class GeoSphereLocationCurrentCoordinator(
    IncaDomainMixin, _RetryMixin, DataUpdateCoordinator[dict[str, Any]]
):
    """Istwerte an den Koordinaten aus der INCA-Analyse (#113).

    Liefert denselben Datensatz wie GeoSphereCurrentCoordinator (TAWES-Namen
    und -Einheiten). Die Altersgrenze zählt ab dem Zeitstempel der Analyse,
    nicht ab dem Abruf. Jeder Lauf endet in einem von drei Zuständen:

    - frisch: Datensatz liefern und cachen
    - veraltet: Die API hat geantwortet, aber die Analyse ist zu alt oder das
      Zeitfenster leer. Leerer Datensatz, keine beschleunigten Retries.
    - fehlgeschlagen: Cache bis zur Altersgrenze, danach UpdateFailed.
    """

    # Klassenattribute, weil Tests Koordinatoren ohne __init__ bauen.
    # Zeitstempel der zuletzt empfangenen Analyse; übersteht leere und
    # fehlgeschlagene Läufe.
    analysis_time: datetime | None = None
    # Warnung für die laufende Phase ohne frische Analyse schon geschrieben
    _stale_logged: bool = False

    def __init__(self, hass: HomeAssistant, lat: float, lon: float) -> None:
        self.lat = lat
        self.lon = lon
        self._api = GeoSphereApi(async_get_clientsession(hass))
        self._last_good_data: dict[str, Any] | None = None
        super().__init__(
            hass,
            _LOGGER,
            name=_location_name("location_current", lat, lon),
            update_interval=timedelta(minutes=INCA_UPDATE_INTERVAL),
        )
        self._retry_init(INCA_MAX_CACHE_AGE)

    def _cache_expired(self) -> bool:
        """Alter der Analyse prüfen, nicht das des Abrufs."""
        return (
            self.analysis_time is None
            or dt_util.utcnow() - self.analysis_time > self._max_cache_age
        )

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            with self._inca_request():
                reading = await self._api.get_current_location(
                    self.lat, self.lon, dt_util.utcnow()
                )
        except GeoSphereApiError as err:
            cached = self._retry_on_failure("GeoSphere INCA-Analyse", err)
            if cached is not None:
                return cast("dict[str, Any]", cached)
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="location_current_api_error",
                translation_placeholders={"error": str(err)},
            ) from err

        stale_reason: str | None = None
        if reading["analysis_time"] is None:
            stale_reason = "Antwort ohne Analyse"
        else:
            self.analysis_time = reading["analysis_time"]
            if self._cache_expired():
                stale_reason = (
                    f"Analyse von {self.analysis_time} ist älter als "
                    f"{int(self._max_cache_age.total_seconds() // 60)} min"
                )
        if stale_reason is not None:
            if not self._stale_logged:
                self._stale_logged = True
                _LOGGER.warning(
                    "INCA-Istwerte für %s, %s nicht verfügbar: %s",
                    *rounded_location(self.lat, self.lon), stale_reason,
                )
            # Die API ist erreichbar, brauchbare Daten kamen aber nicht: Die
            # Fehlerphase endet, der Zeitpunkt der letzten guten Daten bleibt.
            # Schnelle Retries gibt es erst wieder nach einem gescheiterten Abruf.
            self._reset_retry_state()
            self._last_good_data = None
            return {}

        self._stale_logged = False
        self._retry_on_success(reading["record"])
        return reading["record"]


class GeoSphereRainNowcastCoordinator(
    IncaDomainMixin, _RetryMixin, DataUpdateCoordinator[list[RainStep]]
):
    """Regen-Nowcast an den Koordinaten (#131), unabhängig von den Vorhersagemodellen.

    Die Altersgrenze zählt ab dem Beginn des Modelllaufs. Zustände je Abruf wie
    beim GeoSphereLocationCurrentCoordinator: frisch, veraltet (leere Liste,
    keine beschleunigten Retries) oder fehlgeschlagen (Cache bis zur Grenze).
    """

    _domain_label = "Nowcast"

    # Klassenattribute, weil Tests Koordinatoren ohne __init__ bauen.
    # Beginn des neuesten angenommenen Laufs; übersteht veraltete und
    # fehlgeschlagene Abrufe und wird nie kleiner.
    reference_time: datetime | None = None
    _stale_logged: bool = False
    _cancel_quarter_listener: CALLBACK_TYPE | None = None

    def __init__(self, hass: HomeAssistant, lat: float, lon: float) -> None:
        self.lat = lat
        self.lon = lon
        self._api = GeoSphereApi(async_get_clientsession(hass))
        self._last_good_data: list[RainStep] | None = None
        super().__init__(
            hass,
            _LOGGER,
            name=_location_name("rain_nowcast", lat, lon),
            update_interval=timedelta(minutes=RAIN_NOWCAST_UPDATE_INTERVAL),
        )
        self._retry_init(RAIN_NOWCAST_MAX_CACHE_AGE)

    def _cache_expired(self) -> bool:
        """Alter des Laufs prüfen, nicht das des Abrufs."""
        return (
            self.reference_time is None
            or dt_util.utcnow() - self.reference_time >= self._max_cache_age
        )

    @property
    def usable(self) -> bool:
        """Sind die Daten auch jetzt noch gültig (Gebiet und Alter des Laufs)?

        Die Entitäten fragen das bei jeder Neuberechnung. Ein Lauf läuft so auch
        zwischen zwei Abrufen ab.
        """
        return not self.out_of_domain and not self._cache_expired()

    @property
    def outlook(self) -> RainOutlook:
        """Ergebnisse zum jetzigen Zeitpunkt."""
        return rain_outlook(self.data or [], dt_util.utcnow())

    def start_quarter_listener(self) -> None:
        """Entitäten zu jeder Viertelstunde neu berechnen (ohne Abruf, idempotent).

        Dann beginnt ein neuer Schritt, und ein Lauf kann seine Altersgrenze
        erreichen. Der Abruf selbst läuft in einem eigenen Takt.
        """
        if self._cancel_quarter_listener is not None:
            return

        @callback
        def _on_quarter(_now: datetime) -> None:
            self.async_update_listeners()

        self._cancel_quarter_listener = async_track_time_change(
            self.hass, _on_quarter, minute=[0, 15, 30, 45], second=0
        )

    def cancel_quarter_listener(self) -> None:
        """Viertelstunden-Timer beim Unload abmelden (idempotent)."""
        if self._cancel_quarter_listener is not None:
            self._cancel_quarter_listener()
            self._cancel_quarter_listener = None

    async def _async_update_data(self) -> list[RainStep]:
        try:
            with self._inca_request():
                reading = await self._api.get_rain_nowcast(
                    self.lat, self.lon, dt_util.utcnow()
                )
        except GeoSphereApiError as err:
            cached = self._retry_on_failure("GeoSphere Regen-Nowcast", err)
            if cached is not None:
                return cast("list[RainStep]", cached)
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="rain_nowcast_api_error",
                translation_placeholders={"error": str(err)},
            ) from err

        superseded = (
            self.reference_time is not None
            and reading["reference_time"] < self.reference_time
        )
        if not superseded:
            self.reference_time = reading["reference_time"]

        if self._cache_expired():
            if not self._stale_logged:
                self._stale_logged = True
                _LOGGER.warning(
                    "Regen-Nowcast für %s, %s nicht verfügbar: Lauf von %s ist "
                    "mindestens %d min alt",
                    *rounded_location(self.lat, self.lon), self.reference_time,
                    int(self._max_cache_age.total_seconds() // 60),
                )
            # Wie bei INCA: Die API ist erreichbar, liefert aber nichts Brauchbares.
            self._reset_retry_state()
            self._last_good_data = None
            return []

        self._stale_logged = False
        if superseded:
            # Ein älterer Lauf verdrängt den neueren nicht und verlängert ihn nicht
            _LOGGER.debug(
                "Älteren Nowcast-Lauf %s verworfen, %s gilt weiter",
                reading["reference_time"], self.reference_time,
            )
            self._reset_retry_state()
            return self._last_good_data or []
        self._retry_on_success(reading["steps"])
        return reading["steps"]


# Marker: Stationsreihe wurde in diesem Lauf noch nicht abgerufen
_NOT_FETCHED: Any = object()


class GeoSphereForecastCoordinator(_RetryMixin, DataUpdateCoordinator[list[dict[str, Any]]]):
    """Koordinator für die Vorhersagen (NWP, Ensemble, Nowcast).

    Mit station_point (Angleichung an TAWES, #92) holt er zusätzlich die
    Vorhersage desselben Modells am Stationspunkt und hält sie in
    station_forecast. Scheitert nur dieser Zusatzabruf, bleibt die Haupt-
    vorhersage gültig und die letzte Stationsreihe bis zum Höchstalter des
    Modells (_max_cache_age) erhalten; danach verfällt sie, damit veraltete
    Modellstände keine neue Vorhersage verfälschen. Der Abruf wird beim
    nächsten TAWES-Update nachgeholt (async_retry_station_forecast).

    Mit history (NWP und Ensemble) reichen die Daten bis zur letzten Mitternacht
    zurück, soweit schon einmal abgerufen (#156).
    """

    # Klassenattribute, damit Koordinatoren ohne __init__ (Tests) sie auch haben
    _history: ForecastHistory | None = None
    _update_lock: asyncio.Lock | None = None
    # Stunde, die beim letzten Abruf lief; None beim Nowcast
    running_hour: datetime | None = None
    # Eigener Verweis: _pending_retry_task wird schon geleert, bevor der Abruf endet.
    _first_refresh_task: asyncio.Task[None] | None = None

    def __init__(
        self,
        hass: HomeAssistant,
        lat: float,
        lon: float,
        model: str = DEFAULT_FORECAST_MODEL,
        station_point: Callable[[], tuple[float, float] | None] | None = None,
        history: ForecastHistory | None = None,
    ) -> None:
        self.lat = lat
        self.lon = lon
        self.model = model
        self._station_point = station_point
        self._station_forecast: list[dict[str, Any]] | None = None
        self._station_forecast_time: float | None = None
        # True, wenn die Stationsreihe fehlt oder ihr letzter Abruf scheiterte
        self._station_forecast_stale: bool = False
        self._station_retry_running: bool = False
        self._api = GeoSphereApi(async_get_clientsession(hass))
        self._last_good_data: list[dict[str, Any]] | None = None
        is_nowcast = "nowcast" in model
        # Der Nowcast hat keine Tagesvorhersage und braucht nur die Zukunft.
        self._history = None if is_nowcast else history
        super().__init__(
            hass,
            _LOGGER,
            name=_location_name(f"forecast_{model}", lat, lon),
            update_interval=timedelta(
                minutes=NOWCAST_UPDATE_INTERVAL if is_nowcast else FORECAST_UPDATE_INTERVAL
            ),
        )
        self._retry_init(
            NOWCAST_MAX_CACHE_AGE if is_nowcast else FORECAST_MAX_CACHE_AGE
        )

    def _station_forecast_max_age(self) -> timedelta:
        """Höchstalter der Stationsreihe (identisch zum Cache-Limit des Modells)."""
        max_age = getattr(self, "_max_cache_age", None)
        if isinstance(max_age, timedelta):
            return max_age
        minutes = (
            NOWCAST_MAX_CACHE_AGE
            if "nowcast" in getattr(self, "model", "")
            else FORECAST_MAX_CACHE_AGE
        )
        return timedelta(minutes=minutes)

    def _station_forecast_expired(self) -> bool:
        """True, wenn die Stationsreihe kein gültiges Alter mehr hat."""
        fetched_at = getattr(self, "_station_forecast_time", None)
        if not isinstance(fetched_at, (int, float)):
            return True
        return (
            timedelta(seconds=_monotonic() - fetched_at)
            > self._station_forecast_max_age()
        )

    @property
    def station_forecast(self) -> list[dict[str, Any]] | None:
        """Vorhersage am Stationspunkt, oder None, wenn sie abgelaufen ist."""
        series: list[dict[str, Any]] | None = getattr(self, "_station_forecast", None)
        if series is None or self._station_forecast_expired():
            return None
        return series

    @station_forecast.setter
    def station_forecast(self, value: list[dict[str, Any]] | None) -> None:
        self._station_forecast = value
        self._station_forecast_time = None if value is None else _monotonic()

    async def async_first_refresh(self) -> None:
        """Erster Abruf bei der Einrichtung; wartet höchstens FORECAST_SETUP_WAIT (#167).

        Antwortet das Modell nicht rechtzeitig, läuft der Abruf im Hintergrund
        weiter, und die Entität ist bis dahin nicht verfügbar. stop_retries bricht
        ihn ab.
        """
        task = self.hass.async_create_background_task(
            self.async_refresh(), name=f"{DOMAIN} Erster Abruf {self.model}"
        )
        self._first_refresh_task = task
        _, pending = await asyncio.wait({task}, timeout=FORECAST_SETUP_WAIT)
        if pending:
            # Home Assistant beginnt mit True, auch ohne Daten.
            self.last_update_success = False
            self._report_failure = True

    @property
    def running_first_refresh(self) -> asyncio.Task[None] | None:
        """Der erste Abruf, solange er noch läuft."""
        task = self._first_refresh_task
        return None if task is None or task.done() else task

    def stop_retries(self) -> None:
        """Zusätzlich den ersten Abruf abbrechen, falls er noch läuft."""
        super().stop_retries()
        if self._first_refresh_task is not None:
            self._first_refresh_task.cancel()

    async def _async_update_data(self) -> list[dict[str, Any]]:
        """Abrufe nacheinander ausführen.

        HA 2025.4 sperrt parallele Abrufe nicht (Zeitplan und Retry). Eine
        verspätete Antwort aus einem älteren Lauf ersetzte sonst neuere Stunden,
        auch in der gespeicherten Reihe.
        """
        async with self._fetch_lock():
            return await self._async_fetch_forecast()

    def _fetch_lock(self) -> asyncio.Lock:
        """Sperre für alle Abrufe dieses Koordinators, auch der Stationsreihe."""
        if self._update_lock is None:
            self._update_lock = asyncio.Lock()
        return self._update_lock

    async def _async_fetch_forecast(self) -> list[dict[str, Any]]:
        # Die Stationsreihe läuft parallel zum Hauptabruf, damit sie die
        # Vorhersage nicht um einen zweiten Abruf (bis 30 s Timeout) verzögert.
        kind, point = self._station_target()
        series: Any = _NOT_FETCHED
        data: list[dict[str, Any]]
        history = self._history
        requested = dt_util.utcnow()
        start = day_start(local_day(requested)) if history is not None else None
        try:
            if kind == "fetch" and point is not None:
                station = asyncio.ensure_future(self._fetch_station_series(point))
                try:
                    data = await self._api.get_forecast(self.lat, self.lon, self.model, start)
                    series = await station
                finally:
                    station.cancel()  # Scheitert der Hauptabruf, liefe er sonst weiter.
            else:
                data = await self._api.get_forecast(self.lat, self.lon, self.model, start)
            if history is not None:
                # Neu bestimmt: Der Abruf kann über Mitternacht gelaufen sein.
                now = dt_util.utcnow()
                if not hours_from(data, now.replace(minute=0, second=0, microsecond=0)):
                    # Als Fehler, sonst verdrängte eine leere Antwort oder eine nur mit
                    # beendeten Stunden den Zwischenspeicher und die gespeicherte Reihe.
                    raise GeoSphereApiError("Antwort ohne laufende oder künftige Stunden")
                data = await history.async_merge(self.model, data, day_start(local_day(now)))
                self.running_hour = requested.replace(minute=0, second=0, microsecond=0)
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
                "Vorhersage am Stationspunkt (%s) nicht abrufbar: %s",
                self.model, describe_error(err),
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
            self._station_forecast = hours_from(data, self.running_hour)
            last_good_time = getattr(self, "_last_good_time", None)
            self._station_forecast_time = (
                float(last_good_time)
                if isinstance(last_good_time, (int, float))
                else _monotonic()
            )
            self._station_forecast_stale = False
        elif point is not None:
            if series is _NOT_FETCHED:
                series = await self._fetch_station_series(point)
            if series is None:
                self._station_forecast_stale = True
                if self._station_forecast_expired():
                    self.station_forecast = None
            else:
                self.station_forecast = series
                self._station_forecast_stale = False

    async def async_retry_station_forecast(self) -> None:
        """Fehlende Stationsreihe nachholen, ohne auf den nächsten regulären Abruf zu warten.

        Wird bei jedem TAWES-Update angestoßen (__init__.py). Tut nichts, solange
        die Reihe aktuell ist oder die Hauptvorhersage selbst nicht gültig ist.
        """
        if getattr(self, "_station_retry_running", False) or not self._station_retry_due():
            return
        self._station_retry_running = True
        try:
            async with self._fetch_lock():
                # Erneut prüfen: Der reguläre Abruf, auf den die Sperre gewartet hat,
                # kann die Reihe schon geholt haben.
                if not self._station_retry_due():
                    return
                had_station = getattr(self, "_station_forecast", None) is not None
                await self._update_station_forecast(self.data)
        finally:
            self._station_retry_running = False
        if self._retries_stopped:
            return
        if not self._station_forecast_stale or (
            had_station and getattr(self, "_station_forecast", None) is None
        ):
            self.async_update_listeners()

    def _station_retry_due(self) -> bool:
        return (
            not self._retries_stopped
            and getattr(self, "_station_forecast_stale", False)
            and self.last_update_success
            and self.data is not None
        )


class GeoSphereWarningsCoordinator(_RetryMixin, DataUpdateCoordinator[list[dict[str, Any]]]):
    """Koordinator für Wetterwarnungen (warnungen.zamg.at).

    Ein Einmal-Timer rechnet die Warnsensoren zum nächsten Beginn oder Ende einer
    Warnung neu (#138), ohne Abruf und auch während eines Ausfalls der API.
    """

    # Klassenattribute, damit Koordinatoren ohne __init__ (Tests) sie auch haben
    _cancel_boundary: CALLBACK_TYPE | None = None
    _boundary_active: bool = False
    _evaluation_time: float | None = None

    def __init__(self, hass: HomeAssistant, lat: float, lon: float) -> None:
        self.lat = lat
        self.lon = lon
        self._api = GeoSphereApi(async_get_clientsession(hass))
        self._last_good_data: list[dict[str, Any]] | None = None
        super().__init__(
            hass,
            _LOGGER,
            name=_location_name("warnings", lat, lon),
            update_interval=timedelta(minutes=WARNINGS_UPDATE_INTERVAL),
        )
        self._retry_init(WARNINGS_MAX_CACHE_AGE)

    @property
    def evaluation_time(self) -> float:
        """Zeitpunkt, für den die Sensoren rechnen (Unix-Sekunden).

        Während einer Benachrichtigung für alle Sensoren derselbe. Sonst könnten
        Wert und Attribute an einer Grenze auseinanderlaufen.
        """
        if self._evaluation_time is not None:
            return self._evaluation_time
        return dt_util.utcnow().timestamp()

    @callback
    def async_update_listeners(self) -> None:
        """Sensoren benachrichtigen und die nächste Grenze planen.

        Geplant wird ab dem Zeitpunkt vor der Benachrichtigung. Eine Grenze, die
        währenddessen verstreicht, löst dadurch sofort danach aus. `finally`,
        weil HA 2025.4 die Ausnahme eines Listeners durchreicht.
        """
        now = dt_util.utcnow().timestamp()
        self._evaluation_time = now
        try:
            super().async_update_listeners()
        finally:
            self._evaluation_time = None
            self._schedule_boundary(now)

    def start_boundary_listener(self) -> None:
        """Timer einschalten (idempotent) und einmal neu rechnen.

        Seit dem ersten Abruf kann schon eine Grenze verstrichen sein.
        """
        if self._boundary_active:
            return
        self._boundary_active = True
        self.async_update_listeners()

    def cancel_boundary_listener(self) -> None:
        """Timer beim Unload abmelden (idempotent).

        Ein noch laufender Abruf plant danach keinen neuen.
        """
        self._boundary_active = False
        self._clear_boundary()

    def _clear_boundary(self) -> None:
        if self._cancel_boundary is not None:
            self._cancel_boundary()
            self._cancel_boundary = None

    def _next_boundary(self, now: float) -> int | None:
        """Nächster Beginn oder nächstes Ende einer noch gültigen Warnung."""
        return min(
            (
                moment
                for w in self.data or []
                if w.get("end") is None or w["end"] > now
                for moment in (w.get("begin"), w.get("end"))
                if moment is not None and moment > now
            ),
            default=None,
        )

    def _schedule_boundary(self, now: float) -> None:
        self._clear_boundary()
        # Ohne gültige Daten sind die Sensoren nicht verfügbar. Der nächste
        # erfolgreiche Abruf plant wieder.
        if not self._boundary_active or not self.last_update_success:
            return
        boundary = self._next_boundary(now)
        if boundary is None:
            return

        # @callback ist Pflicht, sonst liefe der Timer im Executor-Thread (#53).
        @callback
        def _on_boundary(_now: datetime) -> None:
            self._cancel_boundary = None
            self.async_update_listeners()

        self._cancel_boundary = async_track_point_in_utc_time(
            self.hass, _on_boundary, datetime.fromtimestamp(boundary, timezone.utc)
        )

    async def _async_update_data(self) -> list[dict[str, Any]]:
        try:
            # Bei jedem Abruf gelesen: Die Sprache lässt sich im Betrieb umstellen.
            german = str(self.hass.config.language).split("-")[0] == "de"
            data = await self._api.get_warnings(self.lat, self.lon, "de" if german else "en")
            self._retry_on_success(data)
            return data
        except GeoSphereApiError as err:
            if isinstance(err, GeoSphereUnreadableWarningError):
                # Es gibt eine Warnung. Ein Cache ohne gültige Warnung wäre eine
                # falsche Entwarnung, dann lieber „nicht verfügbar“.
                now = dt_util.utcnow().timestamp()
                if not any(
                    w["end"] is None or w["end"] > now for w in self._last_good_data or []
                ):
                    self._last_good_data = None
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
            name=_location_name("air_quality", lat, lon),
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
            name=_location_name("open_meteo", lat, lon),
            update_interval=timedelta(minutes=OPEN_METEO_UPDATE_INTERVAL),
        )
        self._retry_init(OPEN_METEO_MAX_CACHE_AGE)

    async def _async_update_data(self) -> list[dict[str, Any]]:
        try:
            data = await fetch_open_meteo_daily(self._session, self.lat, self.lon)
            self._retry_on_success(data)
            return data
        except RESPONSE_ERRORS as err:
            cached = self._retry_on_failure("Open-Meteo", err)
            if cached is not None:
                return cast("list[dict[str, Any]]", cached)
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="open_meteo_api_error",
                translation_placeholders={"error": describe_error(err)},
            ) from None  # Die Ausnahme von aiohttp nennt die volle Adresse.
