"""Open-Meteo API client – daily forecast extension."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any

import aiohttp
from aiohttp import ClientTimeout

from .daily_forecast import day_condition
from .daily_window import LOCAL_TIME_ZONE, in_daily_window, local_day
from .const import (
    OPEN_METEO_API_BASE,
    OPEN_METEO_DAILY_PARAMS,
    OPEN_METEO_FORECAST_DAYS,
    OPEN_METEO_MODEL,
    WMO_TO_SY_MAP,
)

# Open-Meteo gibt Schneefall in cm an: 7 cm Schnee entsprechen 10 mm Wasser.
_SNOW_CM_PER_MM = 0.7


async def fetch_open_meteo_daily(
    session: aiohttp.ClientSession,
    lat: float,
    lon: float,
) -> list[dict[str, Any]]:
    """Return a list of per-day HA-Forecast-shaped dicts for up to 16 days.

    Days are Austrian calendar days, like the GeoSphere days before them (#156).
    Open-Meteo applies the UTC offset of the request to the whole answer, so days
    behind an upcoming clock change are shifted by one hour.
    """
    params: dict[str, Any] = {
        "latitude": lat,
        "longitude": lon,
        "models": OPEN_METEO_MODEL,
        "forecast_days": OPEN_METEO_FORECAST_DAYS,
        "temperature_unit": "celsius",
        "precipitation_unit": "mm",
        "wind_speed_unit": "ms",
        "daily": OPEN_METEO_DAILY_PARAMS,
        "hourly": "cloud_cover,weather_code",
        "timezone": LOCAL_TIME_ZONE,
    }

    async with session.get(
        OPEN_METEO_API_BASE,
        params=params,
        timeout=ClientTimeout(total=30),
    ) as response:
        response.raise_for_status()
        data: dict[str, Any] = await response.json()

    today = local_day(datetime.now(timezone.utc))
    utc_offset = _utc_offset(data)
    daily = data["daily"]
    times: list[str] = daily["time"]
    hourly: dict[str, Any] = data.get("hourly") or {}
    daytime_cloud_cover = _hourly_by_day(hourly, "cloud_cover", lon, utc_offset)
    codes = _hourly_by_day(hourly, "weather_code")
    daytime_codes = _hourly_by_day(hourly, "weather_code", lon, utc_offset)
    result: list[dict[str, Any]] = []

    for i, day_str in enumerate(times):
        entry_date = date.fromisoformat(day_str)
        if entry_date < today:
            continue

        dt_utc = datetime(entry_date.year, entry_date.month, entry_date.day, tzinfo=timezone.utc)

        def _v(key: str, idx: int = i) -> Any:
            arr = daily.get(key)
            if arr is None or idx >= len(arr):
                return None
            return arr[idx]

        # Wie bei GeoSphere über das Tagesfenster: Open-Meteos cloud_cover_mean mittelt
        # über 24 h und läge mit klaren Nächten deutlich darunter.
        clouds = daytime_cloud_cover.get(day_str)
        cloud_cover = sum(clouds) / len(clouds) if clouds else _v("cloud_cover_mean")
        rain, snow = _rain_and_snow(_v("precipitation_sum"), _v("snowfall_sum"))
        # Der Tagescode ist der höchste aller 24 Stunden. Er allein machte aus etwas
        # Regen in der Nacht einen Regentag und gilt nur, wenn die Stunden fehlen.
        daily_code = [_v("weather_code")]
        condition = day_condition(
            all_sy=_to_sy(codes.get(day_str, daily_code)),
            daytime_sy=_to_sy(daytime_codes.get(day_str, []) if day_str in codes else daily_code),
            rain=rain,
            snow=snow,
            cloud_cover=None if cloud_cover is None else cloud_cover / 100,
            wind_max=_v("wind_speed_10m_max") or 0.0,
        )

        entry: dict[str, Any] = {
            "datetime": dt_utc.isoformat(),
            "condition": condition or "partlycloudy",
            "is_daytime": True,
        }

        _put(entry, "native_temperature", _v("temperature_2m_max"))
        _put(entry, "native_templow", _v("temperature_2m_min"))
        _put(entry, "native_apparent_temperature", _v("apparent_temperature_max"))
        _put(entry, "native_precipitation", _v("precipitation_sum"))
        _put(entry, "precipitation_probability", _v("precipitation_probability_max"))
        _put(entry, "native_wind_speed", _v("wind_speed_10m_max"))
        _put(entry, "native_wind_gust_speed", _v("wind_gusts_10m_max"))
        _put(entry, "wind_bearing", _v("wind_direction_10m_dominant"))
        _put(entry, "humidity", _v("relative_humidity_2m_mean"))
        _put(entry, "cloud_coverage", round(cloud_cover) if cloud_cover is not None else None)
        _put(entry, "native_pressure", _v("pressure_msl_mean"))
        _put(entry, "native_dew_point", _v("dew_point_2m_mean"))
        _put(entry, "uv_index", _v("uv_index_max"))
        _put(entry, "cape", _v("cape_max"))
        # shortwave_radiation_sum (MJ/m², daily sum) is intentionally not mapped:
        # GeoSphere daily forecasts expose no solar field either, so omitting it
        # keeps both sources consistent rather than surfacing an incompatible value.
        _put(entry, "sunshine_duration", _v("sunshine_duration"))
        _put(entry, "sunrise", _naive_utc(_v("sunrise"), utc_offset))
        _put(entry, "sunset", _naive_utc(_v("sunset"), utc_offset))
        _put(entry, "precipitation_hours", _v("precipitation_hours"))

        result.append(entry)

    return result


def _utc_offset(data: dict[str, Any]) -> timedelta:
    """UTC-Versatz der Antwort. Ohne ihn wären alle Zeiten falsch, also ein Fehler."""
    seconds = data.get("utc_offset_seconds")
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
        raise ValueError(f"utc_offset_seconds fehlt oder ist ungültig: {seconds!r}")
    return timedelta(seconds=seconds)


def _hourly_by_day(
    hourly: dict[str, Any],
    key: str,
    lon: float | None = None,
    utc_offset: timedelta = timedelta(0),
) -> dict[str, list[float]]:
    """Vorhandene Stundenwerte je Tag der Antwort, mit lon nur jene im Tagesfenster."""
    by_day: dict[str, list[float]] = defaultdict(list)
    for time_str, value in zip(hourly.get("time", []), hourly.get(key, [])):
        if value is None:
            continue
        dt = datetime.fromisoformat(time_str)
        if lon is None or in_daily_window(dt - utc_offset, lon):
            by_day[dt.date().isoformat()].append(float(value))
    return by_day


def _to_sy(codes: list[Any]) -> list[int]:
    """WMO-Codes als GeoSphere-Symbolcodes; unbekannte und fehlende entfallen."""
    known = (WMO_TO_SY_MAP.get(int(code)) for code in codes if code is not None)
    return [sy for sy in known if sy is not None]


def _rain_and_snow(total: float | None, snowfall_cm: float | None) -> tuple[float, float]:
    """Tagessumme (mm) in Regen und Schnee geteilt.

    rain_sum und showers_sum taugen dafür nicht: Schauer enthalten auch Schnee.
    """
    if total is None:
        return 0.0, 0.0
    snow = min(total, (snowfall_cm or 0.0) / _SNOW_CM_PER_MM)
    # Gerundet gegen Fließkommareste, wie in daily_forecast.
    return round(total - snow, 6), round(snow, 6)


def _naive_utc(local: str | None, utc_offset: timedelta) -> str | None:
    """Ortszeit der Antwort als UTC ohne Zeitzone, wie Open-Meteo sie ohne timezone liefert."""
    if local is None:
        return None
    return (datetime.fromisoformat(local) - utc_offset).isoformat(timespec="minutes")


def _put(entry: dict[str, Any], key: str, value: Any) -> None:
    if value is not None:
        entry[key] = value
