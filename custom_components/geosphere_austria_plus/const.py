"""Konstanten für GeoSphere Austria Plus."""
from __future__ import annotations

DOMAIN = "geosphere_austria_plus"
CONF_NAME = "name"
CONF_STATION_ID = "station_id"
CONF_FORECAST_MODEL = "forecast_model"    # veraltet, nur noch für Rückwärtskompatibilität
CONF_FORECAST_MODELS = "forecast_models"  # Liste der gewählten Modelle
CONF_LATITUDE = "lat"
CONF_LONGITUDE = "lon"
CONF_ENABLE_WARNINGS = "enable_warnings"
CONF_ENABLE_AIR_QUALITY = "enable_air_quality"
# Tagessumme des Niederschlags an den Koordinaten (INCA-Analyse, #97). Fehlt der
# Schlüssel, gilt: an ohne TAWES-Station, sonst aus (inca_location_enabled).
CONF_ENABLE_PRECIPITATION_LOCATION = "enable_precipitation_location"
# Istwerte an den Koordinaten (INCA-Analyse, #113), gleiche Regel ohne Schlüssel
CONF_ENABLE_LOCATION_CURRENT = "enable_location_current"
CONF_ENABLE_RAIN_NOWCAST = "enable_rain_nowcast"
# Experimentell, daher aus: im Herbst und Winter kaum besser als die
# Stundenvorhersage, für Sommergewitter noch nicht gemessen (#131)
DEFAULT_ENABLE_RAIN_NOWCAST = False
# Experimentell (#92): Temperaturvorhersage an eine aktuelle Messung angleichen
CONF_FORECAST_ALIGNMENT = "forecast_alignment"
CONF_REFERENCE_SENSOR = "reference_sensor"

# Keys für hass.data
DATA_CURRENT = "current"
DATA_PRECIPITATION_TODAY = "precipitation_today"
DATA_PRECIPITATION_LOCATION = "precipitation_today_location"
DATA_LOCATION_CURRENT = "location_current"
DATA_RAIN_NOWCAST = "rain_nowcast"
DATA_FORECASTS = "forecasts"
DATA_FORECAST_HISTORY = "forecast_history"
DATA_WARNINGS = "warnings"
DATA_AIR_QUALITY = "air_quality"

# Warnungstypen (warntypid → Name)
WARNING_TYPES: dict[int, str] = {
    1: "Sturm",
    2: "Regen",
    3: "Schnee",
    4: "Glatteis",
    5: "Gewitter",
    6: "Hitze",
    7: "Kälte",
}

# Warnstufen (warnstufeid → Name)
WARNING_LEVELS: dict[int, str] = {
    0: "keine",
    1: "gelb",
    2: "orange",
    3: "rot",
}

# Attribution
ATTRIBUTION = "Data provided by GeoSphere Austria"

# Update-Intervalle
CURRENT_UPDATE_INTERVAL = 10    # Minuten
FORECAST_UPDATE_INTERVAL = 60   # Minuten
FORECAST_SETUP_WAIT = 15        # Sekunden je Modell, die die Einrichtung wartet (#167)
# Nowcast (#155): alle 15 min erscheint ein neuer Lauf
NOWCAST_UPDATE_INTERVAL = 15    # Minuten
WARNINGS_UPDATE_INTERVAL = 15   # Minuten
AIR_QUALITY_UPDATE_INTERVAL = 60  # Minuten (Modell aktualisiert stündlich)
# INCA-Analyse: stündliche Werte; v2 erschien im Forecast-Log 28–38 min nach der
# vollen Stunde. 15 min, damit ein neuer Wert bald ankommt.
INCA_UPDATE_INTERVAL = 15       # Minuten
# Regen-Nowcast (#131): alle 15 min erscheint ein neuer Lauf
RAIN_NOWCAST_UPDATE_INTERVAL = 15  # Minuten

# Höchstalter des Last-known-good-Caches (Minuten): Bis dahin überbrückt ein
# Coordinator API-Fehler mit den letzten Daten, danach meldet er den Fehler
# und seine Entitäten werden „nicht verfügbar".
CURRENT_MAX_CACHE_AGE = 60        # TAWES-Messwerte veralten schnell
WARNINGS_MAX_CACHE_AGE = 120      # Warnungen können jederzeit enden oder neu kommen
NOWCAST_MAX_CACHE_AGE = 120       # ~2–3 h Horizont (15-min-Schritte)
AIR_QUALITY_MAX_CACHE_AGE = 360   # stündliche Reihe, deckt mehrere Stunden ab
FORECAST_MAX_CACHE_AGE = 360      # ~60 h Vorhersage (NWP/Ensemble), Modelllauf alle 3 h
OPEN_METEO_MAX_CACHE_AGE = 1440   # Tagesverlängerung ab Tag 3, ändert sich langsam
# INCA: Der letzte veröffentlichte Stundenwert ist im Normalbetrieb bis zu
# ~100 min alt (Stunde + Publikationslatenz). 180 min lassen eine Stunde Luft.
INCA_MAX_CACHE_AGE = 180
# Regen-Nowcast: Alter des Laufs. Ein Lauf erscheint bis zu ~30 min nach seinem
# Beginn und reicht 3 h weit; nach 90 min bleibt noch die Hälfte davon.
RAIN_NOWCAST_MAX_CACHE_AGE = 90

# Tagessumme des Niederschlags (#101): Das letzte Intervall eines Tages trägt
# den Zeitstempel der lokalen Mitternacht und erscheint erst danach. Die
# Sensoren zeigen deshalb nach Mitternacht weiter die Vortagssumme, bis dieser
# Wert veröffentlicht ist. Kommt er nicht, setzen sie so viele Minuten nach
# Mitternacht trotzdem zurück.
PRECIPITATION_TODAY_RESET_DEADLINE = 30   # TAWES: Wert meist nach 10–20 min da
INCA_RESET_DEADLINE = 90                  # INCA: meist nach 28–38 min

# Angleichung der Temperaturvorhersage (experimentell, #92). Versatz =
# Messung − Modell zum Messzeitpunkt, klingt mit exp(−Vorlauf/tau) ab.
# tau: Forecast-Log (25 Stationen, 25.10.–05.12.2026) bis 6 h Vorlauf am besten
# mit 12–24 h; Startwert 12 h, mit den Daten bis +24 h (ab 05.12.) nachjustieren.
ALIGNMENT_TAU_HOURS = 12.0
ALIGNMENT_MAX_OFFSET = 10.0          # °C; am 05.12.2026 waren +7,6 °C nötig
# Eigener Sensor: Wert gilt nur, wenn er höchstens so alt ist (last_reported).
# Großzügig, weil viele Sensoren nur bei Wertänderung melden und die
# Temperatur bei Nebel oder Inversion lange gleich bleibt.
ALIGNMENT_SENSOR_MAX_AGE = 120       # Minuten
# TAWES: Fällt ein Zyklus aus (TL fehlt), gilt der letzte Versatz noch so lange
# ab seinem Messzeitpunkt
ALIGNMENT_TAWES_HOLD = 30            # Minuten
ALIGNMENT_SENSOR_MIN = -50.0         # °C, Plausibilitätsbereich
ALIGNMENT_SENSOR_MAX = 50.0
# Vorhersage-Abonnenten bei Sensoränderungen höchstens so oft benachrichtigen
ALIGNMENT_PUSH_INTERVAL = 10         # Minuten
# Liegt die Station näher am Standort, wird die Standortvorhersage als
# Modellwert der Station genommen (kein zweiter Abruf)
ALIGNMENT_SAME_POINT_DEG = 0.005
# Messung bis so viele Minuten vor dem ersten Vorhersageschritt gilt noch als abgedeckt
ALIGNMENT_EDGE_TOLERANCE = 60

# GeoSphere API
API_BASE = "https://dataset.api.hub.geosphere.at/v1"
WARNINGS_API_BASE = "https://warnungen.zamg.at/wsapp/api"

# Schadstoffvorhersage (chem-v2-1h-3km)
CHEM_RESOURCE = "chem-v2-1h-3km"
CHEM_PARAMS = "no2surf,o3surf,pm10surf,pm25surf"

# Europäischer Luftqualitätsindex (EEA, überarbeitete Stufen, #137):
# https://airindex.eea.europa.eu/AQI/index.html
# Obergrenzen der Stufen 1–5 in µg/m³, darüber gilt Stufe 6 (1=Gut … 6=Extrem
# schlecht). Die EEA nennt ganzzahlige Bereiche (PM2.5: 0–5, 6–15, …): Die
# Obergrenze gehört zur Stufe, dazwischen wird gerundet (_compute_aqi_level).
AQI_BREAKPOINTS: dict[str, list[int]] = {
    "no2surf":  [10, 25, 60, 100, 150],
    "o3surf":   [60, 100, 120, 160, 180],
    "pm10surf": [15, 45, 120, 195, 270],
    "pm25surf": [5, 15, 50, 90, 140],
}

# INCA-Analyse v2 (1 km, 1 h): tp ist die Niederschlagssumme der Stunde, die am
# Zeitstempel endet, in kg m-2 (= mm). Gleiche Stempelung wie RR aus v1, das an
# fünf Stationen über 30 Tage gegen TAWES geprüft wurde (#97); v1 wird von
# GeoSphere Ende Dezember 2026 eingestellt.
INCA_RESOURCE = "inca-v2-1h-1km"
RAIN_NOWCAST_RESOURCE = "nowcast-v1-15min-1km"
INCA_PRECIPITATION_PARAM = "tp"
# Der Abruf beginnt einige Stunden vor Mitternacht: Kurz nach Mitternacht ist
# noch kein Zeitstempel des neuen Tages veröffentlicht, und ein Zeitraum ohne
# Daten soll keine Fehlerantwort auslösen. Gezählt wird erst ab Mitternacht.
INCA_QUERY_LEAD_HOURS = 3

# Istwerte an den Koordinaten aus der INCA-Analyse (#113). Das Abfragefenster
# reicht über INCA_MAX_CACHE_AGE hinaus.
INCA_CURRENT_PARAMS = "2t,2r,2d,10u,10v,msl,ssrd"
INCA_CURRENT_WINDOW_HOURS = 4
# 2r kommt in Prozent, obwohl /metadata die Einheit 1 nennt. Leicht über 100
# (Nebel) gilt als 100, darüber als ungültig.
INCA_HUMIDITY_MAX = 105.0
# Leicht negative Globalstrahlung gilt als 0, darunter als ungültig (vorläufig, #111).
INCA_RADIATION_MIN = -5.0


def inca_location_enabled(configured: bool | None, station_id: str | None) -> bool:
    """Wirksamer Wert eines INCA-Schalters (Tagesniederschlag, Istwerte am Standort).

    Ohne gespeicherte Auswahl ist die Quelle an, wenn keine TAWES-Station
    konfiguriert ist (dann gibt es sonst keine solchen Werte), sonst aus.
    """
    if configured is None:
        return not station_id
    return bool(configured)


# Aktuelle Messwerte (TAWES – 10-Minuten-Auflösung)
TAWES_RESOURCE = "tawes-v1-10min"
TAWES_PARAMS = "TL,TP,RF,DD,FF,FFX,P,PRED,RR,SO,SCHNEE,GLOW,TB1"

# Vorhersagemodelle (gültige IDs – Bezeichnungen in den Übersetzungsdateien)
# NWP und Ensemble basieren seit v2 auf C-LAEF AlpeAdria (1 km, Läufe alle 3 h).
FORECAST_MODELS = [
    "nwp-v2-1h-1km",
    "ensemble-v2-1h-1km",
    "nowcast-v1-15min-1km",
]
DEFAULT_FORECAST_MODEL = "nwp-v2-1h-1km"

FORECAST_MODEL_LABELS = {
    "nwp-v2-1h-1km":         "NWP",
    "ensemble-v2-1h-1km":    "Ensemble",
    "nowcast-v1-15min-1km":  "Nowcast",
}

# Von GeoSphere am 04.11.2026 eingestellte Modelle → Nachfolger.
# Wird von async_migrate_entry für bestehende Config-Einträge und
# Weather-Entity-Unique-IDs verwendet.
LEGACY_FORECAST_MODEL_MAP = {
    "nwp-v1-1h-2500m":       "nwp-v2-1h-1km",
    "ensemble-v1-1h-2500m":  "ensemble-v2-1h-1km",
}

# Normalisierung: v2-Parameternamen → interne Namen
# Ermöglicht identische Verarbeitung aller Modelle in weather.py.
# Es gibt keine Akkumulation seit Modellstart mehr, daher keine De-Akkumulation.
# Intervallgrößen gelten für die Stunde, die am Zeitstempel ENDET — siehe
# V2_INTERVAL_KEYS.
# - 10fg: skalare Max-Böe im Intervall (m/s)
# - rain/sf: Niederschlag im Intervall (kg/m² ≈ mm)
# - tcc: Wolkenbedeckung in % → api.py rechnet auf Anteil 0–1 um
# - ssrd: Globalstrahlung als Intervallmittel (W/m²)
# - msl: Luftdruck auf Meeresniveau in Pa → api.py rechnet auf hPa um
# - snowlmt: Schneefallgrenze (m) — hochrelevant für österreichisches Bergland
# - cape: Convective Available Potential Energy (m²/s²) — quantitatives Gewitterpotenzial
NWP_PARAM_MAP = {
    "2t":      "t2m",
    "2r":      "rh2m",
    "10u":     "u10m",
    "10v":     "v10m",
    "10fg":    "wind_gust_speed",
    "rain":    "rain_acc",
    "sf":      "snow_acc",
    "tcc":     "tcc",
    "ssrd":    "grad",
    "sy":      "sy",
    "snowlmt": "snowlmt",
    "cape":    "cape",
    "msl":     "pressure",
}
NWP_PARAMS = ",".join(NWP_PARAM_MAP)

# Ensemble: Median-Perzentil (_p50) derselben Größen. Das Ensemble liefert
# kein Wettersymbol (sy).
ENSEMBLE_PARAM_MAP = {
    f"{name}_p50": internal
    for name, internal in NWP_PARAM_MAP.items()
    if name != "sy"
}
ENSEMBLE_PARAMS = ",".join(ENSEMBLE_PARAM_MAP)

# Interne Namen der v2-Größen, die das Intervall beschreiben, das am Zeitstempel
# ENDET ("in the last forecast interval" laut /metadata; am Laufbeginn t0
# liefert die API dafür null — gemessen 2026-11-14 für NWP und Ensemble). Alle
# übrigen Größen sind Momentanwerte am Zeitstempel. api.py zieht die
# Intervallwerte einen Schritt vor, damit jeder Eintrag die Stunde beschreibt,
# die an seinem Zeitstempel BEGINNT (Konvention der HA-Vorhersage).
V2_INTERVAL_KEYS = ("wind_gust_speed", "rain_acc", "snow_acc", "grad", "sy")

# Was api.py einen Schritt vorzieht: die Intervallgrößen und tcc. tcc ist ein
# Momentanwert, die Bewölkungsstufen von sy (1–5) geben aber tcc an sys eigenem
# Zeitstempel wieder (Stichprobe 2026-11-14, Lauf 09:00Z, fünf Orte: 293 von
# 293 Stunden am selben Zeitstempel, 218 eine Stunde früher). Mitverschoben
# passen Condition und cloud_coverage eines Eintrags zusammen.
V2_SHIFTED_KEYS = (*V2_INTERVAL_KEYS, "tcc")

# Vorhersageparameter (Nowcast)
NOWCAST_PARAMS = "t2m,rh2m,ff,dd,fx,rr,pt"

# Nowcast-Niederschlagstyp (pt). Fehlt in /metadata; von GeoSphere bestätigt:
# https://github.com/Geosphere-Austria/dataset-api-docs/issues/71
# 3 (gefrierender Regen) fällt flüssig und zählt in rain_acc/snow_acc daher
# als Regen; die aktuelle Condition und die stündliche Nowcast-Vorhersage
# zeigen ihn als snowy-rainy.
NOWCAST_PT_FREEZING_RAIN = 3
NOWCAST_PT_SNOW = 5
NOWCAST_PT_RAIN_AND_SNOW = 7
NOWCAST_PT_NO_PRECIPITATION = 255

# Open-Meteo (daily forecast tail extension)
CONF_ENABLE_OPEN_METEO = "enable_open_meteo"
CONF_OPEN_METEO_FORECAST_DAYS = "open_meteo_forecast_days"
DATA_OPEN_METEO_DAILY = "open_meteo_daily"
OPEN_METEO_API_BASE = "https://api.open-meteo.com/v1/forecast"
OPEN_METEO_UPDATE_INTERVAL = 60   # minutes
OPEN_METEO_FORECAST_DAYS = 16     # API buffer — always request 16 days regardless of display setting
OPEN_METEO_FORECAST_DAYS_MIN = 3
OPEN_METEO_FORECAST_DAYS_MAX = 14
OPEN_METEO_FORECAST_DAYS_DEFAULT = 7
OPEN_METEO_MODEL = "geosphere_seamless"
OPEN_METEO_ATTRIBUTION = "Daily forecast extension by Open-Meteo (CC-BY 4.0)"

OPEN_METEO_DAILY_PARAMS = (
    "weather_code,temperature_2m_max,temperature_2m_min,apparent_temperature_max,"
    "precipitation_sum,precipitation_probability_max,wind_speed_10m_max,"
    "wind_gusts_10m_max,wind_direction_10m_dominant,relative_humidity_2m_mean,"
    "cloud_cover_mean,pressure_msl_mean,dew_point_2m_mean,uv_index_max,"
    "cape_max,shortwave_radiation_sum,sunshine_duration,sunrise,sunset,"
    "precipitation_hours"
)

# WMO code → HA weather condition (copied from homeassistant/components/open_meteo/const.py)
WMO_TO_HA_CONDITION_MAP: dict[int, str] = {
    0: "sunny",
    1: "sunny",
    2: "partlycloudy",
    3: "cloudy",
    45: "fog",
    48: "fog",
    51: "rainy",
    53: "rainy",
    55: "pouring",
    56: "rainy",
    57: "rainy",
    61: "rainy",
    63: "rainy",
    65: "pouring",
    66: "rainy",
    67: "pouring",
    71: "snowy",
    73: "snowy",
    75: "snowy",
    77: "snowy",
    80: "rainy",
    81: "rainy",
    82: "pouring",
    85: "snowy",
    86: "snowy",
    # WMO 95/96/99 all imply precipitation by definition (rain, snow, or hail).
    # Using "lightning-rainy" matches GeoSphere sy codes 26–32 and avoids an
    # icon jump at the GeoSphere→Open-Meteo boundary. Intentional deviation
    # from the official HA open_meteo integration which uses "lightning".
    95: "lightning-rainy",
    96: "lightning-rainy",
    99: "lightning-rainy",
}

