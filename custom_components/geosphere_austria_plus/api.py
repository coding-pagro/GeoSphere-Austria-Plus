"""GeoSphere Austria DataHub API Client."""
from __future__ import annotations

import logging
import math
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Final, NotRequired, TypedDict
from urllib.parse import quote

import aiohttp

from .const import (
    API_BASE,
    INCA_CURRENT_PARAMS,
    INCA_CURRENT_WINDOW_HOURS,
    INCA_HUMIDITY_MAX,
    INCA_QUERY_LEAD_HOURS,
    INCA_RADIATION_MIN,
    INCA_PRECIPITATION_PARAM,
    INCA_RESOURCE,
    RAIN_NOWCAST_RESOURCE,
    TAWES_RESOURCE,
    TAWES_PARAMS,
    NWP_PARAMS,
    NWP_PARAM_MAP,
    NOWCAST_PARAMS,
    NOWCAST_PT_NO_PRECIPITATION,
    NOWCAST_PT_RAIN_AND_SNOW,
    NOWCAST_PT_SNOW,
    ENSEMBLE_PARAMS,
    ENSEMBLE_PARAM_MAP,
    V2_SHIFTED_KEYS,
    WARNINGS_API_BASE,
    CHEM_RESOURCE,
    CHEM_PARAMS,
)
from .rain_nowcast import STEP, RainStep, floor_to_step
from .request_limit import DATAHUB_LIMIT
from .wind import wind_direction_from_uv, wind_speed_from_uv

_LOGGER = logging.getLogger(__name__)

# Der DataHub antwortet zeitweise erst nach gut 30 s (gemessen: 31 s).
TIMEOUT = aiohttp.ClientTimeout(total=60)


# Was eine nicht erreichbare API oder eine fehlgeformte Antwort auslösen kann
RESPONSE_ERRORS = (
    aiohttp.ClientError,
    OSError,  # auch TimeoutError; fromtimestamp bei manchen ungültigen Zeiten
    ValueError,
    TypeError,
    AttributeError,
    LookupError,
    OverflowError,
)

# Die Texte stammen auch von der API und können lang sein. Possessive Mengen (++)
# halten die Laufzeit linear.
_URL = re.compile(r"""https?://[^\s'"<>)\]]++""")
# Kodierte Zeichen, die in oder zwischen Zahlen stehen: Leerzeichen + , - . ;
_ENCODED = re.compile(r"%(20|2[BbCcDdEe]|3[Bb])")
_PRECISE_NUMBER = re.compile(
    # Uhrzeit: Nur Sekundenbruchteile und Zahlen hinter einem Komma werden gekürzt.
    r"(?P<time>\d{1,2}:\d{2}:\d{2}(?!\d|[eE]-\d)(?:\.\d++|(?:,[+-]?\d++(?!\.\d|[eE]-\d))+)?)"
    # Dezimalzahl, auch mit Exponent; keine IP-Adressen und dreiteiligen Versionen
    r"|(?<![\d.])[+-]?\d++\.(?P<decimals>\d++)(?P<exponent>[eE][+-]?\d++)?(?!\.?\d)"
    # Dezimalkomma, auch mehrere Zahlen hintereinander; keine Listen von Stationsnummern
    r"|(?<![\d.])(?P<comma>\d{1,3}(?:,[+-]?\d++(?!\.\d|[eE]-\d))+)"
    # Ganzzahl mit negativem Exponenten; keine Kennungen
    r"|(?<![\w.-])[+-]?\d++[eE]-\d++(?![\w.]*\w|-)"
)


def _round_number(match: re.Match[str]) -> str:
    text = match[0]
    if match["time"] or match["comma"]:
        # „48,207,16,374“: Wo eine Zahl endet, ist nicht zu erkennen. Daher jede
        # Zifferngruppe hinter einem Komma kürzen, egal wozu sie gehört.
        return re.sub(r"([.,][+-]?\d\d)\d+", r"\1", text)
    if match["decimals"] and len(match["decimals"]) <= 2 and not match["exponent"]:
        return text
    value = float(text)
    # + 0.0 macht aus -0.0 eine 0.0
    return str(round(value, 2) + 0.0) if math.isfinite(value) else text


def redact_location(text: str) -> str:
    """Genaue Koordinaten aus einem Text für Log und Fehlermeldungen entfernen.

    Adressen verlieren ihre Abfrage, Zahlen behalten höchstens 2 Nachkommastellen
    (rund 1 km), wie in der Diagnose.
    """
    text = _URL.sub(lambda match: match[0].partition("?")[0], text)
    text = _ENCODED.sub(lambda match: chr(int(match[1], 16)), text)
    return _PRECISE_NUMBER.sub(_round_number, text)


def _warning_time(value: Any) -> int | None:
    """Beginn oder Ende einer Warnung; wirft, wenn es kein darstellbarer Zeitpunkt ist."""
    if value is None:
        return None
    moment = int(value)
    datetime.fromtimestamp(moment, timezone.utc)
    return moment


# Platzhalter: GeoSphere meldet eine Warnung, aber Plus kennt ihre Stufe nicht.
UNREADABLE_WARNING: Final[dict[str, Any]] = {"level": None, "begin": None, "end": None}


def _parse_warning(item: Any) -> dict[str, Any]:
    """Warnung normalisieren; wirft, wenn Stufe oder Zeiten nicht lesbar sind."""
    # Die Felder stehen unter properties. Die API-Beschreibung nennt sie direkt in
    # der Warnung, deshalb gilt auch diese Form.
    w = item.get("properties", item)
    raw_level = w["warnstufeid"]
    level = int(raw_level)
    if isinstance(raw_level, bool) or level < 1 or level != float(raw_level):
        # Stufe 0 hieße bei den Sensoren „Keine Warnung“.
        raise ValueError(f"unbekannte Warnstufe {raw_level}")
    type_id = w.get("warntypid")
    raw = w.get("rawinfo") or {}
    return {
        "id": w.get("warnid"),
        "type_id": type_id if isinstance(type_id, int) else str(type_id),
        "level": level,
        "begin": _warning_time(raw.get("start")),
        "end": _warning_time(raw.get("end")),
        # Texte können null sein, auf Englisch etwa die Empfehlungen.
        "text": w.get("text"),
        "effects": w.get("auswirkungen"),
        "recommendations": w.get("empfehlungen"),
        "reason": w.get("meteotext"),
    }


def _pollutant_series(values: Any) -> list[float | None]:
    """Stundenwerte eines Schadstoffs; einzelne dürfen fehlen."""
    if not isinstance(values, list) or not all(
        value is None
        or (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
        )
        for value in values
    ):
        raise TypeError("Schadstoffwerte sind keine Zahlenreihe")
    return values


class GeoSphereApiError(Exception):
    """Allgemeiner API-Fehler. Die Meldung enthält keine genauen Koordinaten.

    Mit ``from None`` auslösen: Home Assistant schreibt auf Debug-Stufe die ganze
    Ausnahmekette, und die Ausnahmen von aiohttp nennen die volle Adresse.
    """

    def __init__(self, message: str = "") -> None:
        super().__init__(redact_location(message))


class GeoSphereOutOfDomainError(GeoSphereApiError):
    """Der angefragte Punkt liegt außerhalb des Datensatzes."""


def _check_inca_bounds(detail: Any) -> None:
    """Nur die eindeutige räumliche 400-Meldung beendet das Polling."""
    number = r"[+-]?\d+(?:\.\d+)?"
    if isinstance(detail, str) and re.fullmatch(
        rf"Requested point {number}\s*,\s*{number} is outside of dataset bounds!?",
        detail.strip(),
    ):
        raise GeoSphereOutOfDomainError(detail)


def describe_error(err: BaseException) -> str:
    """Fehlertext für Meldungen, ohne genaue Koordinaten.

    Ein TimeoutError bringt selbst keinen Text mit.
    """
    if text := str(err):
        return redact_location(text)
    if isinstance(err, TimeoutError):
        return "Zeitüberschreitung"
    return type(err).__name__


class PrecipitationTodayReading(TypedDict):
    """Ergebnis des historischen RR-Abrufs für die Tagessumme.

    Die `previous_*`-Schlüssel gibt es nur, wenn der Abruf mit
    `previous_start` auch den Vortag abdeckt (#101). `previous_complete`
    heißt: Der Wert mit dem Zeitstempel genau auf `start` (lokale
    Mitternacht), also das letzte Intervall des Vortags, ist veröffentlicht.
    """

    has_rr: bool
    total: float | None
    last_valid_ts: datetime | None
    previous_total: NotRequired[float | None]
    previous_last_valid_ts: NotRequired[datetime | None]
    previous_complete: NotRequired[bool]


class LocationCurrentReading(TypedDict):
    """Istwerte an einem Punkt aus der INCA-Analyse (#113).

    `record` verwendet die TAWES-Namen und -Einheiten (TL, RF, TP, FF, DD, PRED,
    GLOW), damit dieselben Sensoren ihn lesen können. Alle Werte stammen aus der
    Stunde `analysis_time`. Ohne Daten ist `record` leer und `analysis_time` None.
    """

    analysis_time: datetime | None
    record: dict[str, Any]


class RainNowcastReading(TypedDict):
    """Niederschlag des Nowcasts an einem Punkt (#131)."""

    reference_time: datetime  # Beginn des Modelllaufs, UTC
    steps: list[RainStep]


def _parse_utc(text: str) -> datetime:
    """ISO-Zeitstempel der API nach UTC umrechnen (ohne Zone gilt UTC)."""
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _finite_at(series: Any, index: int) -> float | None:
    """Wert einer Parameterreihe, None wenn er fehlt oder keine endliche Zahl ist."""
    values = series.get("data") if isinstance(series, dict) else None
    if not isinstance(values, list) or index >= len(values):
        return None
    value = values[index]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _round1(value: float | None) -> float | None:
    # + 0.0 macht aus -0.0 eine 0.0
    return None if value is None else round(value, 1) + 0.0


def _inca_current_record(parameters: dict[str, Any], index: int) -> dict[str, Any]:
    """INCA-Werte einer Stunde in Namen und Einheiten der TAWES-Istwerte umrechnen."""
    humidity = _finite_at(parameters.get("2r"), index)
    if humidity is not None and not 0 <= humidity <= INCA_HUMIDITY_MAX:
        humidity = None
    radiation = _finite_at(parameters.get("ssrd"), index)
    if radiation is not None and radiation < INCA_RADIATION_MIN:
        radiation = None
    pressure = _finite_at(parameters.get("msl"), index)

    speed: float | None = None
    direction: int | None = None
    u = _finite_at(parameters.get("10u"), index)
    v = _finite_at(parameters.get("10v"), index)
    if u is not None and v is not None:
        speed = wind_speed_from_uv(u, v)
        if not math.isfinite(speed):
            speed = None
        if u or v:
            direction = round(wind_direction_from_uv(u, v)) % 360

    return {
        "TL": _round1(_finite_at(parameters.get("2t"), index)),
        "RF": None if humidity is None else min(round(humidity), 100),
        "TP": _round1(_finite_at(parameters.get("2d"), index)),
        "FF": _round1(speed),
        "DD": direction,
        "PRED": _round1(None if pressure is None else pressure / 100.0),
        "GLOW": None if radiation is None else max(round(radiation), 0),
    }


class GeoSphereApi:
    """Asynchroner Client für die GeoSphere Austria DataHub API."""

    def __init__(self, session: aiohttp.ClientSession) -> None:
        self._session = session
        self._unreadable_logged = False

    @asynccontextmanager
    async def _get(self, url: str) -> AsyncIterator[aiohttp.ClientResponse]:
        """Anfrage an den DataHub innerhalb seines Limits, nach 429 einmal wiederholt."""
        for _attempt in range(2):
            await DATAHUB_LIMIT.acquire()
            async with self._session.get(url, timeout=TIMEOUT) as resp:
                if resp.status == 429:
                    DATAHUB_LIMIT.block(resp.headers)
                    if _attempt == 0:
                        continue
                yield resp
                return

    # ------------------------------------------------------------------
    # Stationsliste
    # ------------------------------------------------------------------

    async def get_stations(self) -> list[dict[str, Any]]:
        """Gibt alle verfügbaren TAWES-Stationen zurück."""
        url = f"{API_BASE}/station/current/{TAWES_RESOURCE}/metadata"
        try:
            async with self._get(url) as resp:
                resp.raise_for_status()
                data = await resp.json(content_type=None)
            return [
                {
                    "id": str(station["id"]),
                    "name": station.get("name", str(station["id"])),
                    "lat": station.get("lat"),
                    "lon": station.get("lon"),
                    "altitude": station.get("altitude"),
                }
                for station in data.get("stations", [])
            ]
        except RESPONSE_ERRORS as err:
            raise GeoSphereApiError(
                f"Fehler beim Abrufen der Stationsliste: {describe_error(err)}"
            ) from None

    # ------------------------------------------------------------------
    # Aktuelle Messwerte (TAWES)
    # ------------------------------------------------------------------

    async def get_current(self, station_id: str) -> dict[str, Any]:
        """
        Aktuelle Messwerte einer Station abrufen.
        Gibt ein flaches Dict mit Parameternamen → Wert zurück.
        Nicht verfügbare Parameter werden automatisch aus der Anfrage entfernt.
        """
        params = TAWES_PARAMS
        for _attempt in range(2):
            url = (
                f"{API_BASE}/station/current/{TAWES_RESOURCE}"
                f"?parameters={params}&station_ids={quote(station_id, safe='')}&output_format=geojson"
            )
            try:
                async with self._get(url) as resp:
                    if resp.status == 400:
                        body = await resp.json(content_type=None)
                        detail = body.get("detail", "")
                        missing = self._extract_missing_params(detail)
                        if missing and _attempt == 0:
                            _LOGGER.debug(
                                "Station %s: Parameter %s nicht verfügbar, wird übersprungen",
                                station_id, redact_location(str(sorted(missing))),
                            )
                            params = ",".join(
                                p for p in params.split(",") if p not in missing
                            )
                            continue
                        raise GeoSphereApiError(
                            f"Fehler beim Abrufen aktueller Daten: HTTP 400 – {detail}"
                        )
                    resp.raise_for_status()
                    data = await resp.json(content_type=None)
                return self._parse_station_geojson(data, station_id)
            except RESPONSE_ERRORS as err:
                raise GeoSphereApiError(
                    f"Fehler beim Abrufen aktueller Daten: {describe_error(err)}"
                ) from None

        raise GeoSphereApiError(f"Fehler beim Abrufen aktueller Daten für Station {station_id}")

    # ------------------------------------------------------------------
    # Historischer TAWES-Niederschlag (Tagessumme)
    # ------------------------------------------------------------------

    async def get_precipitation_today(
        self,
        station_id: str,
        start: datetime,
        end: datetime,
        previous_start: datetime | None = None,
    ) -> PrecipitationTodayReading:
        """Historische 10-Minuten-RR-Werte einer TAWES-Station seit `start` summieren.

        Beide Grenzen der GeoSphere-API sind inklusiv; jeder RR-Wert deckt die
        10 Minuten vor seinem Zeitstempel ab. Daher werden clientseitig nur
        Zeitstempel mit ``start < ts <= end`` berücksichtigt (der 00:00-Wert
        gehört noch zum Vortag).

        Mit `previous_start` (lokale Mitternacht des Vortags) beginnt der
        Abruf dort, und das Ergebnis enthält zusätzlich die Summe des Vortags
        (``previous_start < ts <= start``) aus derselben Antwort.
        """
        start_utc = start.astimezone(timezone.utc)
        end_utc = end.astimezone(timezone.utc)
        if start_utc > end_utc:
            raise ValueError("start must not be after end")
        previous_start_utc = self._previous_start_utc(previous_start, start_utc)

        start_str = (previous_start_utc or start_utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        end_str = end_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
        url = (
            f"{API_BASE}/station/historical/{TAWES_RESOURCE}"
            f"?parameters=RR"
            f"&station_ids={quote(station_id, safe='')}"
            f"&start={start_str}"
            f"&end={end_str}"
            f"&output_format=geojson"
        )
        try:
            async with self._get(url) as resp:
                if resp.status == 400:
                    body = await resp.json(content_type=None)
                    raw_detail = body.get("detail", "") if isinstance(body, dict) else ""
                    detail = raw_detail if isinstance(raw_detail, str) else str(raw_detail)
                    missing = self._extract_missing_params(detail)
                    if "RR" in missing:
                        _LOGGER.debug(
                            "Station %s: Parameter RR im historischen TAWES-Datensatz nicht verfügbar",
                            station_id,
                        )
                        return {
                            "has_rr": False,
                            "total": None,
                            "last_valid_ts": None,
                        }
                    raise GeoSphereApiError(
                        f"Fehler beim Abrufen der Niederschlagssumme: HTTP 400 – {detail}"
                    )
                resp.raise_for_status()
                data = await resp.json(content_type=None)
            if not isinstance(data, dict):
                raise GeoSphereApiError(
                    "Fehler beim Abrufen der Niederschlagssumme: unerwartetes Antwortformat"
                )
            return self._parse_precipitation_history(
                data, start_utc, end_utc, previous_start_utc
            )
        except RESPONSE_ERRORS as err:
            raise GeoSphereApiError(
                f"Fehler beim Abrufen der Niederschlagssumme: {describe_error(err)}"
            ) from None

    async def get_precipitation_today_location(
        self,
        lat: float,
        lon: float,
        start: datetime,
        end: datetime,
        previous_start: datetime | None = None,
    ) -> PrecipitationTodayReading:
        """INCA-Stundensummen (INCA_PRECIPITATION_PARAM) an einem Punkt seit `start` summieren.

        Jeder Wert deckt die Stunde ab, die am Zeitstempel endet; gezählt
        werden daher Zeitstempel mit ``start < ts <= end``. Abgerufen wird ab
        INCA_QUERY_LEAD_HOURS vor `start`, damit die Antwort auch kurz nach
        Mitternacht Zeitstempel enthält.

        Mit `previous_start` (lokale Mitternacht des Vortags) beginnt der
        Abruf INCA_QUERY_LEAD_HOURS vor diesem Zeitpunkt, und das Ergebnis
        enthält zusätzlich die Summe des Vortags
        (``previous_start < ts <= start``) aus derselben Antwort.

        Ist seit `start` noch keine Stunde veröffentlicht, ist die Summe 0,0
        (bisher kein gemeldeter Niederschlag), nicht unbekannt. Ob die Daten
        zu alt sind, entscheidet der Koordinator über `last_valid_ts`.
        """
        start_utc = start.astimezone(timezone.utc)
        end_utc = end.astimezone(timezone.utc)
        if start_utc > end_utc:
            raise ValueError("start must not be after end")

        previous_start_utc = self._previous_start_utc(previous_start, start_utc)
        query_start = (previous_start_utc or start_utc) - timedelta(
            hours=INCA_QUERY_LEAD_HOURS
        )
        url = (
            f"{API_BASE}/timeseries/historical/{INCA_RESOURCE}"
            f"?parameters={INCA_PRECIPITATION_PARAM}"
            f"&lat_lon={lat},{lon}"
            f"&start={query_start.strftime('%Y-%m-%dT%H:%M:%SZ')}"
            f"&end={end_utc.strftime('%Y-%m-%dT%H:%M:%SZ')}"
            f"&output_format=geojson"
        )
        try:
            async with self._get(url) as resp:
                if resp.status == 400:
                    body = await resp.json(content_type=None)
                    detail = body.get("detail", "") if isinstance(body, dict) else ""
                    _check_inca_bounds(detail)
                    raise GeoSphereApiError(
                        f"Fehler beim Abrufen der INCA-Niederschlagssumme: HTTP 400 – {detail}"
                    )
                resp.raise_for_status()
                data = await resp.json(content_type=None)
            if not isinstance(data, dict):
                raise GeoSphereApiError(
                    "Fehler beim Abrufen der INCA-Niederschlagssumme: unerwartetes Antwortformat"
                )
            reading = self._parse_precipitation_history(
                data, start_utc, end_utc, previous_start_utc,
                param=INCA_PRECIPITATION_PARAM,
            )
            if (
                reading["has_rr"]
                and reading["total"] is None
                and not self._has_timestamp_in_window(data, start_utc, end_utc)
            ):
                reading["total"] = 0.0
            return reading
        except RESPONSE_ERRORS as err:
            raise GeoSphereApiError(
                f"Fehler beim Abrufen der INCA-Niederschlagssumme: {describe_error(err)}"
            ) from None

    async def get_current_location(
        self, lat: float, lon: float, now: datetime
    ) -> LocationCurrentReading:
        """Neueste INCA-Analyse an einem Punkt als Istwert-Datensatz (#113).

        Ein leeres Zeitfenster ist kein Fehler, sondern ein leerer Datensatz.
        Ob die Analyse zu alt ist, entscheidet der Koordinator.
        """
        end_utc = now.astimezone(timezone.utc)
        start_utc = end_utc - timedelta(hours=INCA_CURRENT_WINDOW_HOURS)
        url = (
            f"{API_BASE}/timeseries/historical/{INCA_RESOURCE}"
            f"?parameters={INCA_CURRENT_PARAMS}"
            f"&lat_lon={lat},{lon}"
            f"&start={start_utc.strftime('%Y-%m-%dT%H:%M:%SZ')}"
            f"&end={end_utc.strftime('%Y-%m-%dT%H:%M:%SZ')}"
            f"&output_format=geojson"
        )
        try:
            async with self._get(url) as resp:
                if resp.status == 400:
                    body = await resp.json(content_type=None)
                    detail = body.get("detail", "") if isinstance(body, dict) else ""
                    _check_inca_bounds(detail)
                    raise GeoSphereApiError(
                        f"Fehler beim Abrufen der INCA-Istwerte: HTTP 400 – {detail}"
                    )
                resp.raise_for_status()
                data = await resp.json(content_type=None)
            return self._parse_current_location(data, start_utc, end_utc)
        except RESPONSE_ERRORS as err:
            raise GeoSphereApiError(
                f"Fehler beim Abrufen der INCA-Istwerte: {describe_error(err)}"
            ) from None

    @staticmethod
    def _parse_current_location(
        data: Any, start_utc: datetime, end_utc: datetime
    ) -> LocationCurrentReading:
        """Neueste Stunde mit gültiger Temperatur wählen und umrechnen.

        Alle Werte stammen aus dieser einen Stunde. Eine Antwort ohne die
        erwartete Struktur wirft, damit sie nicht als leeres Fenster gilt.
        """
        timestamps, features = data["timestamps"], data["features"]
        if not isinstance(timestamps, list) or not isinstance(features, list):
            raise TypeError("unerwartetes Antwortformat")
        empty: LocationCurrentReading = {"analysis_time": None, "record": {}}
        if not timestamps:
            return empty
        parameters = features[0]["properties"]["parameters"]
        temperature = parameters["2t"]
        if not isinstance(temperature["data"], list):
            raise TypeError("unerwartetes Antwortformat")

        readable = False
        newest: tuple[datetime, int] | None = None
        for index, ts_str in enumerate(timestamps):
            try:
                ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                ts = ts.astimezone(timezone.utc)
            except (ValueError, TypeError, AttributeError, OverflowError):
                continue
            readable = True
            if not start_utc <= ts <= end_utc or _finite_at(temperature, index) is None:
                continue
            if newest is None or ts > newest[0]:
                newest = (ts, index)
        if not readable:
            raise ValueError("keine lesbaren Zeitstempel")
        if newest is None:
            return empty
        return {
            "analysis_time": newest[0],
            "record": _inca_current_record(parameters, newest[1]),
        }

    async def get_rain_nowcast(
        self, lat: float, lon: float, now: datetime
    ) -> RainNowcastReading:
        """Niederschlag je 15 Minuten für die nächsten 3 Stunden (#131).

        Bewusst getrennt von get_forecast: Dort wird ein fehlender Wert zu 0,0,
        hier bleibt er None.
        """
        url = (
            f"{API_BASE}/timeseries/forecast/{RAIN_NOWCAST_RESOURCE}"
            f"?parameters=rr&lat_lon={lat},{lon}&output_format=geojson"
        )
        try:
            async with self._get(url) as resp:
                if resp.status == 400:
                    body = await resp.json(content_type=None)
                    detail = body.get("detail", "") if isinstance(body, dict) else ""
                    _check_inca_bounds(detail)
                    raise GeoSphereApiError(
                        f"Fehler beim Abrufen des Regen-Nowcasts: HTTP 400 – {detail}"
                    )
                resp.raise_for_status()
                data = await resp.json(content_type=None)
            return self._parse_rain_nowcast(data, now)
        except RESPONSE_ERRORS as err:
            raise GeoSphereApiError(
                f"Fehler beim Abrufen des Regen-Nowcasts: {describe_error(err)}"
            ) from None

    @staticmethod
    def _parse_rain_nowcast(data: Any, now: datetime) -> RainNowcastReading:
        """Lauf und Schritte lesen; eine unbrauchbare Antwort wirft.

        Ein einzelner unlesbarer Zeitstempel oder Wert ist nur eine Lücke.
        """
        reference_time = _parse_utc(data["reference_time"])
        # Ein Lauf aus der Zukunft würde alle folgenden richtigen Läufe als
        # älter abweisen; einer neben dem Raster passt zu keinem Schritt.
        if reference_time - now > STEP or floor_to_step(reference_time) != reference_time:
            raise ValueError(f"unplausible Laufzeit {reference_time}")
        timestamps = data["timestamps"]
        series = data["features"][0]["properties"]["parameters"]["rr"]
        if not isinstance(timestamps, list) or not isinstance(series["data"], list):
            raise TypeError("unerwartetes Antwortformat")

        steps: list[RainStep] = []
        for index, text in enumerate(timestamps):
            try:
                timestamp = _parse_utc(text)
            except (ValueError, TypeError, OverflowError):
                continue
            rr = _finite_at(series, index)
            steps.append(RainStep(timestamp, None if rr is None or rr < 0 else rr))
        if not steps:
            raise ValueError("keine lesbaren Zeitstempel")
        return {"reference_time": reference_time, "steps": steps}

    @staticmethod
    def _previous_start_utc(
        previous_start: datetime | None, start_utc: datetime
    ) -> datetime | None:
        """`previous_start` nach UTC umrechnen und gegen `start` prüfen."""
        if previous_start is None:
            return None
        previous_start_utc = previous_start.astimezone(timezone.utc)
        if previous_start_utc > start_utc:
            raise ValueError("previous_start must not be after start")
        return previous_start_utc

    @staticmethod
    def _has_timestamp_in_window(
        data: dict[str, Any], start_utc: datetime, end_utc: datetime
    ) -> bool:
        """Enthält die Antwort einen Zeitstempel mit ``start < ts <= end``?"""
        for ts_str in data.get("timestamps", []):
            try:
                ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
            except (ValueError, TypeError, AttributeError):
                continue
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            if start_utc < ts <= end_utc:
                return True
        return False

    @staticmethod
    def _parse_precipitation_history(
        data: dict[str, Any],
        start_utc: datetime,
        end_utc: datetime,
        previous_start_utc: datetime | None = None,
        *,
        param: str = "RR",
    ) -> PrecipitationTodayReading:
        """GeoJSON-Antwort eines historischen Niederschlagsabrufs parsen und summieren.

        `param` ist der Name der Stundensumme in der Antwort: ``RR`` bei TAWES,
        INCA_PRECIPITATION_PARAM bei INCA.

        Summiert ``start < ts <= end`` und, falls `previous_start_utc` gesetzt
        ist, getrennt davon den Vortag ``previous_start < ts <= start``.
        """
        features = data.get("features", [])
        if not features:
            return {"has_rr": False, "total": None, "last_valid_ts": None}

        parameters = features[0].get("properties", {}).get("parameters", {})
        if param not in parameters:
            return {"has_rr": False, "total": None, "last_valid_ts": None}

        timestamps: list[str] = data.get("timestamps", [])
        raw_values: list[Any] = parameters[param].get("data", [])
        if timestamps and not raw_values:
            return {"has_rr": False, "total": None, "last_valid_ts": None}

        total = 0.0
        valid_count = 0
        last_valid_ts: datetime | None = None
        previous_total = 0.0
        previous_count = 0
        previous_last_valid_ts: datetime | None = None
        previous_complete = False

        for ts_str, value in zip(timestamps, raw_values):
            try:
                ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
            except (ValueError, TypeError):
                continue
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            else:
                ts = ts.astimezone(timezone.utc)

            in_current = start_utc < ts <= end_utc
            in_previous = (
                previous_start_utc is not None
                and previous_start_utc < ts <= start_utc
            )
            if not (in_current or in_previous):
                continue
            if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            if value < 0:
                continue

            if in_current:
                total += float(value)
                valid_count += 1
                if last_valid_ts is None or ts > last_valid_ts:
                    last_valid_ts = ts
            else:
                previous_total += float(value)
                previous_count += 1
                if previous_last_valid_ts is None or ts > previous_last_valid_ts:
                    previous_last_valid_ts = ts
                if ts == start_utc:
                    previous_complete = True

        reading: PrecipitationTodayReading = {
            "has_rr": True,
            "total": round(total, 1) if valid_count > 0 else None,
            "last_valid_ts": last_valid_ts,
        }
        if previous_start_utc is not None:
            reading["previous_total"] = (
                round(previous_total, 1) if previous_count > 0 else None
            )
            reading["previous_last_valid_ts"] = previous_last_valid_ts
            reading["previous_complete"] = previous_complete
        return reading

    @staticmethod
    def _normalize_v2_params(
        entries: list[dict[str, Any]], param_map: dict[str, str]
    ) -> list[dict[str, Any]]:
        """NWP-/Ensemble-v2-Parameter in interne Namen und Einheiten umwandeln.

        v2 nutzt GRIB-Kurznamen (2t, 10u, …), Ensemble zusätzlich das Suffix
        _p50. Durch die Umbenennung kann weather.py alle Modelle identisch
        verarbeiten. Einheiten werden angeglichen: tcc % → Anteil 0–1,
        msl Pa → hPa.

        Intervallgrößen (V2_INTERVAL_KEYS) gelten für die Stunde, die am
        Zeitstempel endet. Sie werden einen Schritt vorgezogen, damit jeder
        Eintrag die Stunde beschreibt, die an seinem Zeitstempel beginnt; tcc
        wandert mit, damit es zu sy passt (V2_SHIFTED_KEYS). Der letzte
        Zeitschritt hat keinen Nachfolger und entfällt.
        """
        normalized = []
        for entry in entries:
            new: dict[str, Any] = {"datetime": entry.get("datetime")}
            for api_key, internal_key in param_map.items():
                new[internal_key] = entry.get(api_key)
            if new.get("tcc") is not None:
                new["tcc"] = new["tcc"] / 100.0
            if new.get("pressure") is not None:
                new["pressure"] = round(new["pressure"] / 100.0, 1)
            normalized.append(new)
        for current, following in zip(normalized, normalized[1:]):
            for key in V2_SHIFTED_KEYS:
                if key in current:
                    current[key] = following.get(key)
        return normalized[:-1]

    @staticmethod
    def _normalize_nowcast_params(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Nowcast-Parameter in NWP-kompatible Namen umwandeln.

        Nowcast liefert rr (Niederschlagsrate kg/m²) + pt (Niederschlagstyp)
        statt rain_acc/snow_acc, sowie ff/dd statt u10m/v10m.
        Wolkenbedeckung (tcc) ist nicht verfügbar → None.

        pt-Kodierung (von GeoSphere bestätigt, siehe const.py): 1=Regen,
        3=gefrierender Regen, 5=Schnee, 7=Schneeregen, 255=kein Niederschlag.
        """
        normalized = []
        for entry in entries:
            rr = entry.get("rr") or 0.0
            pt_raw = entry.get("pt")
            try:
                pt_code: int | None = int(pt_raw) if pt_raw is not None else None
            except (ValueError, TypeError):
                pt_code = None
            pt_int = pt_code if pt_code is not None else NOWCAST_PT_NO_PRECIPITATION

            if rr == 0 or pt_int == NOWCAST_PT_NO_PRECIPITATION:
                rain_acc, snow_acc = 0.0, 0.0
            elif pt_int == NOWCAST_PT_SNOW:
                rain_acc, snow_acc = 0.0, rr
            elif pt_int == NOWCAST_PT_RAIN_AND_SNOW:
                rain_acc, snow_acc = rr * 0.5, rr * 0.5
            else:  # Regen, gefrierender Regen und unbekannte Codes
                rain_acc, snow_acc = rr, 0.0

            # Windvektor aus Betrag (ff) und Richtung (dd) rekonstruieren
            ff = entry.get("ff") or 0.0
            dd_rad = math.radians(entry.get("dd") or 0.0)
            u10m = -ff * math.sin(dd_rad)
            v10m = -ff * math.cos(dd_rad)

            normalized.append({
                "datetime": entry.get("datetime"),
                "t2m": entry.get("t2m"),
                "rh2m": entry.get("rh2m"),
                "rain_acc": rain_acc,
                "snow_acc": snow_acc,
                "u10m": u10m,
                "v10m": v10m,
                "wind_gust_speed": entry.get("fx"),  # Nowcast liefert fx (skalare Böengeschwindigkeit)
                "tcc": None,  # Nowcast liefert keine Wolkenbedeckung
                # Roher Typ-Code; Condition und stündliche Nowcast-Vorhersage lesen daraus gefrierenden Regen
                "pt": pt_code,
            })
        return normalized

    @staticmethod
    def _extract_missing_params(detail: str) -> set[str]:
        """Extrahiert Parameternamen aus einer API-400-Fehlermeldung.

        Die GeoSphere-API liefert ihre Detail-Strings in der Form
        ``... not found in resource: {param_a, param_b}``. Ändert sich
        dieses Format, kann der Parameter-Removal-Retry nicht mehr greifen
        — daher wird in dem Fall eine Warnung geloggt.
        """
        match = re.search(r"\{([^}]+)\}", detail)
        if not match:
            # Wenn der Detail-String gegen Parameter sprechen sollte, aber
            # kein Match liefert, ist das ein Hinweis auf eine API-Änderung.
            if detail and "parameter" in detail.lower():
                _LOGGER.warning(
                    "GeoSphere-400-Detail enthält kein Parameter-Set in {…}-Notation "
                    "— Parameter-Removal-Retry kann nicht greifen. Detail: %s",
                    redact_location(detail),
                )
            return set()
        return {p.strip().strip("'\"") for p in match.group(1).split(",")}

    def _parse_station_geojson(self, data: dict[str, Any], station_id: str) -> dict[str, Any]:
        """GeoJSON-Antwort in flaches Parameterwert-Dict umwandeln."""
        features = data.get("features", [])
        if not features:
            raise GeoSphereApiError(f"Keine Daten für Station {station_id}")

        feature = features[0]
        props = feature.get("properties", {})
        parameters = props.get("parameters", {})

        result: dict[str, Any] = {}
        for param_name, param_data in parameters.items():
            values = param_data.get("data", [])
            if not values:
                # Station liefert den Parameter-Slot, aber ohne Messwerte (z.B.
                # TB1 an Stationen ohne Bodensonde). Key NICHT setzen, damit der
                # Sensor `unavailable` zeigt statt `unknown`. Wenn dagegen
                # values[-1] = None ist (kurzzeitiger Datenausfall), wird der
                # Key gesetzt und der Sensor zeigt `unknown` — gewolltes Verhalten.
                continue
            result[param_name] = values[-1]

        # Koordinaten für spätere Verwendung (mit Bounds-Validierung)
        coords = feature.get("geometry", {}).get("coordinates", [])
        if len(coords) >= 2:
            lon_val, lat_val = coords[0], coords[1]
            if (
                isinstance(lon_val, (int, float))
                and isinstance(lat_val, (int, float))
                and -180.0 <= lon_val <= 180.0
                and -90.0 <= lat_val <= 90.0
            ):
                result["_lon"] = lon_val
                result["_lat"] = lat_val
            else:
                _LOGGER.warning(
                    "Ungültige Koordinaten für Station %s: lon=%s, lat=%s",
                    station_id,
                    lon_val,
                    lat_val,
                )
        if len(coords) >= 3:
            result["_alt"] = coords[2]

        # Zeitstempel der Messung, für die Angleichung der Vorhersage (#92)
        timestamps = data.get("timestamps") or []
        if timestamps:
            result["_time"] = timestamps[-1]

        return result

    # ------------------------------------------------------------------
    # Vorhersage (NWP / Ensemble / Nowcast)
    # ------------------------------------------------------------------

    async def get_forecast(
        self,
        lat: float,
        lon: float,
        model: str,
        start: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """
        Vorhersagedaten für einen Koordinatenpunkt abrufen.
        Gibt eine Liste von stündlichen Vorhersage-Dicts zurück.
        Nicht verfügbare Parameter werden automatisch aus der Anfrage entfernt.

        Ohne start beginnt die Antwort mit der laufenden Stunde, sonst bei start,
        frühestens aber mit dem Beginn des neuesten Modelllaufs (#156).
        """
        if "ensemble" in model:
            params = ENSEMBLE_PARAMS
        elif "nwp" in model:
            params = NWP_PARAMS
        else:
            params = NOWCAST_PARAMS
        start_query = (
            f"&start={start.astimezone(timezone.utc):%Y-%m-%dT%H:%M}" if start else ""
        )

        for _attempt in range(2):
            url = (
                f"{API_BASE}/timeseries/forecast/{model}"
                f"?parameters={params}&lat_lon={lat},{lon}&output_format=geojson{start_query}"
            )
            try:
                async with self._get(url) as resp:
                    if resp.status == 400:
                        body = await resp.json(content_type=None)
                        detail = body.get("detail", "")
                        missing = self._extract_missing_params(detail)
                        if missing and _attempt == 0:
                            _LOGGER.debug(
                                "Vorhersage: Parameter %s nicht verfügbar, wird übersprungen",
                                redact_location(str(sorted(missing))),
                            )
                            params = ",".join(
                                p for p in params.split(",") if p not in missing
                            )
                            continue
                        raise GeoSphereApiError(
                            f"Fehler beim Abrufen der Vorhersage: HTTP 400 – {detail}"
                        )
                    resp.raise_for_status()
                    data = await resp.json(content_type=None)
                result = self._parse_forecast_geojson(data)
                if "ensemble" in model:
                    return self._normalize_v2_params(result, ENSEMBLE_PARAM_MAP)
                if "nwp" in model:
                    return self._normalize_v2_params(result, NWP_PARAM_MAP)
                # Nowcast liefert rr bereits als Intervallrate → keine De-Akkumulation nötig
                return self._normalize_nowcast_params(result)
            except RESPONSE_ERRORS as err:
                raise GeoSphereApiError(
                    f"Fehler beim Abrufen der Vorhersage: {describe_error(err)}"
                ) from None

        raise GeoSphereApiError("Fehler beim Abrufen der Vorhersage")

    def _parse_forecast_geojson(self, data: dict[str, Any]) -> list[dict[str, Any]]:
        """
        NWP GeoJSON → Liste von Zeitschritt-Dicts.
        Jedes Dict hat 'datetime' + alle Parameter als Schlüssel.

        Die API liefert Zeitstempel auf oberster Ebene unter 'timestamps',
        die Parameterwerte als 'data'-Arrays in features[0].properties.parameters.
        """
        features = data.get("features", [])
        if not features:
            return []

        # Zeitstempel: immer auf oberster GeoJSON-Ebene
        times: list[str] = (
            data.get("timestamps")
            or data.get("features", [{}])[0].get("properties", {}).get("datetimes", [])
        )
        if not times:
            return []

        feature = features[0]
        props = feature.get("properties", {})
        param_data: dict[str, list[Any]] = {
            param_name: param_info.get("data", [])
            for param_name, param_info in props.get("parameters", {}).items()
        }

        result = []
        for i, ts in enumerate(times):
            entry: dict[str, Any] = {"datetime": ts}
            for param_name, values in param_data.items():
                entry[param_name] = values[i] if i < len(values) else None
            result.append(entry)

        return result

    # ------------------------------------------------------------------
    # Hilfsmethoden
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Wetterwarnungen
    # ------------------------------------------------------------------

    async def get_warnings(
        self,
        lat: float,
        lon: float,
        lang: str = "de",
    ) -> list[dict[str, Any]]:
        """
        Aktive Wetterwarnungen für einen Koordinatenpunkt abrufen (lang: de oder en).
        Gibt eine Liste normalisierter Warnungs-Dicts zurück.
        """
        url = (
            f"{WARNINGS_API_BASE}/getWarningsForCoords"
            f"?lon={lon}&lat={lat}&lang={lang}"
        )
        try:
            async with self._session.get(url, timeout=TIMEOUT) as resp:
                resp.raise_for_status()
                # content_type=None: API liefert teils abweichende MIME-Types
                data = await resp.json(content_type=None)
            raw_warnings = data["properties"]["warnings"]
            if not isinstance(raw_warnings, list):
                raise TypeError("Warnungen sind keine Liste")
        except RESPONSE_ERRORS as err:
            raise GeoSphereApiError(
                f"Fehler beim Abrufen der Warnungen: {describe_error(err)}"
            ) from None

        result: list[dict[str, Any]] = []
        unreadable: str | None = None
        for item in raw_warnings:
            try:
                result.append(_parse_warning(item))
            except RESPONSE_ERRORS as err:
                unreadable = describe_error(err)
                result.append(dict(UNREADABLE_WARNING))
        if unreadable is None:
            self._unreadable_logged = False
        else:
            log = _LOGGER.debug if self._unreadable_logged else _LOGGER.warning
            self._unreadable_logged = True
            log("Eine Wetterwarnung von GeoSphere ist nicht lesbar: %s", unreadable)
        return result

    # ------------------------------------------------------------------
    # Schadstoffvorhersage (chem-v2-1h-3km)
    # ------------------------------------------------------------------

    async def get_air_quality(
        self,
        lat: float,
        lon: float,
    ) -> dict[str, Any]:
        """
        Stündliche Schadstoffvorhersage für einen Koordinatenpunkt abrufen.
        Gibt ein Dict zurück: {'timestamps': [...], 'no2surf': [...], 'o3surf': [...], ...}
        """
        url = (
            f"{API_BASE}/timeseries/forecast/{CHEM_RESOURCE}"
            f"?parameters={CHEM_PARAMS}&lat_lon={lat},{lon}"
        )
        try:
            async with self._get(url) as resp:
                resp.raise_for_status()
                data = await resp.json(content_type=None)

            timestamps: list[str] = data.get("timestamps", [])
            features = data.get("features", [])
            if not isinstance(timestamps, list) or not isinstance(features, list):
                raise TypeError("timestamps oder features ist keine Liste")
            if not features:
                return {"timestamps": timestamps}

            props = features[0].get("properties", {}).get("parameters", {})
            result: dict[str, Any] = {"timestamps": timestamps}
            for param, info in props.items():
                result[param] = _pollutant_series(info.get("data", []))
            return result
        except RESPONSE_ERRORS as err:
            raise GeoSphereApiError(
                f"Fehler beim Abrufen der Schadstoffvorhersage: {describe_error(err)}"
            ) from None


