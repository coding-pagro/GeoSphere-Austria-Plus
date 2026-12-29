"""Tests für GeoSphereOptionsFlowHandler und GeoSphereAustriaPlusConfigFlow."""
import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.geosphere_austria_plus import _async_update_listener, config_flow
from custom_components.geosphere_austria_plus.api import GeoSphereApi, GeoSphereApiError

from custom_components.geosphere_austria_plus.config_flow import (
    GeoSphereOptionsFlowHandler,
    GeoSphereAustriaPlusConfigFlow,
)
from custom_components.geosphere_austria_plus.const import (
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_NAME,
    CONF_STATION_ID,
    CONF_FORECAST_MODELS,
    CONF_ENABLE_WARNINGS,
    CONF_ENABLE_AIR_QUALITY,
    CONF_ENABLE_OPEN_METEO,
    CONF_ENABLE_LOCATION_CURRENT,
    CONF_ENABLE_PRECIPITATION_LOCATION,
    CONF_ENABLE_RAIN_NOWCAST,
)

_INCA_KEYS = (CONF_ENABLE_PRECIPITATION_LOCATION, CONF_ENABLE_LOCATION_CURRENT)

_DEFAULT_LAT = 48.21
_DEFAULT_LON = 16.37
_DEFAULT_NAME = "Zuhause"
_VALID_STATION = {"id": "11035", "name": "Wien", "lat": 48.21, "lon": 16.37}

_BASE_USER_INPUT = {
    CONF_NAME: _DEFAULT_NAME,
    CONF_LATITUDE: _DEFAULT_LAT,
    CONF_LONGITUDE: _DEFAULT_LON,
    CONF_STATION_ID: "",
    CONF_FORECAST_MODELS: ["nwp-v2-1h-1km"],
}


class _FakeOptionsFlow:
    """Test-Double: liefert die Interface-Methoden, die async_step_init nutzt."""

    _stations: list[dict] = []  # Leer → kein API-Call

    def __init__(self, options=None, data=None, title="Test"):
        self.hass = MagicMock()
        self.hass.config.latitude = _DEFAULT_LAT
        self.hass.config.longitude = _DEFAULT_LON
        self.config_entry = MagicMock()
        self.config_entry.title = title
        self.config_entry.options = options or {}
        self.config_entry.data = data or {}

    def async_create_entry(self, title, data):
        return {"type": "create_entry", "title": title, "data": data}

    def async_show_form(self, step_id, data_schema=None, errors=None):
        return {"type": "form", "step_id": step_id, "errors": errors or {}}

    def _build_schema(self, *args, **kwargs):
        return MagicMock()


async def _call(fake, user_input):
    """Ruft async_step_init als ungebundene Methode mit fake als self auf."""
    return await GeoSphereOptionsFlowHandler.async_step_init(fake, user_input)


@pytest.fixture(autouse=True)
def inca(monkeypatch):
    fetch = AsyncMock(return_value={"has_rr": False})
    monkeypatch.setattr(GeoSphereApi, "get_precipitation_today_location", fetch)
    return fetch


class TestOptionsFlowInit:
    async def test_shows_form_when_no_input(self):
        result = await _call(_FakeOptionsFlow(), user_input=None)
        assert result["type"] == "form"
        assert result["step_id"] == "init"

    async def test_creates_entry_with_selected_models(self):
        models = ["nwp-v2-1h-1km", "ensemble-v2-1h-1km"]
        result = await _call(
            _FakeOptionsFlow(),
            user_input={**_BASE_USER_INPUT, CONF_FORECAST_MODELS: models},
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_FORECAST_MODELS] == models

    async def test_empty_models_stored_as_empty_list(self):
        result = await _call(
            _FakeOptionsFlow(),
            user_input={**_BASE_USER_INPUT, CONF_FORECAST_MODELS: []},
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_FORECAST_MODELS] == []

    async def test_invalid_models_filtered_out(self):
        result = await _call(
            _FakeOptionsFlow(),
            user_input={**_BASE_USER_INPUT, CONF_FORECAST_MODELS: ["invalid-model"]},
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_FORECAST_MODELS] == []

    async def test_mix_of_valid_and_invalid_models(self):
        result = await _call(
            _FakeOptionsFlow(),
            user_input={
                **_BASE_USER_INPUT,
                CONF_FORECAST_MODELS: ["nwp-v2-1h-1km", "invalid-model"],
            },
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_FORECAST_MODELS] == ["nwp-v2-1h-1km"]

    async def test_coordinates_stored_in_options(self):
        result = await _call(
            _FakeOptionsFlow(),
            user_input={**_BASE_USER_INPUT, CONF_LATITUDE: 47.5, CONF_LONGITUDE: 13.1},
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_LATITUDE] == 47.5
        assert result["data"][CONF_LONGITUDE] == 13.1

    async def test_name_stored_in_options(self):
        result = await _call(
            _FakeOptionsFlow(),
            user_input={**_BASE_USER_INPUT, CONF_NAME: "Ferienhaus"},
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_NAME] == "Ferienhaus"

    async def test_station_optional_empty_stored_as_none(self):
        result = await _call(
            _FakeOptionsFlow(),
            user_input={**_BASE_USER_INPUT, CONF_STATION_ID: ""},
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_STATION_ID] is None

    async def test_station_with_value_stored(self):
        fake = _FakeOptionsFlow()
        fake._stations = [_VALID_STATION]
        result = await _call(
            fake,
            user_input={**_BASE_USER_INPUT, CONF_STATION_ID: "11035"},
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_STATION_ID] == "11035"

    async def test_reads_current_values_from_options(self):
        fake = _FakeOptionsFlow(
            options={CONF_FORECAST_MODELS: ["ensemble-v2-1h-1km"], CONF_LATITUDE: 47.0, CONF_LONGITUDE: 15.0}
        )
        result = await _call(fake, user_input=None)
        assert result["type"] == "form"

    async def test_falls_back_to_data_when_options_empty(self):
        fake = _FakeOptionsFlow(
            options={},
            data={CONF_FORECAST_MODELS: ["nowcast-v1-15min-1km"], CONF_LATITUDE: 47.0, CONF_LONGITUDE: 15.0},
        )
        result = await _call(fake, user_input=None)
        assert result["type"] == "form"

    async def test_enable_warnings_true_stored(self):
        result = await _call(
            _FakeOptionsFlow(),
            user_input={**_BASE_USER_INPUT, CONF_ENABLE_WARNINGS: True},
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_ENABLE_WARNINGS] is True

    async def test_enable_warnings_false_stored(self):
        result = await _call(
            _FakeOptionsFlow(),
            user_input={**_BASE_USER_INPUT, CONF_ENABLE_WARNINGS: False},
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_ENABLE_WARNINGS] is False

    async def test_enable_air_quality_true_stored(self):
        result = await _call(
            _FakeOptionsFlow(),
            user_input={**_BASE_USER_INPUT, CONF_ENABLE_AIR_QUALITY: True},
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_ENABLE_AIR_QUALITY] is True

    async def test_enable_air_quality_false_stored(self):
        result = await _call(
            _FakeOptionsFlow(),
            user_input={**_BASE_USER_INPUT, CONF_ENABLE_AIR_QUALITY: False},
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_ENABLE_AIR_QUALITY] is False

    async def test_enable_warnings_defaults_to_true_when_missing(self):
        result = await _call(
            _FakeOptionsFlow(),
            user_input=_BASE_USER_INPUT,  # kein CONF_ENABLE_WARNINGS
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_ENABLE_WARNINGS] is True

    async def test_enable_air_quality_defaults_to_true_when_missing(self):
        result = await _call(
            _FakeOptionsFlow(),
            user_input=_BASE_USER_INPUT,  # kein CONF_ENABLE_AIR_QUALITY
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_ENABLE_AIR_QUALITY] is True

    async def test_enable_open_meteo_true_stored(self):
        result = await _call(
            _FakeOptionsFlow(),
            user_input={**_BASE_USER_INPUT, CONF_ENABLE_OPEN_METEO: True},
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_ENABLE_OPEN_METEO] is True

    async def test_enable_open_meteo_false_stored(self):
        result = await _call(
            _FakeOptionsFlow(),
            user_input={**_BASE_USER_INPUT, CONF_ENABLE_OPEN_METEO: False},
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_ENABLE_OPEN_METEO] is False

    async def test_enable_open_meteo_defaults_to_false_when_missing(self):
        result = await _call(
            _FakeOptionsFlow(),
            user_input=_BASE_USER_INPUT,  # no CONF_ENABLE_OPEN_METEO
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_ENABLE_OPEN_METEO] is False

    async def test_zero_models_with_warnings_disabled(self):
        result = await _call(
            _FakeOptionsFlow(),
            user_input={
                **_BASE_USER_INPUT,
                CONF_FORECAST_MODELS: [],
                CONF_ENABLE_WARNINGS: False,
                CONF_ENABLE_AIR_QUALITY: False,
            },
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_FORECAST_MODELS] == []
        assert result["data"][CONF_ENABLE_WARNINGS] is False
        assert result["data"][CONF_ENABLE_AIR_QUALITY] is False


# ---------------------------------------------------------------------------
# GeoSphereAustriaPlusConfigFlow – async_step_user
# ---------------------------------------------------------------------------


class _FakeConfigFlow:
    """Test-Double für GeoSphereAustriaPlusConfigFlow."""

    _stations: list[dict] | None = None

    def __init__(self, stations: list[dict] | None = None):
        self.hass = MagicMock()
        self.hass.config.latitude = _DEFAULT_LAT
        self.hass.config.longitude = _DEFAULT_LON
        self.hass.config.location_name = _DEFAULT_NAME
        if stations is not None:
            self._stations = stations

    def async_create_entry(self, title, data):
        return {"type": "create_entry", "title": title, "data": data}

    def async_show_form(self, step_id, data_schema=None, errors=None):
        return {"type": "form", "step_id": step_id, "errors": errors or {}}

    def _abort_if_unique_id_configured(self):
        pass

    async def async_set_unique_id(self, unique_id):
        self._last_unique_id = unique_id

    def _build_schema(self, *args, **kwargs):
        return MagicMock()


async def _call_user(fake, user_input):
    return await GeoSphereAustriaPlusConfigFlow.async_step_user(fake, user_input)


class TestConfigFlowUserStep:
    async def test_shows_form_when_no_input(self):
        fake = _FakeConfigFlow(stations=[_VALID_STATION])
        result = await _call_user(fake, user_input=None)
        assert result["type"] == "form"
        assert result["step_id"] == "user"

    async def test_creates_entry_with_valid_input(self):
        fake = _FakeConfigFlow(stations=[_VALID_STATION])
        result = await _call_user(fake, user_input=_BASE_USER_INPUT)
        assert result["type"] == "create_entry"
        assert result["title"] == _DEFAULT_NAME
        assert result["data"][CONF_LATITUDE] == _DEFAULT_LAT
        assert result["data"][CONF_LONGITUDE] == _DEFAULT_LON
        assert result["data"][CONF_FORECAST_MODELS] == ["nwp-v2-1h-1km"]

    async def test_station_optional_empty_means_none(self):
        fake = _FakeConfigFlow(stations=[_VALID_STATION])
        result = await _call_user(
            fake, user_input={**_BASE_USER_INPUT, CONF_STATION_ID: ""}
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_STATION_ID] is None

    async def test_station_with_value_stored(self):
        fake = _FakeConfigFlow(stations=[_VALID_STATION])
        result = await _call_user(
            fake, user_input={**_BASE_USER_INPUT, CONF_STATION_ID: "11035"}
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_STATION_ID] == "11035"

    async def test_station_id_is_stripped(self):
        fake = _FakeConfigFlow(stations=[_VALID_STATION])
        result = await _call_user(
            fake, user_input={**_BASE_USER_INPUT, CONF_STATION_ID: "  11035  "}
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_STATION_ID] == "11035"

    async def test_unique_id_based_on_coordinates(self):
        fake = _FakeConfigFlow(stations=[_VALID_STATION])
        await _call_user(fake, user_input=_BASE_USER_INPUT)
        # 5 Dezimalen → ~1 m Auflösung; verhindert Kollisionen nahe gelegener Stationen.
        expected_uid = f"{round(_DEFAULT_LAT, 5)}_{round(_DEFAULT_LON, 5)}"
        assert fake._last_unique_id == expected_uid

    async def test_unique_id_distinguishes_nearby_coordinates(self):
        """Zwei Installationen <100 m Abstand müssen unterschiedliche unique_ids haben."""
        fake1 = _FakeConfigFlow(stations=[_VALID_STATION])
        fake2 = _FakeConfigFlow(stations=[_VALID_STATION])
        # ~80 m Abstand bei lat=48° (1 Dezimalstelle hinter dem dritten Komma)
        await _call_user(fake1, user_input={**_BASE_USER_INPUT, CONF_LATITUDE: 48.21000, CONF_LONGITUDE: 16.37000})
        await _call_user(fake2, user_input={**_BASE_USER_INPUT, CONF_LATITUDE: 48.21070, CONF_LONGITUDE: 16.37000})
        assert fake1._last_unique_id != fake2._last_unique_id


class _FakeReconfigureFlow(_FakeConfigFlow):
    """Test-Double für die Reconfigure-Flow-Variante."""

    def __init__(self, entry_data=None, entry_options=None, stations=None):
        super().__init__(stations=stations)
        self._entry = MagicMock()
        self._entry.entry_id = "test_entry"
        self._entry.title = "Wien"
        self._entry.data = entry_data or {}
        self._entry.options = entry_options or {}
        self._entry.update_listeners = [_async_update_listener]
        self.async_abort = MagicMock(return_value={"type": "abort"})

    def _get_reconfigure_entry(self):
        return self._entry

    @property
    def _update_args(self):
        call = self.hass.config_entries.async_update_entry.call_args
        return call.kwargs if call else None

    def _build_schema_with_defaults(self, entry):
        return MagicMock()


def _submit(step, fake, data):
    if step == "options":
        return _call(fake, data)
    if step == "user":
        return _call_user(fake, data)
    return GeoSphereAustriaPlusConfigFlow.async_step_reconfigure(fake, data)


class TestIncaProbe:
    @pytest.mark.parametrize("step", ["user", "options", "reconfigure"])
    @pytest.mark.parametrize("outcome", ["inside", "empty", "error", "timeout", "unexpected"])
    async def test_probe_keeps_choice(self, step, outcome, inca, monkeypatch):
        if outcome == "timeout":
            monkeypatch.setattr(config_flow, "_INCA_PROBE_TIMEOUT", 0.01)

            async def stall(*args):
                await asyncio.Event().wait()

            inca.side_effect = stall
        elif outcome == "error":
            inca.side_effect = GeoSphereApiError("HTTP 400")
        elif outcome == "unexpected":
            inca.side_effect = OverflowError("invalid timestamp")
        elif outcome == "inside":
            inca.return_value = {"has_rr": True, "total": 1.0}

        fake = _FakeOptionsFlow() if step == "options" else _FakeReconfigureFlow(stations=[])
        data = dict(_BASE_USER_INPUT)
        if step != "user":
            data.update(dict.fromkeys(_INCA_KEYS, True))
        result = await _submit(step, fake, data)
        saved = fake._update_args if step == "reconfigure" else result
        for key in _INCA_KEYS:
            if step == "user":
                assert key not in saved["data"]
            else:
                assert saved["data"][key] is True
        if step == "reconfigure":
            assert saved["unique_id"] == "48.21_16.37"
        inca.assert_awaited_once()
        lat, lon, start, end = inca.await_args.args
        assert (lat, lon) == (_DEFAULT_LAT, _DEFAULT_LON)
        assert start == end

    @pytest.mark.parametrize("step", ["options", "reconfigure"])
    @pytest.mark.parametrize(("station", "switches", "requests"), [
        ("", {}, 1),
        ("11035", {}, 0),
        ("11035", {CONF_ENABLE_LOCATION_CURRENT: True}, 1),
        ("11035", {CONF_ENABLE_PRECIPITATION_LOCATION: True}, 1),
        ("", dict.fromkeys(_INCA_KEYS, True), 1),
        ("", dict.fromkeys(_INCA_KEYS, False), 0),
        ("", {CONF_ENABLE_PRECIPITATION_LOCATION: False}, 1),
        ("", {CONF_ENABLE_LOCATION_CURRENT: False}, 1),
    ])
    async def test_one_probe_when_any_inca_switch_is_on(
        self, step, station, switches, requests, inca
    ):
        """Beide Schalter teilen sich das Dataset: höchstens ein Probeabruf."""
        fake = _FakeOptionsFlow() if step == "options" else _FakeReconfigureFlow(stations=[])
        await _submit(step, fake, {**_BASE_USER_INPUT, CONF_STATION_ID: station, **switches})
        assert inca.await_count == requests

    async def test_probe_timeout_is_named_in_the_log(self, inca, monkeypatch, caplog):
        """Der eigene 5-s-Abbruch wirft einen TimeoutError ohne Text."""
        monkeypatch.setattr(config_flow, "_INCA_PROBE_TIMEOUT", 0.01)

        async def stall(*args):
            await asyncio.Event().wait()

        inca.side_effect = stall
        caplog.set_level(logging.DEBUG, logger=config_flow.__name__)
        await _submit("user", _FakeReconfigureFlow(stations=[]), dict(_BASE_USER_INPUT))

        assert "INCA-Gebietsprüfung fehlgeschlagen: Zeitüberschreitung" in caplog.text

    async def test_external_cancellation_propagates(self, inca):
        inca.side_effect = asyncio.CancelledError
        with pytest.raises(asyncio.CancelledError):
            await _call_user(_FakeConfigFlow(stations=[]), _BASE_USER_INPUT)

    async def test_initial_outside_stores_false_without_station(self, inca):
        inca.side_effect = config_flow.GeoSphereOutOfDomainError("outside")
        fake = _FakeConfigFlow(stations=[])
        result = await _call_user(fake, {**_BASE_USER_INPUT, CONF_STATION_ID: "11035"})
        assert not set(_INCA_KEYS) & set(result["data"])
        inca.assert_not_awaited()
        result = await _call_user(fake, _BASE_USER_INPUT)
        assert [result["data"][key] for key in _INCA_KEYS] == [False, False]
        inca.assert_awaited_once()

    @pytest.mark.parametrize("step", ["options", "reconfigure"])
    @pytest.mark.parametrize(("station", "rain"), [("", True), ("11035", False)])
    async def test_outside_preserves_edits_until_confirmation(
        self, step, station, rain, inca, monkeypatch
    ):
        old = {CONF_ENABLE_PRECIPITATION_LOCATION: True, CONF_LATITUDE: 48.21, "extra": 7}
        edits = {
            **_BASE_USER_INPUT, CONF_NAME: "Neu", CONF_LATITUDE: 52.0, CONF_LONGITUDE: 10.0,
            CONF_STATION_ID: station, CONF_FORECAST_MODELS: [],
            CONF_ENABLE_PRECIPITATION_LOCATION: True, CONF_ENABLE_LOCATION_CURRENT: True,
            CONF_ENABLE_RAIN_NOWCAST: rain,
            CONF_ENABLE_WARNINGS: False, CONF_ENABLE_AIR_QUALITY: False,
            CONF_ENABLE_OPEN_METEO: True, "open_meteo_forecast_days": 9,
            "forecast_alignment": True, "reference_sensor": "sensor.outside",
        }
        inca.side_effect = config_flow.GeoSphereOutOfDomainError("outside")
        if step == "options":
            fake = _FakeOptionsFlow(options=old)
            fake._build_schema = GeoSphereOptionsFlowHandler._build_schema.__get__(fake)
        else:
            fake = _FakeReconfigureFlow(entry_options=old, stations=[])
            fake._schema_from_defaults = GeoSphereAustriaPlusConfigFlow._schema_from_defaults.__get__(fake)
        defaults = {}

        def capture(key, **kwargs):
            defaults[key] = kwargs.get("default", kwargs.get("description", {}).get("suggested_value"))
            return key

        vol = MagicMock()
        vol.Optional.side_effect = vol.Required.side_effect = capture
        monkeypatch.setattr(config_flow, "vol", vol)
        result = await _submit(step, fake, edits)
        assert result["type"] == "form" and result["errors"] == {"base": "inca_out_of_domain"}
        assert defaults == {**edits, **dict.fromkeys(_INCA_KEYS, False)}
        assert inca.await_args.args[:2] == (52.0, 10.0)
        fake.hass.config_entries.async_update_entry.assert_not_called()
        if step == "reconfigure":
            assert fake._update_args is None
        result = await _submit(step, fake, defaults)
        inca.assert_awaited_once()
        if step == "reconfigure":
            assert fake._update_args["options"] == {
                **old, CONF_ENABLE_PRECIPITATION_LOCATION: False, CONF_LATITUDE: 52.0,
            }
            assert fake._update_args["unique_id"] == "52.0_10.0"
            result = fake._update_args
        assert result["data"] == {**defaults, CONF_STATION_ID: station or None}

    async def test_recheck_collision_on_confirmation_without_probe(self, inca):
        fake = _FakeReconfigureFlow(stations=[])
        fake._schema_from_defaults = MagicMock()
        inca.side_effect = config_flow.GeoSphereOutOfDomainError("outside")
        step = GeoSphereAustriaPlusConfigFlow.async_step_reconfigure
        assert (await step(fake, _BASE_USER_INPUT))["type"] == "form"
        other = MagicMock(entry_id="other", unique_id="49.0_16.37", data={}, options={})
        fake.hass.config_entries.async_entries.return_value = [fake._entry, other]
        await step(fake, {
            **_BASE_USER_INPUT, CONF_LATITUDE: 49, **dict.fromkeys(_INCA_KEYS, False),
        })
        fake.async_abort.assert_called_once_with(reason="reconfigure_unique_id_mismatch")
        assert fake._update_args is None
        inca.assert_awaited_once()


    @pytest.mark.parametrize("old_options", [
        {CONF_LATITUDE: 48.21},                                          # vor dem Upgrade gespeichert
        {CONF_LATITUDE: 48.21, CONF_ENABLE_LOCATION_CURRENT: True},      # widerspricht data
    ])
    async def test_confirmed_switch_off_is_effective_after_reload(self, old_options, inca):
        """Options haben Vorrang vor Data; der bestätigte Wert muss trotzdem gelten."""
        fake = _FakeReconfigureFlow(
            entry_data={CONF_ENABLE_LOCATION_CURRENT: False}, entry_options=old_options, stations=[]
        )
        await _submit("reconfigure", fake, {
            **_BASE_USER_INPUT, **dict.fromkeys(_INCA_KEYS, False),
        })
        saved = fake._update_args
        for key in _INCA_KEYS:
            assert saved["options"].get(key, saved["data"].get(key)) is False


class TestLocationCurrentSwitch:
    """Schalter für die Istwerte am Standort (#113), Regel wie beim Tagesniederschlag."""

    @staticmethod
    def _defaults(build, monkeypatch):
        captured = {}

        def optional(key, **kwargs):
            captured[key] = kwargs.get("default")
            return key

        vol = MagicMock()
        vol.Optional.side_effect = optional
        monkeypatch.setattr(config_flow, "vol", vol)
        build()
        return captured

    def test_initial_setup_has_no_switch(self, monkeypatch):
        flow = _make_real_flow()
        shown = self._defaults(flow._build_schema, monkeypatch)
        assert not {*_INCA_KEYS, CONF_ENABLE_RAIN_NOWCAST} & set(shown)

    @pytest.mark.parametrize(("data", "options", "expected"), [
        ({}, {}, True),
        ({CONF_STATION_ID: "11035"}, {}, False),
        ({CONF_ENABLE_PRECIPITATION_LOCATION: False}, {}, True),
        ({CONF_ENABLE_LOCATION_CURRENT: True}, {CONF_ENABLE_LOCATION_CURRENT: False}, False),
    ])
    async def test_forms_show_the_effective_value(self, data, options, expected, monkeypatch):
        flow = _make_real_flow()
        entry = MagicMock(title="Wien", data=data, options=options)
        shown = self._defaults(lambda: flow._build_schema_with_defaults(entry), monkeypatch)
        assert shown[CONF_ENABLE_LOCATION_CURRENT] is expected

        fake = _FakeOptionsFlow(options=options, data=data)
        fake._build_schema = GeoSphereOptionsFlowHandler._build_schema.__get__(fake)
        captured = {}
        config_flow.vol.Optional.side_effect = (
            lambda key, **kwargs: captured.setdefault(key, kwargs.get("default")) and key
        )
        await _call(fake, None)
        assert captured[CONF_ENABLE_LOCATION_CURRENT] is expected

    @pytest.mark.parametrize(("extra", "expected"), [
        ({}, True),
        ({CONF_STATION_ID: "11035"}, False),
        ({CONF_STATION_ID: "11035", CONF_ENABLE_LOCATION_CURRENT: True}, True),
        ({CONF_ENABLE_LOCATION_CURRENT: False}, False),
    ])
    async def test_options_store_the_effective_value(self, extra, expected):
        result = await _call(_FakeOptionsFlow(), {**_BASE_USER_INPUT, **extra})
        assert result["data"][CONF_ENABLE_LOCATION_CURRENT] is expected


class TestRainNowcastSwitch:
    """Schalter für den Regen-Nowcast (#131): ohne Auswahl aus, unabhängig von der Station."""

    @pytest.mark.parametrize(("data", "options", "expected"), [
        ({}, {}, False),
        ({CONF_STATION_ID: "11035"}, {}, False),
        ({CONF_ENABLE_RAIN_NOWCAST: True}, {}, True),
        ({CONF_ENABLE_RAIN_NOWCAST: True}, {CONF_ENABLE_RAIN_NOWCAST: False}, False),
    ])
    async def test_forms_show_the_effective_value(self, data, options, expected, monkeypatch):
        defaults = TestLocationCurrentSwitch._defaults
        flow = _make_real_flow()
        entry = MagicMock(title="Wien", data=data, options=options)
        shown = defaults(lambda: flow._build_schema_with_defaults(entry), monkeypatch)
        assert shown[CONF_ENABLE_RAIN_NOWCAST] is expected

        fake = _FakeOptionsFlow(options=options, data=data)
        fake._build_schema = GeoSphereOptionsFlowHandler._build_schema.__get__(fake)
        form = {}
        config_flow.vol.Optional.side_effect = (
            lambda key, **kwargs: form.setdefault(key, kwargs.get("default")) and key
        )
        await _call(fake, None)
        assert form[CONF_ENABLE_RAIN_NOWCAST] is expected

    @pytest.mark.parametrize("step", ["user", "options", "reconfigure"])
    @pytest.mark.parametrize("value", [None, True, False])
    async def test_only_a_submitted_value_is_stored(self, step, value, inca):
        fake = _FakeOptionsFlow() if step == "options" else _FakeReconfigureFlow(stations=[])
        extra = {} if value is None else {CONF_ENABLE_RAIN_NOWCAST: value}
        result = await _submit(step, fake, {**_BASE_USER_INPUT, **extra})
        saved = fake._update_args if step == "reconfigure" else result
        assert saved["data"].get(CONF_ENABLE_RAIN_NOWCAST) is value

    async def test_setup_outside_inca_leaves_the_nowcast_alone(self, inca):
        """Über das Nowcast-Gebiet entscheidet nur die Nowcast-Antwort."""
        inca.side_effect = config_flow.GeoSphereOutOfDomainError("outside")
        result = await _call_user(_FakeConfigFlow(stations=[]), _BASE_USER_INPUT)
        assert CONF_ENABLE_RAIN_NOWCAST not in result["data"]


class TestReconfigureFlow:
    """Gold-Tier: async_step_reconfigure ermöglicht User-Änderungen
    am bestehenden Eintrag ohne Lösch-Re-Setup."""

    async def test_shows_form_with_defaults_from_entry(self):
        from custom_components.geosphere_austria_plus.config_flow import (
            GeoSphereAustriaPlusConfigFlow,
        )
        fake = _FakeReconfigureFlow(
            entry_data={**_BASE_USER_INPUT, CONF_LATITUDE: 47.5, CONF_LONGITUDE: 13.1},
            stations=[_VALID_STATION],
        )
        result = await GeoSphereAustriaPlusConfigFlow.async_step_reconfigure(fake, None)
        assert result["type"] == "form"
        assert result["step_id"] == "reconfigure"

    async def test_updates_entry_on_submit(self):
        from custom_components.geosphere_austria_plus.config_flow import (
            GeoSphereAustriaPlusConfigFlow,
        )
        fake = _FakeReconfigureFlow(
            entry_data={**_BASE_USER_INPUT, CONF_LATITUDE: 47.5, CONF_LONGITUDE: 13.1},
            stations=[_VALID_STATION],
        )
        new_input = {**_BASE_USER_INPUT, CONF_LATITUDE: 48.21, CONF_LONGITUDE: 16.37}
        result = await GeoSphereAustriaPlusConfigFlow.async_step_reconfigure(fake, new_input)
        assert result["type"] == "abort"
        assert fake._update_args is not None
        assert fake._update_args["data"][CONF_LATITUDE] == 48.21
        assert fake._update_args["data"][CONF_LONGITUDE] == 16.37
        assert fake._update_args["options"] == {}
        fake.async_abort.assert_called_once_with(reason="reconfigure_successful")

    @pytest.mark.parametrize(("changed", "listening"), [(True, True), (True, False), (False, True)])
    async def test_only_schedule_reload_when_listener_will_not_run(self, changed, listening):
        fake = _FakeReconfigureFlow(stations=[])
        if not listening:
            fake._entry.update_listeners = [MagicMock()]  # anderer Listener
        entries = fake.hass.config_entries
        entries.async_update_entry.return_value = changed
        await GeoSphereAustriaPlusConfigFlow.async_step_reconfigure(fake, _BASE_USER_INPUT)
        entries.async_update_entry.assert_called_once()
        if changed and listening:
            entries.async_schedule_reload.assert_not_called()
        else:
            entries.async_schedule_reload.assert_called_once_with(fake._entry.entry_id)

    async def test_submit_overrides_saved_options(self):
        """Options haben Vorrang vor Data: Reconfigure muss sie mitziehen."""
        from custom_components.geosphere_austria_plus.config_flow import (
            GeoSphereAustriaPlusConfigFlow,
        )
        fake = _FakeReconfigureFlow(
            entry_data={**_BASE_USER_INPUT, CONF_LATITUDE: 47.5, CONF_LONGITUDE: 13.1},
            entry_options={CONF_LATITUDE: 47.5, "enable_warnings": True, "fremd": 1},
            stations=[_VALID_STATION],
        )
        new_input = {
            **_BASE_USER_INPUT, CONF_LATITUDE: 48.21, CONF_LONGITUDE: 16.37,
            "enable_warnings": False,
        }
        await GeoSphereAustriaPlusConfigFlow.async_step_reconfigure(fake, new_input)
        # Nur bereits gespeicherte Schlüssel werden überschrieben, der Rest bleibt
        assert fake._update_args["options"] == {
            CONF_LATITUDE: 48.21, "enable_warnings": False, "fremd": 1,
        }

    @pytest.mark.parametrize("other", [True, False])
    async def test_reconfigure_only_aborts_for_another_entry(self, other, inca):
        fake = _FakeReconfigureFlow(stations=[])
        match = MagicMock(entry_id="other", data={}, options={}) if other else fake._entry
        match.unique_id = "48.21_16.37"
        fake.hass.config_entries.async_entries.return_value = [match]
        await GeoSphereAustriaPlusConfigFlow.async_step_reconfigure(fake, _BASE_USER_INPUT)
        if other:
            fake.async_abort.assert_called_once_with(reason="reconfigure_unique_id_mismatch")
            assert fake._update_args is None
            inca.assert_not_awaited()
        else:
            assert fake._update_args["unique_id"] == "48.21_16.37"

    async def test_invalid_models_are_filtered_out(self):
        fake = _FakeConfigFlow(stations=[_VALID_STATION])
        result = await _call_user(
            fake,
            user_input={**_BASE_USER_INPUT, CONF_FORECAST_MODELS: ["invalid-model"]},
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_FORECAST_MODELS] == []

    async def test_empty_models_stored_as_empty_list(self):
        fake = _FakeConfigFlow(stations=[_VALID_STATION])
        result = await _call_user(
            fake, user_input={**_BASE_USER_INPUT, CONF_FORECAST_MODELS: []}
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_FORECAST_MODELS] == []

    async def test_mix_valid_and_invalid_models(self):
        fake = _FakeConfigFlow(stations=[_VALID_STATION])
        result = await _call_user(
            fake,
            user_input={
                **_BASE_USER_INPUT,
                CONF_FORECAST_MODELS: ["nwp-v2-1h-1km", "bad-model"],
            },
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_FORECAST_MODELS] == ["nwp-v2-1h-1km"]

    async def test_user_coordinates_stored(self):
        """Koordinaten kommen aus der Nutzereingabe, nicht aus der Station."""
        fake = _FakeConfigFlow(stations=[_VALID_STATION])
        result = await _call_user(
            fake,
            user_input={**_BASE_USER_INPUT, CONF_LATITUDE: 47.5, CONF_LONGITUDE: 13.1},
        )
        assert result["data"][CONF_LATITUDE] == 47.5
        assert result["data"][CONF_LONGITUDE] == 13.1

    async def test_stations_none_triggers_api_load(self):
        """Wenn _stations None ist, wird die API aufgerufen."""
        from unittest.mock import patch, AsyncMock as AM

        fake = _FakeConfigFlow()  # _stations = None
        mock_stations = [_VALID_STATION]

        with patch(
            "custom_components.geosphere_austria_plus.config_flow.GeoSphereApi"
        ) as MockApi:
            MockApi.return_value.get_stations = AM(return_value=mock_stations)
            await _call_user(fake, user_input=None)

        assert fake._stations == mock_stations

    async def test_stations_not_reloaded_when_already_set(self):
        """Stationsliste wird nur einmal geladen."""
        fake = _FakeConfigFlow(stations=[_VALID_STATION])
        await _call_user(fake, user_input=None)
        fake.hass.helpers.aiohttp_client.async_get_clientsession.assert_not_called()

    async def test_enable_warnings_true_stored(self):
        fake = _FakeConfigFlow(stations=[_VALID_STATION])
        result = await _call_user(
            fake, user_input={**_BASE_USER_INPUT, CONF_ENABLE_WARNINGS: True}
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_ENABLE_WARNINGS] is True

    async def test_enable_warnings_false_stored(self):
        fake = _FakeConfigFlow(stations=[_VALID_STATION])
        result = await _call_user(
            fake, user_input={**_BASE_USER_INPUT, CONF_ENABLE_WARNINGS: False}
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_ENABLE_WARNINGS] is False

    async def test_enable_air_quality_true_stored(self):
        fake = _FakeConfigFlow(stations=[_VALID_STATION])
        result = await _call_user(
            fake, user_input={**_BASE_USER_INPUT, CONF_ENABLE_AIR_QUALITY: True}
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_ENABLE_AIR_QUALITY] is True

    async def test_enable_air_quality_false_stored(self):
        fake = _FakeConfigFlow(stations=[_VALID_STATION])
        result = await _call_user(
            fake, user_input={**_BASE_USER_INPUT, CONF_ENABLE_AIR_QUALITY: False}
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_ENABLE_AIR_QUALITY] is False

    async def test_enable_warnings_defaults_to_true_when_missing(self):
        fake = _FakeConfigFlow(stations=[_VALID_STATION])
        result = await _call_user(fake, user_input=_BASE_USER_INPUT)
        assert result["type"] == "create_entry"
        assert result["data"][CONF_ENABLE_WARNINGS] is True

    async def test_enable_air_quality_defaults_to_true_when_missing(self):
        fake = _FakeConfigFlow(stations=[_VALID_STATION])
        result = await _call_user(fake, user_input=_BASE_USER_INPUT)
        assert result["type"] == "create_entry"
        assert result["data"][CONF_ENABLE_AIR_QUALITY] is True

    async def test_enable_open_meteo_true_stored(self):
        fake = _FakeConfigFlow(stations=[_VALID_STATION])
        result = await _call_user(
            fake, user_input={**_BASE_USER_INPUT, CONF_ENABLE_OPEN_METEO: True}
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_ENABLE_OPEN_METEO] is True

    async def test_enable_open_meteo_false_stored(self):
        fake = _FakeConfigFlow(stations=[_VALID_STATION])
        result = await _call_user(
            fake, user_input={**_BASE_USER_INPUT, CONF_ENABLE_OPEN_METEO: False}
        )
        assert result["type"] == "create_entry"
        assert result["data"][CONF_ENABLE_OPEN_METEO] is False

    async def test_enable_open_meteo_defaults_to_false_when_missing(self):
        fake = _FakeConfigFlow(stations=[_VALID_STATION])
        result = await _call_user(fake, user_input=_BASE_USER_INPUT)
        assert result["type"] == "create_entry"
        assert result["data"][CONF_ENABLE_OPEN_METEO] is False


# ---------------------------------------------------------------------------
# Module-level helpers
# ---------------------------------------------------------------------------

class TestStationOptions:
    def test_empty_stations_returns_only_none_option(self):
        from custom_components.geosphere_austria_plus.config_flow import _station_options
        result = _station_options([])
        assert len(result) == 1
        assert result[0]["value"] == ""

    def test_stations_sorted_alphabetically(self):
        from custom_components.geosphere_austria_plus.config_flow import _station_options
        result = _station_options([
            {"id": "11150", "name": "Salzburg", "lat": 47.8, "lon": 13.0},
            {"id": "11035", "name": "Wien", "lat": 48.2, "lon": 16.4},
            {"id": "11101", "name": "Innsbruck", "lat": 47.3, "lon": 11.4},
        ])
        # First entry is the empty option, then alphabetical names.
        names = [r["label"] for r in result[1:]]
        assert names == ["Innsbruck (11101)", "Salzburg (11150)", "Wien (11035)"]


class TestAsyncGetOptionsFlow:
    def test_returns_options_flow_handler(self):
        from custom_components.geosphere_austria_plus.config_flow import (
            GeoSphereAustriaPlusConfigFlow,
            GeoSphereOptionsFlowHandler,
        )
        handler = GeoSphereAustriaPlusConfigFlow.async_get_options_flow(MagicMock())
        assert isinstance(handler, GeoSphereOptionsFlowHandler)


# ---------------------------------------------------------------------------
# Station-API fallback in all three flows
# ---------------------------------------------------------------------------

class TestStationApiFallback:
    """When GeoSphere's /station/all endpoint fails, options and reconfigure
    fall back to an empty station list, so existing entries stay editable."""

    async def test_options_flow_api_error_yields_empty_stations(self):
        from custom_components.geosphere_austria_plus.api import GeoSphereApiError
        fake = _FakeOptionsFlow()
        fake._stations = None  # force API load
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(
                "custom_components.geosphere_austria_plus.config_flow.GeoSphereApi",
                lambda session: MagicMock(get_stations=AsyncMock(side_effect=GeoSphereApiError("boom"))),
            )
            await _call(fake, user_input=None)
        assert fake._stations == []

    async def test_reconfigure_api_error_yields_empty_stations(self):
        from custom_components.geosphere_austria_plus.config_flow import (
            GeoSphereAustriaPlusConfigFlow,
        )
        from custom_components.geosphere_austria_plus.api import GeoSphereApiError
        fake = _FakeReconfigureFlow(entry_data=_BASE_USER_INPUT)
        fake._stations = None
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(
                "custom_components.geosphere_austria_plus.config_flow.GeoSphereApi",
                lambda session: MagicMock(get_stations=AsyncMock(side_effect=GeoSphereApiError("boom"))),
            )
            await GeoSphereAustriaPlusConfigFlow.async_step_reconfigure(fake, None)
        assert fake._stations == []


class TestConnectionBeforeSetup:
    """Ohne Antwort von GeoSphere legt die Ersteinrichtung keinen Eintrag an."""

    @pytest.fixture
    def stations(self, monkeypatch):
        fetch = AsyncMock(side_effect=GeoSphereApiError("HTTP 503"))
        monkeypatch.setattr(GeoSphereApi, "get_stations", fetch)
        return fetch

    async def test_form_names_the_missing_connection(self, stations):
        result = await _call_user(_FakeConfigFlow(), None)
        assert result["type"] == "form"
        assert result["errors"] == {"base": "cannot_connect"}

    async def test_no_entry_without_connection(self, stations, inca):
        fake = _FakeConfigFlow()
        fake._schema_from_defaults = lambda **kwargs: kwargs
        await _call_user(fake, None)
        result = await _call_user(fake, _BASE_USER_INPUT)
        assert result["type"] == "form"
        assert result["errors"] == {"base": "cannot_connect"}
        assert stations.await_count == 2
        inca.assert_not_awaited()

    async def test_entry_once_geosphere_answers_again(self, stations):
        fake = _FakeConfigFlow()
        await _call_user(fake, None)
        stations.side_effect = None
        stations.return_value = [_VALID_STATION]
        result = await _call_user(fake, _BASE_USER_INPUT)
        assert result["type"] == "create_entry"
        assert fake._stations == [_VALID_STATION]

    async def test_connection_is_tested_once_per_dialog(self, stations):
        stations.side_effect = None
        stations.return_value = []
        fake = _FakeConfigFlow()
        await _call_user(fake, None)
        assert (await _call_user(fake, _BASE_USER_INPUT))["type"] == "create_entry"
        stations.assert_awaited_once()

    async def test_form_keeps_the_input(self, stations):
        flow = _make_real_flow()
        flow._stations = None
        flow.async_set_unique_id = AsyncMock()
        flow._abort_if_unique_id_configured = MagicMock()
        flow.hass.config_entries.async_entries.return_value = []
        flow.async_show_form = lambda **kwargs: kwargs
        flow._schema_from_defaults = lambda *args, **kwargs: kwargs
        edits = {
            **_BASE_USER_INPUT, CONF_NAME: "Neu", CONF_LATITUDE: 47.07, CONF_LONGITUDE: 15.44,
            CONF_STATION_ID: "11035", CONF_FORECAST_MODELS: [], CONF_ENABLE_WARNINGS: False,
            CONF_ENABLE_OPEN_METEO: True,
        }
        shown = (await flow.async_step_user(edits))["data_schema"]
        assert (shown["name"], shown["lat"], shown["lon"]) == ("Neu", 47.07, 15.44)
        assert (shown["station"], shown["models"]) == ("11035", [])
        assert (shown["enable_warnings"], shown["enable_open_meteo"]) == (False, True)
        # Diese Schalter fragt die Ersteinrichtung nicht ab.
        assert {shown[key] for key in (
            "enable_precipitation_location", "enable_location_current", "enable_rain_nowcast",
        )} == {None}


# ---------------------------------------------------------------------------
# Schema construction (no _build_schema stub)
# ---------------------------------------------------------------------------

def _make_real_flow(stations=None) -> "GeoSphereAustriaPlusConfigFlow":  # noqa: F821
    """Instantiate the real ConfigFlow class for schema tests.

    The _FakeConfigFlow used elsewhere stubs _build_schema to MagicMock,
    so the real schema-construction code is never exercised. Here we use
    the actual class (which inherits from conftest's _MockConfigFlow → has
    self.hass = MagicMock() after __init__).
    """
    from custom_components.geosphere_austria_plus.config_flow import (
        GeoSphereAustriaPlusConfigFlow,
    )
    flow = GeoSphereAustriaPlusConfigFlow()
    flow.hass.config.location_name = _DEFAULT_NAME
    flow.hass.config.latitude = _DEFAULT_LAT
    flow.hass.config.longitude = _DEFAULT_LON
    flow._stations = stations if stations is not None else []
    return flow


class TestSchemaConstruction:
    """Exercise the real _schema_from_defaults and _build_schema_with_defaults
    bodies — the existing _FakeConfigFlow stubs _build_schema to a MagicMock,
    so neither real method ran before."""

    def test_schema_from_defaults_with_stations_uses_select(self):
        """With non-empty stations, station_field branch goes to SelectSelector."""
        flow = _make_real_flow(stations=[_VALID_STATION])
        schema = flow._schema_from_defaults(
            "Wien", 48.21, 16.37, "11035",
            ["nwp-v2-1h-1km"],
            True, True, False, 5,
        )
        assert schema is not None

    def test_schema_from_defaults_without_stations_uses_text(self):
        """With empty stations, station_field branch goes to TextSelector."""
        flow = _make_real_flow(stations=[])
        schema = flow._schema_from_defaults(
            "Wien", 48.21, 16.37, "",
            ["nwp-v2-1h-1km"],
            True, True, False, 5,
        )
        assert schema is not None

    def test_build_schema_with_defaults_reads_options_over_data(self):
        """Options should win over data when both keys are present."""
        flow = _make_real_flow()
        entry = MagicMock()
        entry.title = "Wien"
        entry.data = {
            CONF_LATITUDE: 47.0, CONF_LONGITUDE: 13.0,
            CONF_FORECAST_MODELS: ["nwp-v2-1h-1km"],
        }
        entry.options = {
            CONF_LATITUDE: 48.21, CONF_LONGITUDE: 16.37,
            CONF_FORECAST_MODELS: ["nowcast-v1-15min-1km"],
        }
        schema = flow._build_schema_with_defaults(entry)
        assert schema is not None

    def test_build_schema_with_defaults_falls_back_to_data(self):
        """When options is empty, data values are used."""
        flow = _make_real_flow()
        entry = MagicMock()
        entry.title = "Wien"
        entry.data = {
            CONF_LATITUDE: 47.0, CONF_LONGITUDE: 13.0,
            CONF_FORECAST_MODELS: ["nwp-v2-1h-1km"],
        }
        entry.options = {}
        schema = flow._build_schema_with_defaults(entry)
        assert schema is not None

    def test_build_schema_with_defaults_uses_default_model_when_neither_set(self):
        """Neither data nor options has the forecast_models key → fallback."""
        flow = _make_real_flow()
        entry = MagicMock()
        entry.title = "Wien"
        entry.data = {CONF_LATITUDE: 47.0, CONF_LONGITUDE: 13.0}
        entry.options = {}
        schema = flow._build_schema_with_defaults(entry)
        assert schema is not None

    def test_real_build_schema_runs_without_stub(self):
        """Verify the user-step _build_schema (no defaults) executes."""
        flow = _make_real_flow()
        schema = flow._build_schema()
        assert schema is not None


# ---------------------------------------------------------------------------
# Station wieder entfernen
# ---------------------------------------------------------------------------

def _station_field_kwargs(build):
    """kwargs des Stationsfelds einsammeln (voluptuous ist in den Tests gemockt)."""
    from unittest.mock import patch

    from custom_components.geosphere_austria_plus import config_flow

    captured: dict = {}

    def _optional(key, **kwargs):
        captured[key] = kwargs
        return key

    fake_vol = MagicMock()
    fake_vol.Required.side_effect = lambda key, **_kw: key
    fake_vol.Optional.side_effect = _optional
    fake_vol.Schema.side_effect = lambda mapping: mapping
    with patch.object(config_flow, "vol", fake_vol):
        build()
    return captured[CONF_STATION_ID]


class TestStationCanBeCleared:
    """Leert man das Stationsfeld mit dem X, schickt das Frontend den Schlüssel
    nicht mit. Ein `default` würde dann wieder die alte Station einsetzen;
    deshalb steht die Station nur als `suggested_value` im Schema."""

    def test_options_schema_suggests_station_without_default(self):
        handler = GeoSphereOptionsFlowHandler()
        handler._stations = [_VALID_STATION]

        kwargs = _station_field_kwargs(
            lambda: handler._build_schema(
                "Wien", _DEFAULT_LAT, _DEFAULT_LON, "11035", []
            )
        )

        assert "default" not in kwargs
        assert kwargs["description"] == {"suggested_value": "11035"}

    def test_reconfigure_schema_suggests_station_without_default(self):
        flow = _make_real_flow(stations=[_VALID_STATION])
        entry = MagicMock()
        entry.title = "Wien"
        entry.data = {
            CONF_LATITUDE: _DEFAULT_LAT,
            CONF_LONGITUDE: _DEFAULT_LON,
            CONF_STATION_ID: "11035",
        }
        entry.options = {}

        kwargs = _station_field_kwargs(
            lambda: flow._build_schema_with_defaults(entry)
        )

        assert "default" not in kwargs
        assert kwargs["description"] == {"suggested_value": "11035"}

    async def test_options_submit_without_station_key_removes_station(self):
        user_input = {
            k: v for k, v in _BASE_USER_INPUT.items() if k != CONF_STATION_ID
        }
        fake = _FakeOptionsFlow(data={CONF_STATION_ID: "11035"})

        result = await _call(fake, user_input)

        assert result["type"] == "create_entry"
        assert result["data"][CONF_STATION_ID] is None


# ---------------------------------------------------------------------------
# Entfernung und Höhe im Stations-Dropdown (#114)
# ---------------------------------------------------------------------------


def _capture_station_options(build) -> list[dict]:
    """Extrahiert die `options`-Liste des Stations-SelectSelectors aus dem Schema."""
    from unittest.mock import patch

    captured: list[list[dict]] = []

    def _capture_config(**kwargs):
        if kwargs.get("mode") == config_flow.SelectSelectorMode.DROPDOWN:
            captured.append(kwargs["options"])
        return MagicMock()

    with patch.object(config_flow, "SelectSelectorConfig", side_effect=_capture_config):
        build()
    assert len(captured) == 1
    return captured[0]


class TestStationOptionsDistanceAndAltitude:
    """Labels, Sortierung und fehlende Metadaten im Stations-Dropdown."""

    def test_label_with_distance_and_altitude_without_elevation_diff(self):
        from custom_components.geosphere_austria_plus.config_flow import _station_options

        # 0.072° Breitenunterschied entspricht ≈ 8.01 km → "8 km"
        stations = [
            {
                "id": "11389",
                "name": "St. Pölten Landhaus",
                "lat": 48.2767,
                "lon": 15.6256,
                "altitude": 270,
            }
        ]
        result = _station_options(stations, ref_lat=48.2047, ref_lon=15.6256)
        assert result[0]["value"] == ""
        assert result[1]["value"] == "11389"
        assert result[1]["label"] == "St. Pölten Landhaus (11389) \u2013 8 km, 270 m"

    def test_label_with_positive_negative_and_zero_altitude_diff(self):
        from custom_components.geosphere_austria_plus.config_flow import _station_options

        ref_lat, ref_lon = 48.2047, 15.6256
        stations = [
            {
                "id": "11389",
                "name": "St. Pölten Landhaus",
                "lat": 48.2767,
                "lon": 15.6256,
                "altitude": 270,
            }
        ]
        higher = _station_options(stations, ref_lat=ref_lat, ref_lon=ref_lon, ref_elevation=150)
        assert higher[1]["label"] == "St. Pölten Landhaus (11389) \u2013 8 km, 270 m (+120 m)"

        lower = _station_options(stations, ref_lat=ref_lat, ref_lon=ref_lon, ref_elevation=310)
        assert lower[1]["label"] == "St. Pölten Landhaus (11389) \u2013 8 km, 270 m (\u221240 m)"

        same = _station_options(stations, ref_lat=ref_lat, ref_lon=ref_lon, ref_elevation=270)
        assert same[1]["label"] == "St. Pölten Landhaus (11389) \u2013 8 km, 270 m (\u00b10 m)"

        # Nachkommawerte: Differenz konsistent aus gerundeten Höhen (270 − 151 = +119)
        frac_stations = [{**stations[0], "altitude": 270.4}]
        frac = _station_options(
            frac_stations, ref_lat=ref_lat, ref_lon=ref_lon, ref_elevation=150.6
        )
        assert frac[1]["label"] == "St. Pölten Landhaus (11389) \u2013 8 km, 270 m (+119 m)"

    def test_distance_below_one_km_shows_less_than_1_km(self):
        from custom_components.geosphere_austria_plus.config_flow import _station_options

        ref_lat, ref_lon = 48.21, 16.37
        stations = [
            {"id": "11035", "name": "Wien Hohe Warte", "lat": 48.21, "lon": 16.37, "altitude": 198},
            {"id": "11036", "name": "Wien Nah", "lat": 48.2145, "lon": 16.37, "altitude": 200},
            # 0.0085° ≈ 0.945 km: knapp unter 1 km (muss "< 1 km" bleiben, nicht auf "1 km" runden)
            {"id": "11038", "name": "Wien 950m", "lat": 48.2185, "lon": 16.37, "altitude": 202},
            {"id": "11037", "name": "Wien 1km", "lat": 48.219, "lon": 16.37, "altitude": 205},
        ]
        result = _station_options(stations, ref_lat=ref_lat, ref_lon=ref_lon)
        labels = [r["label"] for r in result[1:]]
        assert labels == [
            "Wien Hohe Warte (11035) \u2013 < 1 km, 198 m",
            "Wien Nah (11036) \u2013 < 1 km, 200 m",
            "Wien 950m (11038) \u2013 < 1 km, 202 m",
            "Wien 1km (11037) \u2013 1 km, 205 m",
        ]

    def test_missing_coordinates_and_altitude_handled_gracefully(self):
        from custom_components.geosphere_austria_plus.config_flow import _station_options

        ref_lat, ref_lon = 48.2047, 15.6256
        stations = [
            {"id": "1", "name": "NoCoordsNoAlt"},
            {"id": "2", "name": "NoCoordsWithAlt", "lat": None, "lon": None, "altitude": 450},
            {"id": "3", "name": "NoAlt", "lat": 48.2767, "lon": 15.6256, "altitude": None},
            {"id": "4", "name": "InvalidCoords", "lat": float("nan"), "lon": 15.6, "altitude": 300},
            {"id": "5", "name": "BoolAlt", "lat": 48.2047, "lon": 15.6256, "altitude": True},
            {"id": "6", "name": "OutOfRange", "lat": 95.0, "lon": 15.6, "altitude": "n/a"},
            {"id": "7", "name": "StringValues", "lat": "48.2767", "lon": "15.6256", "altitude": "270"},
        ]
        result = _station_options(stations, ref_lat=ref_lat, ref_lon=ref_lon, ref_elevation=200)
        assert [r["value"] for r in result] == ["", "5", "3", "7", "4", "1", "2", "6"]
        assert [r["label"] for r in result[1:]] == [
            "BoolAlt (5) \u2013 < 1 km",
            "NoAlt (3) \u2013 8 km",
            "StringValues (7) \u2013 8 km, 270 m (+70 m)",
            "InvalidCoords (4) \u2013 300 m (+100 m)",
            "NoCoordsNoAlt (1)",
            "NoCoordsWithAlt (2) \u2013 450 m (+250 m)",
            "OutOfRange (6)",
        ]

    def test_sorted_by_distance_ascending_with_empty_top_and_missing_coords_end(self):
        from custom_components.geosphere_austria_plus.config_flow import _station_options

        # Referenz: Wien (48.21, 16.37)
        stations = [
            {"id": "11101", "name": "Innsbruck", "lat": 47.26, "lon": 11.35, "altitude": 578},
            {"id": "99999", "name": "Aachen Unbekannt", "lat": None, "lon": 16.37, "altitude": 100},
            {"id": "11150", "name": "Salzburg", "lat": 47.80, "lon": 13.00, "altitude": 430},
            {"id": "11035", "name": "Zentral Wien", "lat": 48.21, "lon": 16.37, "altitude": 198},
            {"id": "99998", "name": "Bregenz Unbekannt", "lat": 47.50, "lon": None},
        ]
        result = _station_options(stations, ref_lat=48.21, ref_lon=16.37)
        assert [r["value"] for r in result] == ["", "11035", "11150", "11101", "99999", "99998"]


class TestReferenceElevationRule:
    """Höhendifferenz nur bei Heimstandort (<= 1 km) und hass.config.elevation > 0."""

    def test_uses_elevation_at_home_location_when_positive(self):
        from custom_components.geosphere_austria_plus.config_flow import _reference_elevation

        hass = MagicMock()
        hass.config.latitude = 48.21
        hass.config.longitude = 16.37
        hass.config.elevation = 180
        assert _reference_elevation(hass, 48.21, 16.37) == 180.0
        # ~0.5 km entfernt → noch innerhalb von ~1 km
        assert _reference_elevation(hass, 48.2145, 16.37) == 180.0

    def test_ignores_elevation_when_far_from_home_location(self):
        from custom_components.geosphere_austria_plus.config_flow import _reference_elevation

        hass = MagicMock()
        hass.config.latitude = 48.21
        hass.config.longitude = 16.37
        hass.config.elevation = 180
        # ~2.2 km entfernt → anderer Standort
        assert _reference_elevation(hass, 48.23, 16.37) is None

    @pytest.mark.parametrize("elevation", [0, -10, None, False, float("nan"), MagicMock()])
    def test_ignores_unconfigured_or_non_positive_elevation(self, elevation):
        from custom_components.geosphere_austria_plus.config_flow import _reference_elevation

        hass = MagicMock()
        hass.config.latitude = 48.21
        hass.config.longitude = 16.37
        hass.config.elevation = elevation
        assert _reference_elevation(hass, 48.21, 16.37) is None

    def test_ignores_elevation_when_home_coordinates_missing(self):
        from custom_components.geosphere_austria_plus.config_flow import _reference_elevation

        hass = MagicMock()
        hass.config.latitude = None
        hass.config.longitude = None
        hass.config.elevation = 180
        assert _reference_elevation(hass, 48.21, 16.37) is None


class TestStationPickerAllFlows:
    """Alle drei Flows (user, options, reconfigure) übergeben Referenzkoordinaten & Höhe."""

    _STATIONS = [
        {"id": "11101", "name": "Innsbruck", "lat": 47.26, "lon": 11.35, "altitude": 578},
        {"id": "11035", "name": "Wien", "lat": 48.21, "lon": 16.37, "altitude": 200},
    ]

    def test_user_flow_uses_ha_home_location_and_elevation(self):
        flow = _make_real_flow(stations=self._STATIONS)
        flow.hass.config.latitude = 48.21
        flow.hass.config.longitude = 16.37
        flow.hass.config.elevation = 150

        options = _capture_station_options(flow._build_schema)
        assert [o["value"] for o in options] == ["", "11035", "11101"]
        assert options[1]["label"] == "Wien (11035) \u2013 < 1 km, 200 m (+50 m)"

    def test_user_flow_omits_altitude_diff_when_elevation_zero(self):
        flow = _make_real_flow(stations=self._STATIONS)
        flow.hass.config.latitude = 48.21
        flow.hass.config.longitude = 16.37
        flow.hass.config.elevation = 0

        options = _capture_station_options(flow._build_schema)
        assert options[1]["label"] == "Wien (11035) \u2013 < 1 km, 200 m"

    def test_options_flow_uses_stored_coordinates_and_elevation_rule(self):
        handler = GeoSphereOptionsFlowHandler()
        handler._stations = list(self._STATIONS)
        handler.hass.config.latitude = 48.21
        handler.hass.config.longitude = 16.37
        handler.hass.config.elevation = 150

        # Gespeicherte Koordinaten bei Innsbruck (weit weg vom HA-Heimstandort Wien)
        options = _capture_station_options(
            lambda: handler._build_schema("Innsbruck", 47.26, 11.35, "", [])
        )
        assert [o["value"] for o in options] == ["", "11101", "11035"]
        assert options[1]["label"] == "Innsbruck (11101) \u2013 < 1 km, 578 m"

        # Gespeicherte Koordinaten am HA-Heimstandort Wien → mit Höhendifferenz
        options_home = _capture_station_options(
            lambda: handler._build_schema("Wien", 48.21, 16.37, "", [])
        )
        assert [o["value"] for o in options_home] == ["", "11035", "11101"]
        assert options_home[1]["label"] == "Wien (11035) \u2013 < 1 km, 200 m (+50 m)"

    def test_reconfigure_flow_uses_entry_coordinates_and_elevation_rule(self):
        flow = _make_real_flow(stations=self._STATIONS)
        flow.hass.config.latitude = 48.21
        flow.hass.config.longitude = 16.37
        flow.hass.config.elevation = 150

        entry = MagicMock()
        entry.title = "Innsbruck"
        entry.data = {CONF_LATITUDE: 47.26, CONF_LONGITUDE: 11.35}
        entry.options = {}

        options = _capture_station_options(lambda: flow._build_schema_with_defaults(entry))
        assert [o["value"] for o in options] == ["", "11101", "11035"]
        assert options[1]["label"] == "Innsbruck (11101) \u2013 < 1 km, 578 m"

        entry.options = {CONF_LATITUDE: 48.21, CONF_LONGITUDE: 16.37}
        options_home = _capture_station_options(lambda: flow._build_schema_with_defaults(entry))
        assert [o["value"] for o in options_home] == ["", "11035", "11101"]
        assert options_home[1]["label"] == "Wien (11035) \u2013 < 1 km, 200 m (+50 m)"

    async def test_async_steps_wire_station_options_in_all_three_flows(self):
        """Echte Step-Methoden (user, init, reconfigure) liefern sortierte Dropdown-Optionen."""
        from unittest.mock import patch

        async def _capture_async(coro):
            captured: list[list[dict]] = []

            def _capture_config(**kwargs):
                if kwargs.get("mode") == config_flow.SelectSelectorMode.DROPDOWN:
                    captured.append(kwargs["options"])
                return MagicMock()

            with patch.object(config_flow, "SelectSelectorConfig", side_effect=_capture_config):
                result = await coro
            assert result["type"] == "form"
            assert len(captured) == 1
            return captured[0]

        # 1. Ersteinrichtung (async_step_user)
        user_flow = _make_real_flow(stations=list(self._STATIONS))
        user_flow.hass.config.latitude = 48.21
        user_flow.hass.config.longitude = 16.37
        user_flow.hass.config.elevation = 150
        user_opts = await _capture_async(user_flow.async_step_user(None))
        assert [o["value"] for o in user_opts] == ["", "11035", "11101"]
        assert user_opts[1]["label"] == "Wien (11035) \u2013 < 1 km, 200 m (+50 m)"

        # 2. Optionen (async_step_init)
        opt_handler = GeoSphereOptionsFlowHandler()
        opt_handler._stations = list(self._STATIONS)
        opt_handler.hass.config.latitude = 48.21
        opt_handler.hass.config.longitude = 16.37
        opt_handler.hass.config.elevation = 150
        opt_handler.config_entry.title = "Innsbruck"
        opt_handler.config_entry.data = {CONF_LATITUDE: 47.26, CONF_LONGITUDE: 11.35}
        opt_handler.config_entry.options = {}
        opt_opts = await _capture_async(opt_handler.async_step_init(None))
        assert [o["value"] for o in opt_opts] == ["", "11101", "11035"]
        assert opt_opts[1]["label"] == "Innsbruck (11101) \u2013 < 1 km, 578 m"

        # 3. Rekonfiguration (async_step_reconfigure)
        reconf_flow = _make_real_flow(stations=list(self._STATIONS))
        reconf_flow.hass.config.latitude = 48.21
        reconf_flow.hass.config.longitude = 16.37
        reconf_flow.hass.config.elevation = 150
        entry = MagicMock()
        entry.title = "Innsbruck"
        entry.data = {CONF_LATITUDE: 47.26, CONF_LONGITUDE: 11.35}
        entry.options = {}
        reconf_flow._get_reconfigure_entry = MagicMock(return_value=entry)  # type: ignore[method-assign]
        reconf_opts = await _capture_async(reconf_flow.async_step_reconfigure(None))
        assert [o["value"] for o in reconf_opts] == ["", "11101", "11035"]
        assert reconf_opts[1]["label"] == "Innsbruck (11101) \u2013 < 1 km, 578 m"


class TestStationDescriptionTranslations:
    """`station_id` data_description ist in strings.json, en.json und de.json synchron."""

    def test_station_id_description_present_and_synced(self):
        import json
        from pathlib import Path

        base = Path(__file__).resolve().parent.parent / "custom_components" / "geosphere_austria_plus"
        strings = json.loads((base / "strings.json").read_text(encoding="utf-8"))
        en = json.loads((base / "translations" / "en.json").read_text(encoding="utf-8"))
        de = json.loads((base / "translations" / "de.json").read_text(encoding="utf-8"))

        assert strings == en
        for data in (strings, en, de):
            assert data["options"]["step"]["init"]["data_description"]["station_id"]
            assert data["config"]["step"]["user"]["data_description"]["station_id"]
            assert data["config"]["step"]["reconfigure"]["data_description"]["station_id"]
            assert set(data["options"]["step"]["init"]["data_description"]) == set(
                strings["options"]["step"]["init"]["data_description"]
            )
            assert set(data["config"]["step"]["user"]["data_description"]) == set(
                strings["config"]["step"]["user"]["data_description"]
            )
            assert set(data["config"]["step"]["reconfigure"]["data_description"]) == set(
                strings["config"]["step"]["reconfigure"]["data_description"]
            )

