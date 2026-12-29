"""Tests for open_meteo_api.fetch_open_meteo_daily."""
from __future__ import annotations

import pytest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import aiohttp

from custom_components.geosphere_austria_plus import open_meteo_api
from custom_components.geosphere_austria_plus.daily_forecast import summarize_days
from custom_components.geosphere_austria_plus.daily_window import local_day
from custom_components.geosphere_austria_plus.open_meteo_api import fetch_open_meteo_daily
from custom_components.geosphere_austria_plus.const import (
    OPEN_METEO_API_BASE,
    OPEN_METEO_MODEL,
    OPEN_METEO_FORECAST_DAYS,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_session(json_data: dict) -> aiohttp.ClientSession:
    """Return a mock aiohttp session that yields json_data from a GET."""
    response = AsyncMock()
    response.raise_for_status = MagicMock()
    response.json = AsyncMock(return_value=json_data)
    response.__aenter__ = AsyncMock(return_value=response)
    response.__aexit__ = AsyncMock(return_value=False)

    session = MagicMock(spec=aiohttp.ClientSession)
    session.get = MagicMock(return_value=response)
    return session


def _make_daily_response(days: list[str], **vars: list) -> dict:
    """Build a minimal Open-Meteo response with the given per-day arrays."""
    return {
        "utc_offset_seconds": 3600,
        "daily": {
            "time": days,
            **vars,
        },
    }


def _today() -> date:
    return local_day(datetime.now(timezone.utc))


def _today_plus(offset: int) -> str:
    return (_today() + timedelta(days=offset)).isoformat()


# ---------------------------------------------------------------------------
# URL / query building
# ---------------------------------------------------------------------------

class TestRequestParameters:
    async def test_correct_base_url_called(self):
        session = _make_session(_make_daily_response([], weather_code=[]))
        session.get = MagicMock(return_value=session.get.return_value)

        await fetch_open_meteo_daily(session, 48.21, 16.37)

        url, *_ = session.get.call_args.args
        assert url == OPEN_METEO_API_BASE

    async def test_geosphere_seamless_model_in_params(self):
        session = _make_session(_make_daily_response([], weather_code=[]))

        await fetch_open_meteo_daily(session, 48.21, 16.37)

        params = session.get.call_args.kwargs["params"]
        assert params["models"] == OPEN_METEO_MODEL

    async def test_forecast_days_16_in_params(self):
        session = _make_session(_make_daily_response([], weather_code=[]))

        await fetch_open_meteo_daily(session, 48.21, 16.37)

        params = session.get.call_args.kwargs["params"]
        assert params["forecast_days"] == OPEN_METEO_FORECAST_DAYS

    async def test_unit_params(self):
        session = _make_session(_make_daily_response([], weather_code=[]))

        await fetch_open_meteo_daily(session, 48.21, 16.37)

        params = session.get.call_args.kwargs["params"]
        assert params["temperature_unit"] == "celsius"
        assert params["precipitation_unit"] == "mm"
        assert params["wind_speed_unit"] == "ms"

    async def test_values_for_the_day_condition_requested(self):
        session = _make_session(_make_daily_response([], weather_code=[]))

        await fetch_open_meteo_daily(session, 48.21, 16.37)

        params = session.get.call_args.kwargs["params"]
        assert params["hourly"] == "cloud_cover,weather_code"
        assert "snowfall_sum" in params["daily"].split(",")

    async def test_lat_lon_passed(self):
        session = _make_session(_make_daily_response([], weather_code=[]))

        await fetch_open_meteo_daily(session, 47.5, 13.0)

        params = session.get.call_args.kwargs["params"]
        assert params["latitude"] == 47.5
        assert params["longitude"] == 13.0


# ---------------------------------------------------------------------------
# JSON parsing and field mapping
# ---------------------------------------------------------------------------

class TestJsonParsing:
    async def test_basic_entry_returned(self):
        days = [_today_plus(0)]
        session = _make_session(_make_daily_response(
            days,
            weather_code=[0],
            temperature_2m_max=[20.0],
            temperature_2m_min=[10.0],
        ))

        result = await fetch_open_meteo_daily(session, 48.21, 16.37)

        assert len(result) == 1
        assert result[0]["native_temperature"] == 20.0
        assert result[0]["native_templow"] == 10.0

    async def test_datetime_is_utc_midnight(self):
        days = [_today_plus(0)]
        session = _make_session(_make_daily_response(days, weather_code=[0]))

        result = await fetch_open_meteo_daily(session, 48.21, 16.37)

        dt = datetime.fromisoformat(result[0]["datetime"])
        assert dt.tzinfo == timezone.utc
        assert dt.hour == 0
        assert dt.minute == 0

    async def test_all_mapped_fields_present(self):
        days = [_today_plus(0)]
        session = _make_session(_make_daily_response(
            days,
            weather_code=[2],
            temperature_2m_max=[22.0],
            temperature_2m_min=[12.0],
            apparent_temperature_max=[21.0],
            precipitation_sum=[1.5],
            precipitation_probability_max=[40],
            wind_speed_10m_max=[5.0],
            wind_gusts_10m_max=[8.0],
            wind_direction_10m_dominant=[270],
            relative_humidity_2m_mean=[60.0],
            cloud_cover_mean=[50.0],
            pressure_msl_mean=[1013.0],
            dew_point_2m_mean=[8.0],
            uv_index_max=[4.0],
            cape_max=[200.0],
            sunshine_duration=[28800.0],
            sunrise=["2025-01-01T07:45"],
            sunset=["2025-01-01T16:30"],
            precipitation_hours=[3.0],
        ))

        result = await fetch_open_meteo_daily(session, 48.21, 16.37)
        entry = result[0]

        assert entry["condition"] == "rainy"  # 1,5 mm
        assert entry["native_temperature"] == 22.0
        assert entry["native_templow"] == 12.0
        assert entry["native_apparent_temperature"] == 21.0
        assert entry["native_precipitation"] == 1.5
        assert entry["precipitation_probability"] == 40
        assert entry["native_wind_speed"] == 5.0
        assert entry["native_wind_gust_speed"] == 8.0
        assert entry["wind_bearing"] == 270
        assert entry["humidity"] == 60.0
        assert entry["cloud_coverage"] == 50.0
        assert entry["native_pressure"] == 1013.0
        assert entry["native_dew_point"] == 8.0
        assert entry["uv_index"] == 4.0
        assert entry["cape"] == 200.0
        assert "solar_radiation" not in entry
        assert entry["sunshine_duration"] == 28800.0
        assert entry["sunrise"] == "2025-01-01T06:45"  # Ortszeit → UTC wie bisher
        assert entry["sunset"] == "2025-01-01T15:30"
        assert entry["precipitation_hours"] == 3.0
        assert entry["is_daytime"] is True

    async def test_missing_optional_fields_absent_from_entry(self):
        """Fields missing from the response are not set on the entry (no KeyError)."""
        days = [_today_plus(0)]
        session = _make_session(_make_daily_response(days, weather_code=[0]))

        result = await fetch_open_meteo_daily(session, 48.21, 16.37)

        for field in ("native_temperature", "native_precipitation", "uv_index"):
            assert field not in result[0]

    async def test_null_field_values_are_absent(self):
        """Array values of None must not be added to the entry."""
        days = [_today_plus(0)]
        session = _make_session(_make_daily_response(
            days,
            weather_code=[0],
            temperature_2m_max=[None],
        ))

        result = await fetch_open_meteo_daily(session, 48.21, 16.37)

        assert "native_temperature" not in result[0]

    async def test_multiple_days_all_returned(self):
        days = [_today_plus(i) for i in range(5)]
        session = _make_session(_make_daily_response(days, weather_code=[0] * 5))

        result = await fetch_open_meteo_daily(session, 48.21, 16.37)

        assert len(result) == 5


# ---------------------------------------------------------------------------
# Daily cloud cover over the daily window (same definition as GeoSphere days)
# ---------------------------------------------------------------------------

def _hourly_for(day: str, values: list) -> dict:
    """24 hourly cloud_cover values for one local day."""
    return {
        "time": [f"{day}T{hour:02d}:00" for hour in range(24)],
        "cloud_cover": values,
    }


class TestDaytimeCloudCover:
    """lon 16.37: das Fenster 6–21 Uhr Ortssonnenzeit sind die UTC-Stunden 5–19,
    bei einem Versatz von 1 h also 6–20 Uhr der Antwort."""

    async def test_uses_daytime_mean_instead_of_24h_mean(self):
        day = _today_plus(1)
        values = [0] * 6 + [90] * 15 + [0] * 3
        response = _make_daily_response([day], weather_code=[3], cloud_cover_mean=[56.0])
        response["hourly"] = _hourly_for(day, values)
        session = _make_session(response)

        result = await fetch_open_meteo_daily(session, 48.21, 16.37)

        assert result[0]["cloud_coverage"] == 90

    async def test_null_hours_are_ignored(self):
        day = _today_plus(1)
        values = [None] * 5 + [80] * 10 + [None] * 9
        response = _make_daily_response([day], weather_code=[3], cloud_cover_mean=[33.0])
        response["hourly"] = _hourly_for(day, values)
        session = _make_session(response)

        result = await fetch_open_meteo_daily(session, 48.21, 16.37)

        assert result[0]["cloud_coverage"] == 80

    async def test_falls_back_to_24h_mean_without_daytime_hours(self):
        day = _today_plus(1)
        response = _make_daily_response([day], weather_code=[3], cloud_cover_mean=[41.6])
        response["hourly"] = _hourly_for(day, [None] * 24)
        session = _make_session(response)

        result = await fetch_open_meteo_daily(session, 48.21, 16.37)

        assert result[0]["cloud_coverage"] == 42

    async def test_falls_back_to_24h_mean_without_hourly_block(self):
        day = _today_plus(1)
        session = _make_session(
            _make_daily_response([day], weather_code=[3], cloud_cover_mean=[41.6])
        )

        result = await fetch_open_meteo_daily(session, 48.21, 16.37)

        assert result[0]["cloud_coverage"] == 42


# ---------------------------------------------------------------------------
# WMO code mapping
# ---------------------------------------------------------------------------

class TestWmoMapping:
    @pytest.mark.parametrize("code,expected", [
        (0, "sunny"),
        (1, "sunny"),
        (2, "partlycloudy"),
        (3, "cloudy"),
        (45, "fog"),
        (48, "fog"),
        (51, "rainy"),
        (55, "pouring"),
        (56, "rainy"),
        (57, "rainy"),
        (61, "rainy"),
        (65, "pouring"),
        (66, "rainy"),
        (67, "pouring"),
        (71, "snowy"),
        (75, "snowy"),
        (77, "snowy"),
        (80, "rainy"),
        (82, "pouring"),
        (85, "snowy"),
        (86, "snowy"),
        (95, "lightning-rainy"),
        (96, "lightning-rainy"),
        (99, "lightning-rainy"),
    ])
    async def test_wmo_code_maps_correctly(self, code: int, expected: str):
        days = [_today_plus(0)]
        session = _make_session(_make_daily_response(days, weather_code=[code]))

        result = await fetch_open_meteo_daily(session, 48.21, 16.37)

        assert result[0]["condition"] == expected

    async def test_unknown_wmo_code_falls_back_to_partlycloudy(self):
        days = [_today_plus(0)]
        session = _make_session(_make_daily_response(days, weather_code=[9999]))

        result = await fetch_open_meteo_daily(session, 48.21, 16.37)

        assert result[0]["condition"] == "partlycloudy"

    async def test_null_weather_code_falls_back_to_partlycloudy(self):
        days = [_today_plus(0)]
        session = _make_session(_make_daily_response(days, weather_code=[None]))

        result = await fetch_open_meteo_daily(session, 48.21, 16.37)

        assert result[0]["condition"] == "partlycloudy"


# ---------------------------------------------------------------------------
# Tagessymbol nach derselben Regel wie bei den GeoSphere-Tagen
# ---------------------------------------------------------------------------

class TestDayCondition:
    """lon 16.37, Versatz 1 h: Das Tagesfenster sind die Stunden 6–20 der Antwort."""

    @staticmethod
    async def _condition(codes: dict[int, int], *, cloud: float = 10, **daily) -> str:
        """codes: WMO-Code je Stunde, sonst 0. daily: Tageswerte."""
        day = _today_plus(1)
        hourly_codes = [codes.get(hour, 0) for hour in range(24)]
        values = {"weather_code": max(hourly_codes), "precipitation_sum": 0.0, **daily}
        response = _make_daily_response([day], **{key: [v] for key, v in values.items()})
        response["hourly"] = _hourly_for(day, [cloud] * 24)
        response["hourly"]["weather_code"] = hourly_codes
        [entry] = await fetch_open_meteo_daily(_make_session(response), 48.21, 16.37)
        return entry["condition"]

    async def test_a_little_rain_at_night_does_not_make_a_rainy_day(self):
        """St. Pölten, 1.1.2027: 0,2 mm um 22 und 23 Uhr, tagsüber Sonne."""
        assert await self._condition({22: 51, 23: 51}, precipitation_sum=0.2) == "sunny"

    @pytest.mark.parametrize(("hour", "expected"), [
        (5, "sunny"), (6, "rainy"), (20, "rainy"), (21, "sunny"),
    ])
    async def test_drizzle_counts_during_the_day(self, hour, expected):
        assert await self._condition({hour: 51}, precipitation_sum=0.2) == expected

    async def test_a_wet_night_makes_a_rainy_day(self):
        assert await self._condition({2: 61}, precipitation_sum=1.0) == "rainy"

    async def test_thunderstorm_counts_at_night(self):
        assert await self._condition({2: 95}, precipitation_sum=0.2) == "lightning-rainy"

    @pytest.mark.parametrize(("total", "snowfall_cm", "expected"), [
        (4.0, 2.8, "snowy"),         # 0,7 cm Schnee sind 1 mm Wasser
        (18.2, 5.39, "snowy-rainy"),  # 7,7 mm Schnee, 10,5 mm Regen
        (11.7, 0.0, "pouring"),
        (5.6, 0.14, "rainy"),        # 0,2 mm Schnee fallen nicht ins Gewicht
        (1.2, 0.28, "snowy-rainy"),  # genau ein Drittel Schnee
        (1.0, 0.77, "snowy"),        # gerundet mehr Schnee als Summe
        (1.2, None, "rainy"),
    ])
    async def test_total_splits_into_rain_and_snow(self, total, snowfall_cm, expected):
        condition = await self._condition(
            {12: 61}, precipitation_sum=total, snowfall_sum=snowfall_cm
        )
        assert condition == expected

    @pytest.mark.parametrize(("cloud", "expected"), [
        (50, "sunny"), (51, "partlycloudy"), (87, "partlycloudy"), (88, "cloudy"),
    ])
    async def test_dry_day_follows_the_daytime_cloud_cover(self, cloud, expected):
        """Ein paar trübe oder neblige Stunden bestimmen das Symbol nicht."""
        assert await self._condition({7: 45, 8: 3}, cloud=cloud) == expected

    @pytest.mark.parametrize(("cloud", "expected"), [(10, "windy"), (95, "windy-variant")])
    async def test_strong_wind_on_a_dry_day(self, cloud, expected):
        assert await self._condition({}, cloud=cloud, wind_speed_10m_max=10.1) == expected

    @pytest.mark.parametrize("hours", [
        [None] * 24,
        [0, 0] + [None] * 22,  # nur Nachtstunden
    ])
    async def test_daily_code_without_daytime_codes(self, hours):
        assert await self._partial(hours, daily_code=61) == "rainy"

    async def test_thunderstorm_in_a_missing_hour(self):
        """Der Tagescode kennt das Gewitter, auch wenn seine Stunde fehlt."""
        assert await self._partial([0] * 23 + [None], daily_code=95) == "lightning-rainy"

    @staticmethod
    async def _partial(hours: list, *, daily_code: int) -> str:
        day = _today_plus(1)
        response = _make_daily_response(
            [day], weather_code=[daily_code], precipitation_sum=[0.4], cloud_cover_mean=[40]
        )
        response["hourly"] = _hourly_for(day, [40] * 24)
        response["hourly"]["weather_code"] = hours
        [entry] = await fetch_open_meteo_daily(_make_session(response), 48.21, 16.37)
        return entry["condition"]

    async def test_same_day_as_geosphere_gives_the_same_condition(self):
        """Gleiche Stunden, einmal als sy und einmal als WMO-Code."""
        day = date(2027, 1, 15)
        start = datetime(2027, 1, 14, 23, tzinfo=timezone.utc)
        for hour in range(24):
            entries = [
                {
                    "datetime": (start + timedelta(hours=h)).isoformat(),
                    "tcc": 0.6, "rain_acc": 0.3 if h == hour else 0.0, "snow_acc": 0.0,
                    "sy": 8 if h == hour else 3, "u10m": 1.0, "v10m": 0.0,
                }
                for h in range(24)
            ]
            [summary] = [
                s for s in summarize_days(entries, start, 16.37, symbols=True) if s.day == day
            ]
            condition = await self._condition({hour: 51}, cloud=60, precipitation_sum=0.3)
            assert condition == summary.condition, hour


# ---------------------------------------------------------------------------
# Past-date filter
# ---------------------------------------------------------------------------

class TestPastDateFilter:
    async def test_past_dates_excluded(self):
        yesterday = (_today() - timedelta(days=1)).isoformat()
        days = [yesterday, _today_plus(0)]
        session = _make_session(_make_daily_response(days, weather_code=[0, 0]))

        result = await fetch_open_meteo_daily(session, 48.21, 16.37)

        assert len(result) == 1
        assert datetime.fromisoformat(result[0]["datetime"]).date() == _today()

    async def test_all_past_returns_empty(self):
        days = [(_today() - timedelta(days=i)).isoformat() for i in range(1, 4)]
        session = _make_session(_make_daily_response(days, weather_code=[0] * 3))

        result = await fetch_open_meteo_daily(session, 48.21, 16.37)

        assert result == []


# ---------------------------------------------------------------------------
# Error propagation
# ---------------------------------------------------------------------------

class TestErrorPropagation:
    async def test_client_error_propagates(self):
        session = MagicMock(spec=aiohttp.ClientSession)
        ctx = MagicMock()
        ctx.__aenter__ = AsyncMock(side_effect=aiohttp.ClientError("network error"))
        ctx.__aexit__ = AsyncMock(return_value=False)
        session.get = MagicMock(return_value=ctx)

        with pytest.raises(aiohttp.ClientError):
            await fetch_open_meteo_daily(session, 48.21, 16.37)

    async def test_raise_for_status_propagates(self):
        response = AsyncMock()
        response.raise_for_status = MagicMock(side_effect=aiohttp.ClientResponseError(
            request_info=MagicMock(), history=(), status=429
        ))
        response.__aenter__ = AsyncMock(return_value=response)
        response.__aexit__ = AsyncMock(return_value=False)
        session = MagicMock(spec=aiohttp.ClientSession)
        session.get = MagicMock(return_value=response)

        with pytest.raises(aiohttp.ClientResponseError):
            await fetch_open_meteo_daily(session, 48.21, 16.37)

    async def test_missing_daily_key_raises_key_error(self):
        """Response without 'daily' key propagates KeyError to the coordinator."""
        session = _make_session({"latitude": 48.21, "utc_offset_seconds": 3600})  # no 'daily' key

        with pytest.raises(KeyError):
            await fetch_open_meteo_daily(session, 48.21, 16.37)


# ---------------------------------------------------------------------------
# Österreichische Kalendertage (#156)
# ---------------------------------------------------------------------------

class TestLocalDays:
    @pytest.fixture
    def clock(self, monkeypatch):
        class _Clock(datetime):
            current = None

            @classmethod
            def now(cls, tz=None):
                return cls.current

        monkeypatch.setattr(open_meteo_api, "datetime", _Clock)
        return lambda text: setattr(
            _Clock, "current", datetime.fromisoformat(text).replace(tzinfo=timezone.utc)
        )

    async def test_requests_local_days(self):
        session = _make_session(_make_daily_response([], weather_code=[]))
        await fetch_open_meteo_daily(session, 48.21, 16.37)
        assert session.get.call_args.kwargs["params"]["timezone"] == "Europe/Vienna"

    @pytest.mark.parametrize(("now", "first"), [
        ("2026-07-14T22:30", "2026-07-15"),  # 0:30 Uhr Sommerzeit
        ("2026-07-14T21:30", "2026-07-14"),
        ("2027-01-14T23:30", "2027-01-15"),  # 0:30 Uhr Winterzeit
        ("2027-01-14T22:30", "2027-01-14"),
    ])
    async def test_today_is_the_local_day(self, clock, now, first):
        clock(now)
        days = [f"{first[:8]}{day}" for day in ("14", "15", "16")]
        session = _make_session(_make_daily_response(days, weather_code=[0, 0, 0]))
        result = await fetch_open_meteo_daily(session, 48.21, 16.37)
        assert result[0]["datetime"][:10] == first

    @pytest.mark.parametrize("offset_hours", [1, 2])
    async def test_window_and_sun_times_use_the_offset(self, offset_hours):
        """Das Fenster sind die UTC-Stunden 5–19, unabhängig vom Versatz der Antwort."""
        day = _today_plus(1)
        values = [90 if 5 <= hour - offset_hours <= 19 else 0 for hour in range(24)]
        response = _make_daily_response(
            [day], weather_code=[3], cloud_cover_mean=[56.0],
            sunrise=[f"{day}T05:10"], sunset=[None],
        )
        response["utc_offset_seconds"] = offset_hours * 3600
        response["hourly"] = _hourly_for(day, values)
        [entry] = await fetch_open_meteo_daily(_make_session(response), 48.21, 16.37)
        assert entry["cloud_coverage"] == 90
        assert entry["sunrise"] == f"{day}T0{5 - offset_hours}:10"
        assert "sunset" not in entry

    @pytest.mark.parametrize("offset", [None, "3600", True, "fehlt"])
    async def test_unusable_offset_is_an_error(self, offset):
        response = _make_daily_response([_today_plus(0)], weather_code=[0])
        response["utc_offset_seconds"] = offset
        if offset == "fehlt":
            del response["utc_offset_seconds"]
        with pytest.raises(ValueError, match="utc_offset_seconds"):
            await fetch_open_meteo_daily(_make_session(response), 48.21, 16.37)
