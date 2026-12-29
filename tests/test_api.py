"""Tests for GeoSphereApi – parsing methods (sync) and HTTP methods (async)."""
import asyncio
from datetime import datetime, timedelta, timezone
import pytest
from unittest.mock import AsyncMock, MagicMock

import aiohttp

from custom_components.geosphere_austria_plus.api import (
    GeoSphereApi,
    GeoSphereApiError,
    describe_error,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_api() -> GeoSphereApi:
    return GeoSphereApi(session=MagicMock())


def _make_mock_response(json_data: dict, *, raise_for_status=None):
    """Return an async context manager mock that yields a response."""
    resp = AsyncMock()
    resp.json = AsyncMock(return_value=json_data)
    if raise_for_status:
        resp.raise_for_status = MagicMock(side_effect=raise_for_status)
    else:
        resp.raise_for_status = MagicMock()
    resp.__aenter__ = AsyncMock(return_value=resp)
    resp.__aexit__ = AsyncMock(return_value=False)
    return resp


# ---------------------------------------------------------------------------
# _parse_station_geojson
# ---------------------------------------------------------------------------

class TestParseStationGeoJSON:
    def test_returns_last_value_for_each_param(self):
        api = _make_api()
        data = {
            "features": [
                {
                    "geometry": {"coordinates": [16.37, 48.21, 200.0]},
                    "properties": {
                        "parameters": {
                            "TL": {"data": [11.0, 12.5]},
                            "RF": {"data": [75.0]},
                        }
                    },
                }
            ]
        }
        result = api._parse_station_geojson(data, "11035")
        assert result["TL"] == 12.5  # last value
        assert result["RF"] == 75.0

    def test_extracts_coordinates(self):
        api = _make_api()
        data = {
            "features": [
                {
                    "geometry": {"coordinates": [16.37, 48.21, 200.0]},
                    "properties": {"parameters": {}},
                }
            ]
        }
        result = api._parse_station_geojson(data, "11035")
        assert result["_lon"] == 16.37
        assert result["_lat"] == 48.21
        assert result["_alt"] == 200.0

    def test_no_altitude_in_coords(self):
        api = _make_api()
        data = {
            "features": [
                {
                    "geometry": {"coordinates": [16.37, 48.21]},
                    "properties": {"parameters": {}},
                }
            ]
        }
        result = api._parse_station_geojson(data, "11035")
        assert result["_lon"] == 16.37
        assert result["_lat"] == 48.21
        assert "_alt" not in result

    def test_empty_param_data_skips_key(self):
        """Station liefert den Parameter-Slot ohne Messwerte (z.B. TB1 an
        Stationen ohne Bodensonde) → Key wird gar nicht gesetzt, damit der
        Sensor 'unavailable' zeigt statt 'unknown'."""
        api = _make_api()
        data = {
            "features": [
                {
                    "geometry": {"coordinates": [16.37, 48.21]},
                    "properties": {
                        "parameters": {
                            "TL": {"data": [12.0]},
                            "TB1": {"data": []},  # no soil probe at this station
                        }
                    },
                }
            ]
        }
        result = api._parse_station_geojson(data, "11035")
        assert result["TL"] == 12.0
        assert "TB1" not in result

    def test_explicit_none_value_kept(self):
        """values[-1] == None (transient measurement gap, array non-empty)
        → Key is set with value None → Sensor shows 'unknown' rather than
        flipping to 'unavailable'."""
        api = _make_api()
        data = {
            "features": [
                {
                    "geometry": {"coordinates": [16.37, 48.21]},
                    "properties": {"parameters": {"TL": {"data": [12.0, None]}}},
                }
            ]
        }
        result = api._parse_station_geojson(data, "11035")
        assert "TL" in result
        assert result["TL"] is None

    def test_empty_features_raises(self):
        api = _make_api()
        with pytest.raises(GeoSphereApiError):
            api._parse_station_geojson({"features": []}, "11035")

    def test_missing_features_key_raises(self):
        api = _make_api()
        with pytest.raises(GeoSphereApiError):
            api._parse_station_geojson({}, "11035")


# ---------------------------------------------------------------------------
# _parse_forecast_geojson
# ---------------------------------------------------------------------------

def _make_forecast_payload(timestamps, **param_data):
    """Erstellt eine realistische API-Antwort im tatsächlichen GeoJSON-Format."""
    return {
        "timestamps": timestamps,
        "features": [
            {
                "properties": {
                    "parameters": {
                        name: {"name": name, "unit": "", "data": values}
                        for name, values in param_data.items()
                    }
                }
            }
        ],
    }


class TestParseForecastGeoJSON:
    def test_basic_parsing(self):
        api = _make_api()
        data = _make_forecast_payload(
            ["2024-06-01T00:00:00Z", "2024-06-01T01:00:00Z", "2024-06-01T02:00:00Z"],
            t2m=[10.0, 11.0, 12.0],
            rain_acc=[0.0, 0.5, 1.0],
        )
        result = api._parse_forecast_geojson(data)
        assert len(result) == 3
        assert result[0]["datetime"] == "2024-06-01T00:00:00Z"
        assert result[0]["t2m"] == 10.0
        assert result[1]["rain_acc"] == 0.5
        assert result[2]["t2m"] == 12.0

    def test_empty_features_returns_empty_list(self):
        api = _make_api()
        assert api._parse_forecast_geojson({"timestamps": ["2024-06-01T00:00:00Z"], "features": []}) == []

    def test_missing_features_returns_empty_list(self):
        api = _make_api()
        assert api._parse_forecast_geojson({}) == []

    def test_no_timestamps_returns_empty_list(self):
        api = _make_api()
        data = {
            "features": [{"properties": {"parameters": {"t2m": {"data": [10.0]}}}}]
        }
        assert api._parse_forecast_geojson(data) == []

    def test_short_data_array_fills_none(self):
        api = _make_api()
        data = _make_forecast_payload(
            ["2024-06-01T00:00:00Z", "2024-06-01T01:00:00Z", "2024-06-01T02:00:00Z"],
            t2m=[10.0, 11.0, 12.0],
            rain_acc=[0.5],  # kürzer als timestamps
        )
        result = api._parse_forecast_geojson(data)
        assert result[0]["rain_acc"] == 0.5
        assert result[1]["rain_acc"] is None
        assert result[2]["rain_acc"] is None

    def test_multiple_params_all_mapped(self):
        api = _make_api()
        data = _make_forecast_payload(
            ["2024-06-01T00:00:00Z", "2024-06-01T01:00:00Z"],
            t2m=[5.0, 6.0],
            u10m=[1.0, 2.0],
        )
        result = api._parse_forecast_geojson(data)
        assert len(result) == 2
        assert result[0]["t2m"] == 5.0
        assert result[0]["u10m"] == 1.0
        assert result[1]["u10m"] == 2.0


# ---------------------------------------------------------------------------
# Async HTTP methods
# ---------------------------------------------------------------------------

class TestExtractMissingParams:
    def test_extracts_single_param(self):
        from custom_components.geosphere_austria_plus.api import GeoSphereApi
        result = GeoSphereApi._extract_missing_params("Parameters {'SH'} do not exist or access is denied")
        assert result == {"SH"}

    def test_extracts_multiple_params(self):
        from custom_components.geosphere_austria_plus.api import GeoSphereApi
        result = GeoSphereApi._extract_missing_params("Parameters {'SCHNEE', 'FFX'} do not exist or access is denied")
        assert result == {"SCHNEE", "FFX"}

    def test_no_braces_returns_empty(self):
        from custom_components.geosphere_austria_plus.api import GeoSphereApi
        assert GeoSphereApi._extract_missing_params("some other error") == set()

    def test_logs_warning_when_parameter_message_but_no_brace_set(self, caplog):
        """API-Änderung erkennen: 'Parameter' im Detail aber kein {…}-Set."""
        from custom_components.geosphere_austria_plus.api import GeoSphereApi
        import logging
        caplog.set_level(logging.WARNING, logger="custom_components.geosphere_austria_plus.api")
        result = GeoSphereApi._extract_missing_params(
            "Parameter SH is not available (new API error format!)"
        )
        assert result == set()
        # Eine Warnung muss aufgetaucht sein, die den Detail-String enthält.
        assert any(
            "parameter" in r.message.lower() and "new api error format" in r.message.lower()
            for r in caplog.records
        )

    def test_no_log_when_detail_is_unrelated(self, caplog):
        """Allgemeine 400er ohne Parameter-Bezug dürfen NICHT als Regex-Bruch geloggt werden."""
        from custom_components.geosphere_austria_plus.api import GeoSphereApi
        import logging
        caplog.set_level(logging.WARNING, logger="custom_components.geosphere_austria_plus.api")
        result = GeoSphereApi._extract_missing_params("Invalid station id")
        assert result == set()
        assert caplog.records == []


class TestGetCurrent:
    async def test_success_calls_parse(self):
        payload = {
            "features": [
                {
                    "geometry": {"coordinates": [16.37, 48.21, 200.0]},
                    "properties": {
                        "parameters": {"TL": {"data": [15.0]}}
                    },
                }
            ]
        }
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(payload))
        api = GeoSphereApi(session)

        result = await api.get_current("11035")
        assert result["TL"] == 15.0
        assert result["_lat"] == 48.21

    async def test_http_error_raises_api_error(self):
        resp = AsyncMock()
        resp.__aenter__ = AsyncMock(
            side_effect=aiohttp.ClientError("network failure")
        )
        resp.__aexit__ = AsyncMock(return_value=False)

        session = MagicMock()
        session.get = MagicMock(return_value=resp)
        api = GeoSphereApi(session)

        with pytest.raises(GeoSphereApiError, match="Fehler beim Abrufen aktueller"):
            await api.get_current("11035")

    async def test_timeout_raises_api_error(self):
        resp = AsyncMock()
        resp.__aenter__ = AsyncMock(side_effect=asyncio.TimeoutError())
        resp.__aexit__ = AsyncMock(return_value=False)

        session = MagicMock()
        session.get = MagicMock(return_value=resp)
        api = GeoSphereApi(session)

        with pytest.raises(GeoSphereApiError):
            await api.get_current("11035")

    async def test_retries_without_unsupported_params_on_400(self):
        """Station ohne FFX/SCHNEE liefert beim ersten Versuch HTTP 400, beim zweiten 200."""
        success_payload = {
            "features": [
                {
                    "geometry": {"coordinates": [14.0, 47.5]},
                    "properties": {"parameters": {"TL": {"data": [12.0]}}},
                }
            ]
        }

        resp_400 = AsyncMock()
        resp_400.status = 400
        resp_400.json = AsyncMock(return_value={"detail": "Parameters {'SCHNEE', 'FFX'} do not exist or access is denied"})
        resp_400.raise_for_status = MagicMock()
        resp_400.__aenter__ = AsyncMock(return_value=resp_400)
        resp_400.__aexit__ = AsyncMock(return_value=False)

        resp_200 = AsyncMock()
        resp_200.status = 200
        resp_200.json = AsyncMock(return_value=success_payload)
        resp_200.raise_for_status = MagicMock()
        resp_200.__aenter__ = AsyncMock(return_value=resp_200)
        resp_200.__aexit__ = AsyncMock(return_value=False)

        session = MagicMock()
        session.get = MagicMock(side_effect=[resp_400, resp_200])
        api = GeoSphereApi(session)

        result = await api.get_current("11389")
        assert result["TL"] == 12.0
        assert session.get.call_count == 2
        # Zweiter Aufruf darf SCHNEE und FFX nicht enthalten
        first_url = session.get.call_args_list[0][0][0]
        second_url = session.get.call_args_list[1][0][0]
        assert "SCHNEE" in first_url
        assert "FFX" in first_url
        assert "SCHNEE" not in second_url
        assert "FFX" not in second_url


class TestGetForecast:
    async def test_success_returns_list(self):
        payload = _make_forecast_payload(
            ["2024-06-01T12:00:00Z", "2024-06-01T13:00:00Z"],
            **{"2t": [10.0, 11.0]},
        )
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(payload))
        api = GeoSphereApi(session)

        result = await api.get_forecast(48.21, 16.37, "nwp-v2-1h-1km")
        assert isinstance(result, list)
        assert result[0]["t2m"] == 10.0

    async def test_http_error_raises_api_error(self):
        resp = AsyncMock()
        resp.__aenter__ = AsyncMock(
            side_effect=aiohttp.ClientError("connection refused")
        )
        resp.__aexit__ = AsyncMock(return_value=False)

        session = MagicMock()
        session.get = MagicMock(return_value=resp)
        api = GeoSphereApi(session)

        with pytest.raises(GeoSphereApiError, match="Fehler beim Abrufen der Vorhersage"):
            await api.get_forecast(48.21, 16.37, "nwp-v2-1h-1km")

    async def test_nowcast_model_uses_different_params(self):
        """Nowcast model should NOT include cape/msl in the URL params."""
        payload = {"features": [{"properties": {"parameters": {}}}]}
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(payload))
        api = GeoSphereApi(session)

        await api.get_forecast(48.21, 16.37, "nowcast-v1-15min-1km")

        url_called = session.get.call_args[0][0]
        assert "cape" not in url_called
        assert "msl" not in url_called

    @pytest.mark.parametrize("model", ["nwp-v2-1h-1km", "ensemble-v2-1h-1km"])
    async def test_start_is_sent_in_utc(self, model):
        """Beginn der Reihe nur, wenn er angegeben ist (#156)."""
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response({"features": []}))
        api = GeoSphereApi(session)
        start = datetime(2026, 7, 15, tzinfo=timezone(timedelta(hours=2)))

        await api.get_forecast(48.21, 16.37, model, start)
        assert session.get.call_args[0][0].endswith("&start=2026-07-14T22:00")
        await api.get_forecast(48.21, 16.37, model)
        assert "start" not in session.get.call_args[0][0]

    async def test_nwp_model_uses_v2_params(self):
        """NWP v2 requests the GRIB short names incl. sy, snowlmt, cape and msl."""
        payload = {"features": [{"properties": {"parameters": {}}}]}
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(payload))
        api = GeoSphereApi(session)

        await api.get_forecast(48.21, 16.37, "nwp-v2-1h-1km")

        url_called = session.get.call_args[0][0]
        assert "/timeseries/forecast/nwp-v2-1h-1km?" in url_called
        params = url_called.split("parameters=")[1].split("&")[0].split(",")
        assert params == [
            "2t", "2r", "10u", "10v", "10fg", "rain", "sf", "tcc",
            "ssrd", "sy", "snowlmt", "cape", "msl",
        ]

    async def test_nwp_model_normalizes_names_and_units(self):
        """v2-Namen → interne Namen; tcc % → 0–1, msl Pa → hPa, Rest unverändert.

        Momentanwerte stehen an ihrem eigenen Zeitstempel, Intervallwerte
        (10fg, rain, sf, ssrd, sy) und tcc am folgenden — wie am Laufbeginn der API.
        """
        payload = _make_forecast_payload(
            ["2024-06-01T12:00:00Z", "2024-06-01T13:00:00Z"],
            **{
                "2t": [12.5, 13.0], "2r": [51.5, 50.0], "10u": [5.3, 5.0],
                "10v": [-1.8, -1.5], "10fg": [None, 11.5], "rain": [None, 0.4],
                "sf": [None, 0.1], "tcc": [91.5, 80.0], "ssrd": [None, 395.5],
                "sy": [None, 5.0], "snowlmt": [1271.1, 1300.0],
                "cape": [0.8, 0.9], "msl": [101793.85, 101800.0],
            },
        )
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(payload))

        result = await GeoSphereApi(session).get_forecast(48.21, 16.37, "nwp-v2-1h-1km")

        assert len(result) == 1
        assert result[0] == {
            "datetime": "2024-06-01T12:00:00Z",
            "t2m": 12.5,
            "rh2m": 51.5,
            "u10m": 5.3,
            "v10m": -1.8,
            "wind_gust_speed": 11.5,
            "rain_acc": 0.4,
            "snow_acc": 0.1,
            "tcc": pytest.approx(0.80),
            "grad": 395.5,
            "sy": 5.0,
            "snowlmt": 1271.1,
            "cape": 0.8,
            "pressure": 1017.9,
        }

    async def test_nwp_interval_values_move_to_interval_start(self):
        """Intervallwerte gelten für die Stunde, die am Zeitstempel endet.

        Sie werden einen Schritt vorgezogen und nicht de-akkumuliert: Würde
        noch wie bei v1 de-akkumuliert, ergäbe sich ein geklemmtes Delta
        (0.3 - 1.2 → 0.0) statt 0.3. Der letzte Zeitschritt entfällt.
        """
        payload = _make_forecast_payload(
            ["2024-06-01T00:00:00Z", "2024-06-01T01:00:00Z", "2024-06-01T02:00:00Z"],
            rain=[0.5, 1.2, 0.3],
            sf=[2.0, 0.5, 1.8],
            ssrd=[100.0, 300.0, 50.0],
            sy=[1.0, 8.0, 26.0],
            **{"10fg": [4.0, 9.0, 15.0], "2t": [10.0, 11.0, 12.0]},
        )
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(payload))

        result = await GeoSphereApi(session).get_forecast(48.21, 16.37, "nwp-v2-1h-1km")

        assert [e["datetime"] for e in result] == [
            "2024-06-01T00:00:00Z", "2024-06-01T01:00:00Z",
        ]
        assert [e["rain_acc"] for e in result] == [1.2, 0.3]
        assert [e["snow_acc"] for e in result] == [0.5, 1.8]
        assert [e["grad"] for e in result] == [300.0, 50.0]
        assert [e["sy"] for e in result] == [8.0, 26.0]
        assert [e["wind_gust_speed"] for e in result] == [9.0, 15.0]
        # Momentanwerte bleiben an ihrem Zeitstempel
        assert [e["t2m"] for e in result] == [10.0, 11.0]

    async def test_tcc_moves_with_the_weather_symbol(self):
        """tcc ist ein Momentanwert, die Bewölkungsstufen von sy geben aber tcc
        an sys eigenem Zeitstempel wieder. tcc wandert deshalb mit sy, damit
        Condition und cloud_coverage eines Eintrags zusammenpassen."""
        payload = _make_forecast_payload(
            ["2024-06-01T00:00:00Z", "2024-06-01T01:00:00Z", "2024-06-01T02:00:00Z"],
            sy=[None, 1.0, 5.0],
            tcc=[50.0, 5.0, 95.0],
        )
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(payload))

        result = await GeoSphereApi(session).get_forecast(48.21, 16.37, "nwp-v2-1h-1km")

        assert [e["sy"] for e in result] == [1.0, 5.0]
        assert [e["tcc"] for e in result] == [pytest.approx(0.05), pytest.approx(0.95)]

    async def test_single_timestep_yields_no_forecast(self):
        """Ein einzelner Zeitschritt hat keinen Nachfolger für die Intervallwerte."""
        payload = _make_forecast_payload(["2024-06-01T00:00:00Z"], **{"2t": [10.0]})
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(payload))

        result = await GeoSphereApi(session).get_forecast(48.21, 16.37, "nwp-v2-1h-1km")

        assert result == []

    async def test_ensemble_model_uses_percentile_params(self):
        """Ensemble v2 requests the _p50 variants of all NWP params except sy."""
        payload = {"features": [{"properties": {"parameters": {}}}]}
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(payload))

        await GeoSphereApi(session).get_forecast(48.21, 16.37, "ensemble-v2-1h-1km")

        url_called = session.get.call_args[0][0]
        params = url_called.split("parameters=")[1].split("&")[0].split(",")
        assert all(p.endswith("_p50") for p in params)
        assert "sy_p50" not in params
        assert {"2t_p50", "2r_p50", "10u_p50", "10fg_p50", "tcc_p50", "ssrd_p50", "msl_p50"} <= set(params)

    async def test_ensemble_model_normalizes_names_and_units(self):
        """Ensemble _p50-Namen werden auf dieselben internen Namen wie NWP abgebildet."""
        payload = _make_forecast_payload(
            ["2024-06-01T12:00:00Z", "2024-06-01T13:00:00Z"],
            **{
                "2t_p50": [12.2, 13.0], "2r_p50": [53.2, 50.0],
                "10u_p50": [5.0, 4.0], "10v_p50": [-1.4, -1.0],
                "10fg_p50": [None, 11.5], "rain_p50": [None, 0.5],
                "sf_p50": [None, 0.0], "tcc_p50": [52.5, 40.0],
                "ssrd_p50": [None, 345.2], "snowlmt_p50": [1128.0, 1100.0],
                "cape_p50": [0.6, 0.7], "msl_p50": [101834.03, 101900.0],
            },
        )
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(payload))

        result = await GeoSphereApi(session).get_forecast(48.21, 16.37, "ensemble-v2-1h-1km")

        assert result[0]["t2m"] == 12.2
        assert result[0]["rh2m"] == 53.2
        assert result[0]["u10m"] == 5.0
        assert result[0]["v10m"] == -1.4
        assert result[0]["wind_gust_speed"] == 11.5
        assert result[0]["rain_acc"] == 0.5
        assert result[0]["snow_acc"] == 0.0
        assert result[0]["tcc"] == pytest.approx(0.40)
        assert result[0]["grad"] == 345.2
        assert result[0]["snowlmt"] == 1128.0
        assert result[0]["cape"] == 0.6
        assert result[0]["pressure"] == 1018.3
        assert "sy" not in result[0]

    async def test_ensemble_interval_values_move_to_interval_start(self):
        """rain_p50/sf_p50 sind Intervallwerte: vorgezogen, aber nicht de-akkumuliert."""
        payload = _make_forecast_payload(
            ["2024-06-01T00:00:00Z", "2024-06-01T01:00:00Z", "2024-06-01T02:00:00Z"],
            rain_p50=[0.5, 1.2, 0.3],
            sf_p50=[2.0, 0.5, 1.8],
        )
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(payload))
        result = await GeoSphereApi(session).get_forecast(48.21, 16.37, "ensemble-v2-1h-1km")

        assert [e["rain_acc"] for e in result] == [1.2, 0.3]
        assert [e["snow_acc"] for e in result] == [0.5, 1.8]
        assert all("sy" not in e for e in result)

    async def test_missing_values_stay_none(self):
        """Fehlende tcc/msl-Werte bleiben None statt einen Fehler auszulösen."""
        payload = _make_forecast_payload(
            ["2024-06-01T00:00:00Z", "2024-06-01T01:00:00Z"],
            tcc=[None, None],
            msl=[None, None],
        )
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(payload))
        result = await GeoSphereApi(session).get_forecast(48.21, 16.37, "nwp-v2-1h-1km")

        assert result[0]["tcc"] is None
        assert result[0]["pressure"] is None
        assert result[0]["t2m"] is None

    async def test_retries_without_unknown_param_on_400(self):
        """400 mit unbekanntem Parameter → zweiter Versuch ohne diesen Parameter."""
        bad = AsyncMock()
        bad.status = 400
        bad.json = AsyncMock(
            return_value={"detail": "Parameters {'cape'} do not exist or access is denied"}
        )
        bad.__aenter__ = AsyncMock(return_value=bad)
        bad.__aexit__ = AsyncMock(return_value=False)
        good = _make_mock_response(_make_forecast_payload(
            ["2024-06-01T00:00:00Z", "2024-06-01T01:00:00Z"], **{"2t": [5.0, 6.0]}
        ))
        good.status = 200

        session = MagicMock()
        session.get = MagicMock(side_effect=[bad, good])
        result = await GeoSphereApi(session).get_forecast(48.21, 16.37, "nwp-v2-1h-1km")

        second_url = session.get.call_args_list[1][0][0]
        assert "cape" not in second_url.split("parameters=")[1].split("&")[0].split(",")
        assert result[0]["t2m"] == 5.0
        assert result[0]["cape"] is None


class TestStationIdUrlEncoding:
    async def test_special_chars_in_station_id_are_encoded(self):
        """Leerzeichen und Sonderzeichen in der Station-ID werden URL-kodiert."""
        payload = {
            "features": [
                {
                    "geometry": {"coordinates": [16.37, 48.21]},
                    "properties": {"parameters": {"TL": {"data": [15.0]}}},
                }
            ]
        }
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(payload))
        api = GeoSphereApi(session)

        await api.get_current("11035 extra")
        url_called = session.get.call_args[0][0]
        assert "11035 extra" not in url_called
        assert "11035%20extra" in url_called

    async def test_ampersand_in_station_id_is_encoded(self):
        """& in der Station-ID darf den Query-String nicht aufbrechen."""
        payload = {
            "features": [
                {
                    "geometry": {"coordinates": [16.37, 48.21]},
                    "properties": {"parameters": {}},
                }
            ]
        }
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(payload))
        api = GeoSphereApi(session)

        await api.get_current("11035&evil=1")
        url_called = session.get.call_args[0][0]
        assert "11035%26evil%3D1" in url_called
        # der injizierte Parameter darf nicht als echter Query-Parameter auftauchen
        assert "evil=1" not in url_called.split("station_ids=")[1]

    async def test_plain_numeric_station_id_unchanged(self):
        """Reine Ziffern-IDs werden unverändert übergeben (kein unnötiges Encoding)."""
        payload = {
            "features": [
                {
                    "geometry": {"coordinates": [16.37, 48.21]},
                    "properties": {"parameters": {}},
                }
            ]
        }
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(payload))
        api = GeoSphereApi(session)

        await api.get_current("11035")
        url_called = session.get.call_args[0][0]
        assert "station_ids=11035" in url_called


class TestCoordinateValidation:
    def test_valid_coordinates_are_stored(self):
        api = _make_api()
        data = {
            "features": [
                {
                    "geometry": {"coordinates": [16.37, 48.21]},
                    "properties": {"parameters": {}},
                }
            ]
        }
        result = api._parse_station_geojson(data, "11035")
        assert result["_lon"] == 16.37
        assert result["_lat"] == 48.21

    def test_longitude_above_180_not_stored(self):
        api = _make_api()
        data = {
            "features": [
                {
                    "geometry": {"coordinates": [999.0, 48.21]},
                    "properties": {"parameters": {}},
                }
            ]
        }
        result = api._parse_station_geojson(data, "11035")
        assert "_lon" not in result
        assert "_lat" not in result

    def test_latitude_above_90_not_stored(self):
        api = _make_api()
        data = {
            "features": [
                {
                    "geometry": {"coordinates": [16.37, 999.0]},
                    "properties": {"parameters": {}},
                }
            ]
        }
        result = api._parse_station_geojson(data, "11035")
        assert "_lon" not in result
        assert "_lat" not in result

    def test_negative_out_of_range_not_stored(self):
        api = _make_api()
        data = {
            "features": [
                {
                    "geometry": {"coordinates": [-181.0, -91.0]},
                    "properties": {"parameters": {}},
                }
            ]
        }
        result = api._parse_station_geojson(data, "11035")
        assert "_lon" not in result
        assert "_lat" not in result

    def test_non_numeric_longitude_not_stored(self):
        api = _make_api()
        data = {
            "features": [
                {
                    "geometry": {"coordinates": ["not-a-number", 48.21]},
                    "properties": {"parameters": {}},
                }
            ]
        }
        result = api._parse_station_geojson(data, "11035")
        assert "_lon" not in result
        assert "_lat" not in result

    def test_altitude_still_extracted_with_valid_coords(self):
        api = _make_api()
        data = {
            "features": [
                {
                    "geometry": {"coordinates": [16.37, 48.21, 200.0]},
                    "properties": {"parameters": {}},
                }
            ]
        }
        result = api._parse_station_geojson(data, "11035")
        assert result["_lon"] == 16.37
        assert result["_lat"] == 48.21
        assert result["_alt"] == 200.0

    def test_boundary_values_are_valid(self):
        """Grenzwerte ±180 lon und ±90 lat sind gültig."""
        api = _make_api()
        data = {
            "features": [
                {
                    "geometry": {"coordinates": [180.0, 90.0]},
                    "properties": {"parameters": {}},
                }
            ]
        }
        result = api._parse_station_geojson(data, "test")
        assert result["_lon"] == 180.0
        assert result["_lat"] == 90.0


class TestGetStations:
    async def test_parses_station_list(self):
        payload = {
            "stations": [
                {"id": 11035, "name": "Wien-Innere Stadt", "lat": 48.21, "lon": 16.37, "altitude": 171},
                {"id": 11036, "name": "Wien-Mariabrunn", "lat": 48.18, "lon": 16.26},
            ]
        }
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(payload))
        api = GeoSphereApi(session)

        stations = await api.get_stations()
        assert len(stations) == 2
        assert stations[0]["id"] == "11035"
        assert stations[0]["name"] == "Wien-Innere Stadt"
        assert stations[0]["lat"] == 48.21
        assert stations[1]["altitude"] is None  # missing key defaults to None

    async def test_empty_station_list(self):
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response({"stations": []}))
        api = GeoSphereApi(session)

        assert await api.get_stations() == []



class TestNormalizeNowcastParams:
    @pytest.mark.parametrize(("raw", "expected"), [
        (3, 3), (7.0, 7), (255, 255), (None, None), ("x", None),
    ])
    def test_raw_pt_code_is_kept(self, raw, expected):
        entries = [{"datetime": "2026-01-01T00:00:00Z", "rr": 1.0, "pt": raw,
                    "ff": 0.0, "dd": 0.0, "t2m": 0.0, "rh2m": 90.0}]
        assert GeoSphereApi._normalize_nowcast_params(entries)[0]["pt"] == expected

    def test_rain_type_1_goes_to_rain_acc(self):
        entries = [{"datetime": "2026-01-01T00:00:00Z", "rr": 2.0, "pt": 1,
                    "ff": 0.0, "dd": 0.0, "t2m": 5.0, "rh2m": 80.0}]
        result = GeoSphereApi._normalize_nowcast_params(entries)
        assert result[0]["rain_acc"] == 2.0
        assert result[0]["snow_acc"] == 0.0

    def test_snow_type_5_goes_to_snow_acc(self):
        entries = [{"datetime": "2026-01-01T00:00:00Z", "rr": 3.0, "pt": 5,
                    "ff": 0.0, "dd": 0.0, "t2m": -2.0, "rh2m": 90.0}]
        result = GeoSphereApi._normalize_nowcast_params(entries)
        assert result[0]["rain_acc"] == 0.0
        assert result[0]["snow_acc"] == 3.0

    def test_rain_and_snow_type_7_splits_50_50(self):
        entries = [{"datetime": "2026-01-01T00:00:00Z", "rr": 4.0, "pt": 7,
                    "ff": 0.0, "dd": 0.0, "t2m": 0.0, "rh2m": 95.0}]
        result = GeoSphereApi._normalize_nowcast_params(entries)
        assert result[0]["rain_acc"] == pytest.approx(2.0)
        assert result[0]["snow_acc"] == pytest.approx(2.0)

    def test_freezing_rain_type_3_counts_as_rain(self):
        """Gefrierender Regen fällt flüssig → rain_acc, kein Schneeanteil."""
        entries = [{"datetime": "2026-01-01T00:00:00Z", "rr": 4.0, "pt": 3,
                    "ff": 0.0, "dd": 0.0, "t2m": -1.0, "rh2m": 95.0}]
        result = GeoSphereApi._normalize_nowcast_params(entries)
        assert result[0]["rain_acc"] == 4.0
        assert result[0]["snow_acc"] == 0.0

    def test_unknown_type_with_precipitation_counts_as_rain(self):
        """Ein Code außerhalb der GeoSphere-Tabelle neben gemessenem Niederschlag."""
        entries = [{"datetime": "2026-01-01T00:00:00Z", "rr": 1.5, "pt": 2,
                    "ff": 0.0, "dd": 0.0, "t2m": 3.0, "rh2m": 90.0}]
        result = GeoSphereApi._normalize_nowcast_params(entries)
        assert result[0]["rain_acc"] == 1.5
        assert result[0]["snow_acc"] == 0.0

    def test_no_precip_type_0_gives_zeros(self):
        entries = [{"datetime": "2026-01-01T00:00:00Z", "rr": 0.0, "pt": 0,
                    "ff": 0.0, "dd": 0.0, "t2m": 10.0, "rh2m": 60.0}]
        result = GeoSphereApi._normalize_nowcast_params(entries)
        assert result[0]["rain_acc"] == 0.0
        assert result[0]["snow_acc"] == 0.0

    def test_type_255_no_precip(self):
        entries = [{"datetime": "2026-01-01T00:00:00Z", "rr": 1.0, "pt": 255,
                    "ff": 0.0, "dd": 0.0, "t2m": 10.0, "rh2m": 60.0}]
        result = GeoSphereApi._normalize_nowcast_params(entries)
        assert result[0]["rain_acc"] == 0.0
        assert result[0]["snow_acc"] == 0.0

    def test_wind_vector_reconstructed_from_speed_and_direction(self):
        # ff=10, dd=90° (East): u=-ff*sin(90°)=-10, v=-ff*cos(90°)=0
        entries = [{"datetime": "2026-01-01T00:00:00Z", "rr": 0.0, "pt": 255,
                    "ff": 10.0, "dd": 90.0, "t2m": 10.0, "rh2m": 60.0}]
        result = GeoSphereApi._normalize_nowcast_params(entries)
        assert result[0]["u10m"] == pytest.approx(-10.0, abs=1e-6)
        assert result[0]["v10m"] == pytest.approx(0.0, abs=1e-6)

    def test_tcc_is_always_none(self):
        entries = [{"datetime": "2026-01-01T00:00:00Z", "rr": 0.0, "pt": 0,
                    "ff": 0.0, "dd": 0.0, "t2m": 10.0, "rh2m": 60.0}]
        result = GeoSphereApi._normalize_nowcast_params(entries)
        assert result[0]["tcc"] is None

    def test_datetime_preserved(self):
        entries = [{"datetime": "2026-04-07T12:00:00Z", "rr": 0.0, "pt": 0,
                    "ff": 0.0, "dd": 0.0, "t2m": 10.0, "rh2m": 60.0}]
        result = GeoSphereApi._normalize_nowcast_params(entries)
        assert result[0]["datetime"] == "2026-04-07T12:00:00Z"

    def test_fx_mapped_to_wind_gust_speed(self):
        """fx (scalar gust speed) is mapped to wind_gust_speed in the normalized entry."""
        entries = [{"datetime": "2026-01-01T00:00:00Z", "rr": 0.0, "pt": 0,
                    "ff": 5.0, "dd": 0.0, "fx": 12.5, "t2m": 10.0, "rh2m": 60.0}]
        result = GeoSphereApi._normalize_nowcast_params(entries)
        assert result[0]["wind_gust_speed"] == pytest.approx(12.5)

    def test_wind_gust_speed_none_when_fx_absent(self):
        """Entries without fx produce wind_gust_speed=None."""
        entries = [{"datetime": "2026-01-01T00:00:00Z", "rr": 0.0, "pt": 0,
                    "ff": 5.0, "dd": 0.0, "t2m": 10.0, "rh2m": 60.0}]
        result = GeoSphereApi._normalize_nowcast_params(entries)
        assert result[0]["wind_gust_speed"] is None


class TestInvalidJsonRaisesApiError:
    """Ungültiges JSON (z. B. HTML-Wartungsseite mit HTTP 200) muss als
    GeoSphereApiError enden, damit Cache und Retry greifen."""

    @staticmethod
    def _bad_json_session(status: int = 200):
        import json

        resp = AsyncMock()
        resp.status = status
        resp.raise_for_status = MagicMock()
        resp.json = AsyncMock(
            side_effect=json.JSONDecodeError("Expecting value", "<html>", 0)
        )
        resp.__aenter__ = AsyncMock(return_value=resp)
        resp.__aexit__ = AsyncMock(return_value=False)
        session = MagicMock()
        session.get = MagicMock(return_value=resp)
        return session

    @pytest.mark.parametrize(
        "call",
        [
            lambda api: api.get_stations(),
            lambda api: api.get_current("11035"),
            lambda api: api.get_forecast(48.21, 16.37, "nwp-v2-1h-1km"),
            lambda api: api.get_warnings(48.21, 16.37),
            lambda api: api.get_air_quality(48.21, 16.37),
            lambda api: api.get_precipitation_today(
                "11035",
                datetime(2026, 12, 6, 23, 0, tzinfo=timezone.utc),
                datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc),
            ),
            lambda api: api.get_precipitation_today_location(
                48.21,
                16.37,
                datetime(2026, 12, 6, 23, 0, tzinfo=timezone.utc),
                datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc),
            ),
        ],
        ids=[
            "stations", "current", "forecast", "warnings", "air_quality",
            "precipitation_today", "precipitation_today_location",
        ],
    )
    async def test_invalid_json_200_raises_api_error(self, call):
        api = GeoSphereApi(self._bad_json_session(status=200))
        with pytest.raises(GeoSphereApiError):
            await call(api)

    async def test_invalid_json_400_raises_api_error(self):
        api = GeoSphereApi(self._bad_json_session(status=400))
        with pytest.raises(GeoSphereApiError):
            await api.get_current("11035")


# ---------------------------------------------------------------------------
# get_precipitation_today & _parse_precipitation_history
# ---------------------------------------------------------------------------

def _make_rr_history_payload(timestamps, values, *, include_rr=True, include_feature=True):
    if not include_feature:
        return {"timestamps": timestamps, "features": []}
    params = (
        {"RR": {"name": "Niederschlag der letzten 10 Minuten", "unit": "mm", "data": values}}
        if include_rr
        else {}
    )
    return {
        "timestamps": timestamps,
        "features": [{"properties": {"parameters": params, "station": "11035"}}],
    }


class TestGetPrecipitationToday:
    @pytest.mark.asyncio
    async def test_url_and_sum_excludes_midnight_and_rounds(self):
        """00:00 (23:00Z Vortag) gehört zum Vortag; 0.1 + 0.2 wird sauber auf 0.3 gerundet."""
        payload = _make_rr_history_payload(
            [
                "2026-12-06T23:00+00:00",  # == start → Vortag, ausschließen!
                "2026-12-06T23:10+00:00",
                "2026-12-06T23:20+00:00",
                "2026-12-06T23:30+00:00",
                "2026-12-06T23:40+00:00",  # > end → ausschließen!
            ],
            [5.0, 0.1, None, 0.2, 9.9],
        )
        resp = _make_mock_response(payload)
        resp.status = 200
        session = MagicMock()
        session.get = MagicMock(return_value=resp)
        api = GeoSphereApi(session)

        start = datetime(2026, 12, 6, 23, 0, tzinfo=timezone.utc)
        end = datetime(2026, 12, 6, 23, 30, tzinfo=timezone.utc)
        result = await api.get_precipitation_today("11035", start, end)

        called_url = session.get.call_args.args[0]
        assert "/station/historical/tawes-v1-10min" in called_url
        assert "parameters=RR" in called_url
        assert "station_ids=11035" in called_url
        assert "start=2026-12-06T23:00:00Z" in called_url
        assert "end=2026-12-06T23:30:00Z" in called_url
        assert "output_format=geojson" in called_url

        assert result["has_rr"] is True
        assert result["total"] == 0.3
        assert result["last_valid_ts"] == datetime(2026, 12, 6, 23, 30, tzinfo=timezone.utc)

    @staticmethod
    def _api_for(payload):
        resp = _make_mock_response(payload)
        resp.status = 200
        session = MagicMock()
        session.get = MagicMock(return_value=resp)
        return GeoSphereApi(session), session

    @pytest.mark.asyncio
    async def test_previous_start_yields_two_totals_from_one_request(self):
        """Ein Abruf ab Mitternacht des Vortags liefert Vortagssumme
        (previous_start < ts <= start) und Tagessumme (start < ts <= end) (#101)."""
        payload = _make_rr_history_payload(
            [
                "2026-12-05T23:00+00:00",  # == previous_start → gehört zum Tag davor
                "2026-12-05T23:10+00:00",
                "2026-12-06T22:50+00:00",
                "2026-12-06T23:00+00:00",  # == start → letztes Intervall des Vortags
                "2026-12-06T23:10+00:00",
                "2026-12-06T23:20+00:00",  # > end
            ],
            [7.0, 0.4, 1.1, 0.5, 0.2, 9.9],
        )
        api, session = self._api_for(payload)
        previous_start = datetime(2026, 12, 5, 23, 0, tzinfo=timezone.utc)
        start = datetime(2026, 12, 6, 23, 0, tzinfo=timezone.utc)
        end = datetime(2026, 12, 6, 23, 15, tzinfo=timezone.utc)

        result = await api.get_precipitation_today(
            "11035", start, end, previous_start=previous_start
        )

        session.get.assert_called_once()
        called_url = session.get.call_args.args[0]
        assert "start=2026-12-05T23:00:00Z" in called_url
        assert "end=2026-12-06T23:15:00Z" in called_url
        assert result == {
            "has_rr": True,
            "total": 0.2,
            "last_valid_ts": datetime(2026, 12, 6, 23, 10, tzinfo=timezone.utc),
            "previous_total": 2.0,
            "previous_last_valid_ts": start,
            "previous_complete": True,
        }

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("timestamps", "values", "expected_total", "expected_ts"),
        [
            # Mitternachts-Zeitstempel noch nicht veröffentlicht
            (["2026-12-06T22:50+00:00"], [1.1], 1.1, datetime(2026, 12, 6, 22, 50, tzinfo=timezone.utc)),
            # veröffentlicht, aber null
            (
                ["2026-12-06T22:50+00:00", "2026-12-06T23:00+00:00"],
                [1.1, None],
                1.1,
                datetime(2026, 12, 6, 22, 50, tzinfo=timezone.utc),
            ),
            # veröffentlicht, aber ungültig (negativ)
            (
                ["2026-12-06T22:50+00:00", "2026-12-06T23:00+00:00"],
                [1.1, -1.0],
                1.1,
                datetime(2026, 12, 6, 22, 50, tzinfo=timezone.utc),
            ),
            # Vortag ganz ohne gültigen Wert
            (["2026-12-06T22:50+00:00"], [None], None, None),
        ],
        ids=["midnight_missing", "midnight_null", "midnight_negative", "no_previous_values"],
    )
    async def test_previous_day_is_incomplete_without_valid_midnight_value(
        self, timestamps, values, expected_total, expected_ts
    ):
        api, _session = self._api_for(_make_rr_history_payload(timestamps, values))

        result = await api.get_precipitation_today(
            "11035",
            datetime(2026, 12, 6, 23, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 6, 23, 5, tzinfo=timezone.utc),
            previous_start=datetime(2026, 12, 5, 23, 0, tzinfo=timezone.utc),
        )

        assert result["previous_complete"] is False
        assert result["previous_total"] == expected_total
        assert result["previous_last_valid_ts"] == expected_ts
        assert result["total"] is None

    @pytest.mark.asyncio
    async def test_without_previous_start_result_has_no_previous_keys(self):
        api, _session = self._api_for(
            _make_rr_history_payload(["2026-12-06T23:10+00:00"], [0.2])
        )

        result = await api.get_precipitation_today(
            "11035",
            datetime(2026, 12, 6, 23, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 6, 23, 15, tzinfo=timezone.utc),
        )

        assert set(result) == {"has_rr", "total", "last_valid_ts"}

    @pytest.mark.asyncio
    async def test_previous_start_after_start_is_rejected(self):
        api = GeoSphereApi(MagicMock())
        start = datetime(2026, 12, 6, 23, 0, tzinfo=timezone.utc)

        with pytest.raises(ValueError):
            await api.get_precipitation_today(
                "11035", start, start + timedelta(minutes=5),
                previous_start=start + timedelta(minutes=1),
            )

    @pytest.mark.asyncio
    async def test_midnight_window_returns_none_with_has_rr_true(self):
        """Um 00:05 gibt es nur den 00:00-Slot (Vortag) → nach Filterung leer → total=None."""
        payload = _make_rr_history_payload(
            ["2026-12-06T23:00+00:00"],
            [1.4],
        )
        resp = _make_mock_response(payload)
        resp.status = 200
        session = MagicMock()
        session.get = MagicMock(return_value=resp)
        api = GeoSphereApi(session)

        start = datetime(2026, 12, 6, 23, 0, tzinfo=timezone.utc)
        end = datetime(2026, 12, 6, 23, 5, tzinfo=timezone.utc)
        result = await api.get_precipitation_today("11035", start, end)

        assert result == {"has_rr": True, "total": None, "last_valid_ts": None}

    @pytest.mark.asyncio
    async def test_all_null_values_returns_none(self):
        payload = _make_rr_history_payload(
            ["2026-12-06T23:10+00:00", "2026-12-06T23:20+00:00"],
            [None, None],
        )
        resp = _make_mock_response(payload)
        resp.status = 200
        session = MagicMock()
        session.get = MagicMock(return_value=resp)
        api = GeoSphereApi(session)

        result = await api.get_precipitation_today(
            "11035",
            datetime(2026, 12, 6, 23, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 6, 23, 25, tzinfo=timezone.utc),
        )
        assert result == {"has_rr": True, "total": None, "last_valid_ts": None}

    @pytest.mark.asyncio
    async def test_station_without_rr_http_400_returns_has_rr_false(self):
        resp = _make_mock_response(
            {"detail": "Parameters not found in resource: {RR}"}
        )
        resp.status = 400
        session = MagicMock()
        session.get = MagicMock(return_value=resp)
        api = GeoSphereApi(session)

        result = await api.get_precipitation_today(
            "99999",
            datetime(2026, 12, 6, 23, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc),
        )
        assert result == {"has_rr": False, "total": None, "last_valid_ts": None}

    @pytest.mark.asyncio
    async def test_other_http_400_raises_api_error(self):
        resp = _make_mock_response({"detail": "End date before start date"})
        resp.status = 400
        session = MagicMock()
        session.get = MagicMock(return_value=resp)
        api = GeoSphereApi(session)

        with pytest.raises(GeoSphereApiError, match="HTTP 400"):
            await api.get_precipitation_today(
                "11035",
                datetime(2026, 12, 6, 23, 0, tzinfo=timezone.utc),
                datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc),
            )

    @pytest.mark.asyncio
    async def test_start_after_end_raises_value_error(self):
        api = _make_api()
        with pytest.raises(ValueError):
            await api.get_precipitation_today(
                "11035",
                datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc),
                datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc),
            )

    @pytest.mark.asyncio
    async def test_network_error_raises_api_error(self):
        session = MagicMock()
        session.get = MagicMock(side_effect=aiohttp.ClientError("boom"))
        api = GeoSphereApi(session)

        with pytest.raises(GeoSphereApiError):
            await api.get_precipitation_today(
                "11035",
                datetime(2026, 12, 6, 23, 0, tzinfo=timezone.utc),
                datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc),
            )

    def test_parse_missing_feature_or_rr_or_empty_data_sets_has_rr_false(self):
        start = datetime(2026, 12, 6, 23, 0, tzinfo=timezone.utc)
        end = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)

        assert GeoSphereApi._parse_precipitation_history(
            _make_rr_history_payload(["2026-12-07T00:00+00:00"], [], include_feature=False),
            start,
            end,
        )["has_rr"] is False

        assert GeoSphereApi._parse_precipitation_history(
            _make_rr_history_payload(["2026-12-07T00:00+00:00"], [], include_rr=False),
            start,
            end,
        )["has_rr"] is False

        assert GeoSphereApi._parse_precipitation_history(
            _make_rr_history_payload(["2026-12-07T00:00+00:00"], []),
            start,
            end,
        )["has_rr"] is False

    def test_parse_ignores_negative_and_malformed_entries(self):
        start = datetime(2026, 12, 6, 23, 0, tzinfo=timezone.utc)
        end = datetime(2026, 12, 7, 0, 0, tzinfo=timezone.utc)
        payload = _make_rr_history_payload(
            [
                "not-a-timestamp",
                "2026-12-06T23:10+00:00",
                "2026-12-06T23:20+00:00",
                "2026-12-06T23:30+00:00",
            ],
            [1.0, -999.0, 0.4, True],
        )
        result = GeoSphereApi._parse_precipitation_history(payload, start, end)
        assert result == {
            "has_rr": True,
            "total": 0.4,
            "last_valid_ts": datetime(2026, 12, 6, 23, 20, tzinfo=timezone.utc),
        }

    def test_parse_treats_naive_timestamp_as_utc(self):
        start = datetime(2026, 12, 6, 23, 0, tzinfo=timezone.utc)
        end = datetime(2026, 12, 7, 0, 0, tzinfo=timezone.utc)
        payload = _make_rr_history_payload(["2026-12-06T23:20:00"], [0.6])
        result = GeoSphereApi._parse_precipitation_history(payload, start, end)
        assert result == {
            "has_rr": True,
            "total": 0.6,
            "last_valid_ts": datetime(2026, 12, 6, 23, 20, tzinfo=timezone.utc),
        }

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [
            ["not", "a", "dict"],
            {"timestamps": ["2026-12-07T00:00+00:00"], "features": ["bad-feature"]},
        ],
        ids=["list_body", "non_dict_feature"],
    )
    async def test_malformed_200_payload_raises_api_error(self, payload):
        """Unerwartetes 200-JSON muss als GeoSphereApiError enden, damit Cache/Retry greifen."""
        resp = _make_mock_response(payload)
        resp.status = 200
        session = MagicMock()
        session.get = MagicMock(return_value=resp)
        api = GeoSphereApi(session)

        with pytest.raises(GeoSphereApiError):
            await api.get_precipitation_today(
                "11035",
                datetime(2026, 12, 6, 23, 0, tzinfo=timezone.utc),
                datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc),
            )

    @pytest.mark.asyncio
    async def test_http_400_with_list_detail_raises_api_error(self):
        """FastAPI-400 mit detail-Liste darf keinen TypeError außerhalb von GeoSphereApiError werfen."""
        resp = _make_mock_response(
            {"detail": [{"loc": ["query", "start"], "msg": "invalid datetime"}]}
        )
        resp.status = 400
        session = MagicMock()
        session.get = MagicMock(return_value=resp)
        api = GeoSphereApi(session)

        with pytest.raises(GeoSphereApiError, match="HTTP 400"):
            await api.get_precipitation_today(
                "11035",
                datetime(2026, 12, 6, 23, 0, tzinfo=timezone.utc),
                datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc),
            )


# ---------------------------------------------------------------------------
# Fehlertexte
# ---------------------------------------------------------------------------

_DAY = datetime(2026, 12, 10, 23, tzinfo=timezone.utc)
_NOW = _DAY + timedelta(hours=8)


class TestMalformedAnswer:
    """Eine fehlgeformte Antwort ist ein API-Fehler: Cache und Retry greifen (#162)."""

    CALLS = {
        "get_stations": (),
        "get_current": ("11035",),
        "get_precipitation_today": ("11035", _DAY, _NOW),
        "get_precipitation_today_location": (48.2, 16.37, _DAY, _NOW),
        "get_current_location": (48.2, 16.37, _NOW),
        "get_rain_nowcast": (48.2, 16.37, _NOW),
        "get_forecast": (48.2, 16.37, "nwp-v2-1h-1km"),
        "get_warnings": (48.2, 16.37),
        "get_air_quality": (48.2, 16.37),
    }

    async def _fetch(self, method, payload):
        api = _make_api()
        response = _make_mock_response(payload)
        response.status = 200
        api._session.get = MagicMock(return_value=response)
        return await getattr(api, method)(*self.CALLS[method])

    @pytest.mark.parametrize(("method", "payload"), [
        *((method, payload) for method in CALLS for payload in (None, ["x"], "Wartung")),
        ("get_stations", {"stations": [{"name": "ohne id"}]}),
        ("get_forecast", {"features": [{"properties": {"parameters": []}}], "timestamps": ["x"]}),
        ("get_warnings", {"properties": {"warnings": [{"warnstufeid": "gelb"}]}}),
        ("get_warnings", {"properties": {"warnings": [{"warnstufeid": float("inf")}]}}),
        ("get_warnings", {"properties": {"warnings": [{"rawinfo": {"end": 1000000000000}}]}}),
        ("get_warnings", {"properties": {"warnings": [{"rawinfo": {"start": 10**30}}]}}),
        # Ohne Warnungen liefert die API immer eine leere Liste (29.12.2026, 13 Orte).
        *(("get_warnings", payload) for payload in (
            {}, {"properties": None}, {"properties": {}}, {"properties": {"warnings": None}},
            {"properties": {"warnings": {}}}, {"properties": {"warnings": ""}},
        )),
        ("get_air_quality", {"features": ["x"]}),
        ("get_air_quality", {"features": None}),
        ("get_air_quality", {"timestamps": 1, "features": []}),
        *(("get_air_quality", {"timestamps": [], "features": [
            {"properties": {"parameters": {"no2surf": {"data": data}}}}
        ]}) for data in (42, None, "42", ["x"], [True], [1, float("nan")], [float("inf")])),
        ("get_rain_nowcast", {"reference_time": "0001-01-01T00:00+14:00"}),
    ])
    async def test_raises_api_error(self, method, payload):
        with pytest.raises(GeoSphereApiError, match="Fehler beim Abrufen"):
            await self._fetch(method, payload)

    @pytest.mark.parametrize(("method", "payload", "expected"), [
        ("get_stations", {"stations": []}, []),
        ("get_forecast", {"features": []}, []),
        ("get_warnings", {"properties": {"warnings": []}}, []),
        ("get_air_quality", {"timestamps": [], "features": []}, {"timestamps": []}),
        ("get_air_quality", {"timestamps": ["t"], "features": [
            {"properties": {"parameters": {"no2surf": {"data": [None, 1, 2.5]}}}}
        ]}, {"timestamps": ["t"], "no2surf": [None, 1, 2.5]}),
    ])
    async def test_empty_answer_stays_valid(self, method, payload, expected):
        assert await self._fetch(method, payload) == expected


class TestErrorText:
    @pytest.mark.parametrize(
        ("method", "args"),
        [
            ("get_stations", ()),
            ("get_current", ("11035",)),
            ("get_precipitation_today", ("11035", _DAY, _NOW)),
            ("get_precipitation_today_location", (48.2, 16.37, _DAY, _NOW)),
            ("get_forecast", (48.2, 16.37, "nwp-v2-1h-1km")),
            ("get_warnings", (48.2, 16.37)),
            ("get_air_quality", (48.2, 16.37)),
        ],
    )
    async def test_timeout_is_named_in_the_message(self, method, args):
        """Ein TimeoutError hat keinen Text; die Meldung endete mit „: “."""
        resp = AsyncMock()
        resp.__aenter__ = AsyncMock(side_effect=TimeoutError())
        resp.__aexit__ = AsyncMock(return_value=False)
        session = MagicMock(get=MagicMock(return_value=resp))
        api = GeoSphereApi(session)

        with pytest.raises(GeoSphereApiError, match=r": Zeitüberschreitung$"):
            await getattr(api, method)(*args)
        # Der DataHub antwortet zeitweise erst nach gut 30 s (#121).
        assert session.get.call_args.kwargs["timeout"].total == 60

    @pytest.mark.parametrize(
        ("err", "expected"),
        [
            (aiohttp.ClientError("network failure"), "network failure"),
            (TimeoutError(), "Zeitüberschreitung"),
            (aiohttp.ClientError(), "ClientError"),
        ],
    )
    def test_describe_error(self, err, expected):
        assert describe_error(err) == expected
