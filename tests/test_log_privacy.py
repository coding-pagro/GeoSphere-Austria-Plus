"""Keine genauen Koordinaten in Log und Fehlermeldungen (#162)."""
from __future__ import annotations

import itertools
import logging
import re
import time
import traceback
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from custom_components.geosphere_austria_plus import api as api_module
from custom_components.geosphere_austria_plus import coordinator as c
from custom_components.geosphere_austria_plus import open_meteo_api
from custom_components.geosphere_austria_plus.api import (
    GeoSphereApi,
    GeoSphereApiError,
    GeoSphereOutOfDomainError,
    describe_error,
    redact_location,
)

LOGGER = "custom_components.geosphere_austria_plus"
NOW = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)
DAY = NOW - timedelta(hours=12)
POINTS = [(48.207, 16.374), (48.2082, 16.3738), (48.20817, 16.37382)]


@pytest.mark.parametrize(("text", "expected"), [
    # Koordinaten in jeder Schreibweise
    ("Punkt 48.20817, 16.37382", "Punkt 48.21, 16.37"),
    ("Punkt 48.20817,16.37382.", "Punkt 48.21,16.37."),
    ("-0.00123 und +16.3738", "0.0 und 16.37"),
    ("48.20000", "48.2"),
    ("1:48.20817", "1:48.21"),
    ("inca:48.20817", "inca:48.21"),
    ("lat_lon=48.20817%2C16.37382", "lat_lon=48.21,16.37"),
    ("4.820817e1", "48.21"),
    ("4820817e-5", "48.21"),
    ("lat_lon=4820817e-5%2C1637382e-5", "lat_lon=48.21,16.37"),
    ("lat=48%2E20817&lon=16%2e37382", "lat=48.21&lon=16.37"),
    # Dezimalkomma: gekürzt statt gerundet
    ("lat=48,20817; lon=16,37382", "lat=48,20; lon=16,37"),
    ("48,207,16,374", "48,20,16,37"),
    ("(48,207,116,37382)", "(48,20,11,37)"),
    ("48,20817,16,374.", "48,20,16,37."),
    ("48,2,16,374 und 48,21,16,37", "48,2,16,37 und 48,21,16,37"),
    ("171,48,207,-16,374", "171,48,20,-16,37"),
    ("48,207, 16,374; 48,207;-16,374", "48,20, 16,37; 48,20;-16,37"),
    ("48,207,16.374 und 48.207,16,374", "48,20,16.37 und 48.21,16,37"),
    ("48,16.374", "48,16.37"),
    ("lat_lon=48%2C207%2c16%2C374", "lat_lon=48,20,16,37"),
    ("lat=48%2C207%3B%20lon=%2D16%2E374", "lat=48,20; lon=-16.37"),
    ("48.207%2016.374", "48.21 16.37"),
    # Kennung eines Standorts und andere Verbindungen
    ("48.20817_16.37382", "48.21_16.37"),
    ("48,20817_16,37382", "48,20_16,37"),
    ("48.20817-16.37382E", "48.21-16.37E"),
    ("48,20817-16,37382-1", "48,20-16,37-1"),
    # Uhrzeit davor
    ("12:00:00,48.20817,16.37382", "12:00:00,48.21,16.37"),
    ("12:00:00%2C48.20817%2C16.37382", "12:00:00,48.21,16.37"),
    ("12:00:00,48,207,16,374", "12:00:00,48,20,16,37"),
    ("12:00:00.123456+00:00 und 12:00:00,123", "12:00:00.12+00:00 und 12:00:00,12"),
    ("12:00:00,48,1e-05 und 48,12e-05", "12:00:00,48,0.0 und 48,0.0"),
    ("12:00:00%2C48%2C1e-05", "12:00:00,48,0.0"),
    ("12:30:48207e-3 und 12:30:12e-05", "12:30:48.21 und 12:30:0.0"),
    # Adressen verlieren nur ihre Abfrage
    ("url='https://a.at/v1/x?lat_lon=48.20817,16.37382'", "url='https://a.at/v1/x'"),
    ("(http://a.at/x?lat=48.20817) Ende", "(http://a.at/x) Ende"),
    ("http://a.at/x(1)?lat=48.20817", "http://a.at/x(1)?lat=48.21"),
    ("503, url=https://a.at/x?lon=16.37382&lat=48.20817 weg", "503, url=https://a.at/x weg"),
    # Alles andere bleibt
    ("48.21, 16.3 und 5", "48.21, 16.3 und 5"),
    ("192.168.178.21", "192.168.178.21"),
    ("Version 2024.11.123", "Version 2024.11.123"),
    ("2026-12-29 12:00:00+00:00", "2026-12-29 12:00:00+00:00"),
    ("a12e5f 11e5x nwp-v2-1h-1km", "a12e5f 11e5x nwp-v2-1h-1km"),
    ("550e8400-41e2-41d4-a716-446655440000", "550e8400-41e2-41d4-a716-446655440000"),
    ("1234567e-1234-41d4-a716-44665544000e", "1234567e-1234-41d4-a716-44665544000e"),
    ("11035,11036 und 48.2,1637", "11035,11036 und 48.2,1637"),
    ("1,2,3,4", "1,2,3,4"),
    ("Kennung 41e2", "Kennung 41e2"),
    ("1.0e999", "1.0e999"),
])
def test_redact_location(text, expected):
    assert redact_location(text) == expected


BEFORE = [
    "", "5,", "171.5,", "11035,", "x=", "[", "-", "12:00:00,", "12:00:00.123,", "12:30:",
    "2026-12-29,", "10.0.0.1,", "1e-5,", "%20", "http://a.at/", "http://a.at/x(1)?p=",
]
BETWEEN = [",", ", ", ";", " ", ":", ",-", "/", "%2C", "&lon=", "],["]
AFTER = ["", ",171", ",171.5", ".", "]", "°E", ",12:00:00", "/x"]


def _notations(whole, decimals):
    return [
        *(f"{whole}{mark}{decimals}" for mark in (".", ",", "%2E", "%2C")),
        f"{whole}{decimals}e-{len(decimals)}",
        f"{whole}0,{decimals}E-01",
        f"{whole[0]}.{whole[1]}{decimals}e+01",
        "12e-05",
    ]


@pytest.mark.parametrize("lon", _notations("16", "374") + ["16.37382", "16,3"])
@pytest.mark.parametrize("lat", _notations("48", "207") + ["48.20817", "48,2", "48"])
def test_no_context_keeps_an_exact_coordinate(lat, lon):
    """Jede Schreibweise mit jedem Text davor, dazwischen und danach."""
    exact = re.compile(r"(?<!\d)(48|16)[.,]\d{3}|(4\.8|1\.6)\d{2}|\d[eE]-\d")
    leaks = [
        text
        for before, between, after in itertools.product(BEFORE, BETWEEN, AFTER)
        if exact.search(redact_location(text := f"{before}{lat}{between}{lon}{after}"))
    ]
    assert leaks == []


@pytest.mark.parametrize("text", [
    "+" * 200_000,
    "http://" * 30_000,
    "1e-" + "1" * 200_000 + "x",
    "48,207," * 30_000,
], ids=["Vorzeichen", "Adressen", "Exponent", "Kommas"])
def test_long_texts_do_not_block(text):
    """Quadratischer Aufwand bräuchte hier 40 Sekunden und mehr."""
    start = time.perf_counter()
    redact_location(text)
    assert time.perf_counter() - start < 5


def test_error_texts_are_redacted():
    text = "Requested point 48.20817, 16.37382 is outside"
    assert str(GeoSphereApiError(text)) == "Requested point 48.21, 16.37 is outside"
    assert str(GeoSphereOutOfDomainError(text)) == "Requested point 48.21, 16.37 is outside"
    assert describe_error(ValueError(text)) == "Requested point 48.21, 16.37 is outside"


def _secrets(lat, lon):
    return str(lat), str(lon)


def _assert_private(text, lat, lon):
    for secret in _secrets(lat, lon):
        assert secret not in text


@pytest.fixture
async def server(monkeypatch):
    """Nachgestellte API; `reply` bestimmt Status und Inhalt jeder Antwort."""
    reply = {"status": 503, "json": {}}

    async def _handler(_request):
        return web.json_response(reply["json"], status=reply["status"])

    app = web.Application()
    app.router.add_route("*", "/{path:.*}", _handler)
    test_server = TestServer(app)
    await test_server.start_server()
    base = str(test_server.make_url("/api")).rstrip("/")
    monkeypatch.setattr(api_module, "API_BASE", base)
    monkeypatch.setattr(api_module, "WARNINGS_API_BASE", base)
    monkeypatch.setattr(open_meteo_api, "OPEN_METEO_API_BASE", base)
    async with aiohttp.ClientSession() as session:
        yield reply, session
    await test_server.close()


@pytest.mark.parametrize(("lat", "lon"), POINTS)
@pytest.mark.parametrize(("method", "args"), [
    ("get_stations", lambda lat, lon: ()),
    ("get_current", lambda lat, lon: ("11035",)),
    ("get_precipitation_today", lambda lat, lon: ("11035", DAY, NOW)),
    ("get_precipitation_today_location", lambda lat, lon: (lat, lon, DAY, NOW)),
    ("get_current_location", lambda lat, lon: (lat, lon, NOW)),
    ("get_rain_nowcast", lambda lat, lon: (lat, lon, NOW)),
    ("get_forecast", lambda lat, lon: (lat, lon, "nwp-v2-1h-1km")),
    ("get_warnings", lambda lat, lon: (lat, lon)),
    ("get_air_quality", lambda lat, lon: (lat, lon)),
])
async def test_http_error_hides_the_address(server, method, args, lat, lon):
    """Auch die Ausnahmekette: Home Assistant schreibt sie auf Debug-Stufe."""
    _, session = server
    with pytest.raises(GeoSphereApiError, match="503") as exc:
        await getattr(GeoSphereApi(session), method)(*args(lat, lon))
    text = "".join(traceback.format_exception(exc.value))
    assert "ClientResponseError" not in text
    _assert_private(text, lat, lon)


def _location_coordinators(hass, lat, lon):
    return [
        c.GeoSpherePrecipitationLocationCoordinator(hass, lat, lon),
        c.GeoSphereLocationCurrentCoordinator(hass, lat, lon),
        c.GeoSphereRainNowcastCoordinator(hass, lat, lon),
        c.GeoSphereForecastCoordinator(hass, lat, lon, "nwp-v2-1h-1km"),
        c.GeoSphereWarningsCoordinator(hass, lat, lon),
        c.GeoSphereAirQualityCoordinator(hass, lat, lon),
        c.GeoSphereOpenMeteoDailyCoordinator(hass, lat, lon),
    ]


@pytest.mark.parametrize(("lat", "lon"), POINTS)
@pytest.mark.parametrize("reply_with", [
    {"status": 503, "json": {}},
    {"status": 400, "json": {"detail": "Bad point 48.20817, 16.37382 for this parameter"}},
    {"status": 400, "json": {"detail": "not found: {lat_lon=4820817e-5%2C1637382e-5}"}},
])
async def test_coordinators_log_nothing_exact(server, reply_with, lat, lon, caplog):
    reply, session = server
    reply.update(reply_with)
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    with patch.object(c, "async_get_clientsession", return_value=session):
        coordinators = _location_coordinators(MagicMock(), lat, lon)
    for coordinator in coordinators:
        _assert_private(coordinator.name, lat, lon)
        with pytest.raises(c.UpdateFailed) as exc:
            await coordinator._async_update_data()
        text = "".join(traceback.format_exception(exc.value)) + str(
            exc.value.translation_placeholders
        )
        _assert_private(text, lat, lon)
        # Koordinaten aus dem Fehlertext der API, unabhängig vom eigenen Standort
        for other in ("48.20817", "16.37382", "4820817e-5", "1637382e-5"):
            assert other not in text + caplog.text
    assert len([r for r in caplog.records if "Retry in 1 min" in r.getMessage()]) == 7
    _assert_private(caplog.text, lat, lon)


async def test_out_of_domain_and_own_messages(server, caplog):
    lat, lon = POINTS[2]
    reply, session = server
    reply.update(status=400, json={
        "detail": f"Requested point {lat}, {lon} is outside of dataset bounds!"
    })
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    with patch.object(c, "async_get_clientsession", return_value=session):
        precipitation, current, rain, *_ = _location_coordinators(MagicMock(), lat, lon)
    for coordinator in (precipitation, current, rain):
        coordinator.update_interval = timedelta(minutes=15)
        with pytest.raises(c.UpdateFailed) as exc:
            await coordinator._async_update_data()
        _assert_private("".join(traceback.format_exception(exc.value)), lat, lon)
    assert caplog.text.count("keine weiteren Abrufe") == 3

    with patch.object(c, "async_get_clientsession", return_value=session):
        precipitation, current, rain, *_ = _location_coordinators(MagicMock(), lat, lon)
    precipitation._log_missing_rr()
    current._api.get_current_location = AsyncMock(
        return_value={"analysis_time": None, "record": {}}
    )
    await current._async_update_data()
    rain._api.get_rain_nowcast = AsyncMock(
        return_value={"reference_time": NOW - timedelta(days=9), "steps": []}
    )
    await rain._async_update_data()
    # Gerundet stehen sie da, damit mehrere Standorte unterscheidbar bleiben.
    assert caplog.text.count("für 48.21, 16.37") == 3
    _assert_private(caplog.text, lat, lon)


async def test_station_series_and_stored_counter(caplog):
    lat, lon = POINTS[2]
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    forecast = c.GeoSphereForecastCoordinator(MagicMock(), lat, lon, "nwp-v2-1h-1km")
    forecast._api.get_forecast = AsyncMock(side_effect=RuntimeError(f"Punkt {lat}, {lon}"))
    assert await forecast._fetch_station_series((lat, lon)) is None
    assert "Vorhersage am Stationspunkt" in caplog.text

    from custom_components.geosphere_austria_plus.sensor import (
        GeoSpherePrecipitationTotalSensor,
    )
    sensor = GeoSpherePrecipitationTotalSensor(MagicMock(data=None), "id", "Wien")
    sensor.entity_id = "sensor.total"
    sensor.async_get_last_extra_data = AsyncMock(return_value=MagicMock())
    with patch(
        "custom_components.geosphere_austria_plus.sensor.PrecipitationTotal.from_dict",
        side_effect=ValueError(f"inca:{lat},{lon}"),
    ):
        await sensor.async_added_to_hass()
    assert "Gespeicherter Zählerstand" in caplog.text
    _assert_private(caplog.text, lat, lon)
