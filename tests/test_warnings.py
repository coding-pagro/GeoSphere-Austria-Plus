"""Tests für GeoSphereWarningSensor und get_warnings() API-Parsing."""
from __future__ import annotations

import asyncio
import pytest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import aiohttp

from custom_components.geosphere_austria_plus.api import GeoSphereApi, GeoSphereApiError
from custom_components.geosphere_austria_plus.coordinator import GeoSphereWarningsCoordinator
from custom_components.geosphere_austria_plus.sensor import (
    GeoSphereCurrentWarningSensor,
    GeoSphereUpcomingWarningSensor,
    GeoSphereWarningSensor,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_coordinator(warnings: list | None = None):
    coord = MagicMock()
    coord.data = warnings
    coord.evaluation_time = datetime.now(timezone.utc).timestamp()
    return coord


def _make_sensor(warnings: list | None = None) -> GeoSphereWarningSensor:
    return GeoSphereWarningSensor(
        coordinator=_make_coordinator(warnings),
        entry_id="test_entry_id",
        location_name="WIEN HOHE WARTE",
    )


def _make_mock_response(json_data, *, status: int = 200):
    resp = AsyncMock()
    resp.status = status
    resp.json = AsyncMock(return_value=json_data)
    resp.raise_for_status = MagicMock()
    resp.__aenter__ = AsyncMock(return_value=resp)
    resp.__aexit__ = AsyncMock(return_value=False)
    return resp


_SAMPLE_WARNING = {
    "warnid": 4149,
    "warntypid": 1,        # Sturm
    "warnstufeid": 2,      # orange
    "text": "Orangene Sturmwarnung",
    "auswirkungen": "* Äste können brechen",
    "empfehlungen": "* Seien Sie vorsichtig",
    "meteotext": "Eine straffe Nordwestströmung sorgt für Windböen.",
    "rawinfo": {"start": "1679896800", "end": "1679932800"},
}

_SAMPLE_RESPONSE = {
    "type": "Feature",
    "properties": {
        "location": {"type": "Municipal", "properties": {"name": "Wien"}},
        "warnings": [{"type": "Warning", "properties": _SAMPLE_WARNING}],
    },
}

# Echte Antwort für Spital am Semmering vom 28.12.2026 (lang=en), ungekürzt.
_REAL_WARNINGS = [{"type": "Warning", "properties": {
    "warnid": 4908, "chgid": 3, "verlaufid": 1, "warntypid": 1,
    "begin": "28.12.2026 09:00", "end": "29.12.2026 10:00",
    "create": "2026-12-27 16:30:00+00",
    "text": "Yellow Storm Warning from Mon, 2026-12-28 to Tue, 2026-12-29",
    "auswirkungen": (
        "* Caution! Wind speeds exceeding 70 km/hr are anticipated. The major peril "
        "stems from falling branches and loosed objects."
    ),
    "empfehlungen": None, "meteotext": None, "updategrund": None, "warnstufeid": 1,
    "rawinfo": {"wtype": 1, "wlevel": 1, "start": "1798444800", "end": "1798534800"},
}}]

_EMPTY_RESPONSE = {
    "type": "Feature",
    "properties": {
        "location": {"type": "Municipal", "properties": {"name": "Wien"}},
        "warnings": [],
    },
}


# ---------------------------------------------------------------------------
# GeoSphereApi.get_warnings – Parsing
# ---------------------------------------------------------------------------

class TestGetWarnings:
    async def test_parses_warning_fields(self):
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(_SAMPLE_RESPONSE))
        api = GeoSphereApi(session)

        result = await api.get_warnings(48.21, 16.37)

        assert len(result) == 1
        w = result[0]
        assert w["id"] == 4149
        assert w["type_id"] == 1
        assert w["level"] == 2
        assert w["text"] == "Orangene Sturmwarnung"
        assert w["effects"] == "* Äste können brechen"
        assert w["recommendations"] == "* Seien Sie vorsichtig"
        assert w["reason"] == "Eine straffe Nordwestströmung sorgt für Windböen."
        assert w["begin"] == 1679896800
        assert w["end"] == 1679932800

    async def test_real_answer_reaches_the_sensor(self):
        """Bis v3.5.0b2 kam jede echte Warnung als Stufe 0 ohne Typ und Text an."""
        payload = {"properties": {"warnings": _REAL_WARNINGS}}
        session = MagicMock(get=MagicMock(return_value=_make_mock_response(payload)))
        warnings = await GeoSphereApi(session).get_warnings(47.63, 15.83, "en")
        assert "lang=en" in session.get.call_args.args[0]

        sensor = _make_sensor(warnings)
        sensor.coordinator.evaluation_time = 1798500000  # während der Warnung
        assert sensor.native_value == 1
        [attributes] = sensor.extra_state_attributes["warnings"]
        assert attributes["type"] == "Sturm"
        assert attributes["text"].startswith("Yellow Storm Warning")
        assert attributes["begin"] == "2026-12-28T08:00:00+00:00"
        assert attributes["end"] == "2026-12-29T09:00:00+00:00"
        assert "recommendations" not in attributes and "reason" not in attributes

        sensor.coordinator.evaluation_time = 1798534800  # beendet
        assert sensor.native_value == 0

    async def test_flat_warnings_like_in_the_api_description(self):
        payload = {"properties": {"warnings": [_SAMPLE_WARNING]}}
        session = MagicMock(get=MagicMock(return_value=_make_mock_response(payload)))
        [warning] = await GeoSphereApi(session).get_warnings(48.21, 16.37)
        assert (warning["type_id"], warning["level"]) == (1, 2)

    async def test_empty_warnings_list(self):
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(_EMPTY_RESPONSE))
        api = GeoSphereApi(session)

        result = await api.get_warnings(48.21, 16.37)
        assert result == []

    async def test_multiple_warnings(self):
        payload = {
            "type": "Feature",
            "properties": {
                "warnings": [
                    {**_SAMPLE_WARNING, "warnid": 1, "warnstufeid": 1},
                    {**_SAMPLE_WARNING, "warnid": 2, "warntypid": 5, "warnstufeid": 3},
                ]
            },
        }
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(payload))
        api = GeoSphereApi(session)

        result = await api.get_warnings(48.21, 16.37)
        assert len(result) == 2
        assert result[0]["level"] == 1
        assert result[1]["level"] == 3

    async def test_http_error_raises_api_error(self):
        resp = AsyncMock()
        resp.__aenter__ = AsyncMock(side_effect=aiohttp.ClientError("connection refused"))
        resp.__aexit__ = AsyncMock(return_value=False)
        session = MagicMock()
        session.get = MagicMock(return_value=resp)
        api = GeoSphereApi(session)

        with pytest.raises(GeoSphereApiError, match="Fehler beim Abrufen der Warnungen"):
            await api.get_warnings(48.21, 16.37)

    async def test_timeout_raises_api_error(self):
        resp = AsyncMock()
        resp.__aenter__ = AsyncMock(side_effect=asyncio.TimeoutError())
        resp.__aexit__ = AsyncMock(return_value=False)
        session = MagicMock()
        session.get = MagicMock(return_value=resp)

        with pytest.raises(GeoSphereApiError):
            await GeoSphereApi(session).get_warnings(48.21, 16.37)

    async def test_url_contains_lon_lat_and_lang(self):
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(_EMPTY_RESPONSE))
        api = GeoSphereApi(session)

        await api.get_warnings(48.21, 16.37, lang="de")

        url = session.get.call_args[0][0]
        assert "lat=48.21" in url
        assert "lon=16.37" in url
        assert "lang=de" in url

    async def test_missing_rawinfo_timestamps_are_none(self):
        payload = {
            "type": "Feature",
            "properties": {
                "warnings": [{
                    "warnid": 1, "warntypid": 2, "warnstufeid": 1,
                    "text": "Regen", "auswirkungen": "", "empfehlungen": "",
                    "rawinfo": {},  # keine start/end
                }]
            },
        }
        session = MagicMock()
        session.get = MagicMock(return_value=_make_mock_response(payload))
        api = GeoSphereApi(session)

        result = await api.get_warnings(48.21, 16.37)
        assert result[0]["begin"] is None
        assert result[0]["end"] is None


# ---------------------------------------------------------------------------
# GeoSphereWarningSensor – native_value
# ---------------------------------------------------------------------------

class TestWarningLanguage:
    """GeoSphere liefert die Texte auf Deutsch und Englisch (#152)."""

    @pytest.mark.parametrize(("language", "expected"), [
        ("de", "de"), ("de-CH", "de"), ("en", "en"), ("en-GB", "en"), ("it", "en"),
    ])
    async def test_follows_home_assistant(self, language, expected):
        hass = MagicMock()
        hass.config.language = language
        coordinator = GeoSphereWarningsCoordinator(hass, 48.2, 16.4)
        coordinator._api = MagicMock(get_warnings=AsyncMock(return_value=[]))
        await coordinator.async_refresh()
        coordinator._api.get_warnings.assert_awaited_once_with(48.2, 16.4, expected)

        # Die Sprache lässt sich im Betrieb umstellen.
        hass.config.language = "en" if expected == "de" else "de"
        await coordinator.async_refresh()
        assert coordinator._api.get_warnings.await_args.args[2] == hass.config.language


class TestWarningSensorNativeValue:
    def test_returns_0_when_no_data(self):
        sensor = _make_sensor(warnings=None)
        assert sensor.native_value == 0

    def test_returns_0_when_empty_list(self):
        sensor = _make_sensor(warnings=[])
        assert sensor.native_value == 0

    def test_returns_max_level_of_single_warning(self):
        sensor = _make_sensor(warnings=[{"type_id": 1, "level": 2, "text": "", "effects": "", "recommendations": "", "begin": None, "end": None}])
        assert sensor.native_value == 2

    def test_returns_max_level_of_multiple_warnings(self):
        sensor = _make_sensor(warnings=[
            {"type_id": 1, "level": 1, "text": "", "effects": "", "recommendations": "", "begin": None, "end": None},
            {"type_id": 5, "level": 3, "text": "", "effects": "", "recommendations": "", "begin": None, "end": None},
            {"type_id": 2, "level": 2, "text": "", "effects": "", "recommendations": "", "begin": None, "end": None},
        ])
        assert sensor.native_value == 3

    def test_level_1_yellow(self):
        sensor = _make_sensor(warnings=[{"type_id": 1, "level": 1, "text": "", "effects": "", "recommendations": "", "begin": None, "end": None}])
        assert sensor.native_value == 1

    def test_level_3_red(self):
        sensor = _make_sensor(warnings=[{"type_id": 1, "level": 3, "text": "", "effects": "", "recommendations": "", "begin": None, "end": None}])
        assert sensor.native_value == 3


# ---------------------------------------------------------------------------
# GeoSphereWarningSensor – icon
# ---------------------------------------------------------------------------

class TestWarningSensorIconTranslations:
    """Icons werden via icons.json statt @property bereitgestellt (Gold-Regel)."""

    @staticmethod
    def _icons() -> dict:
        import json
        from pathlib import Path
        path = Path(__file__).parent.parent / "custom_components" / "geosphere_austria_plus" / "icons.json"
        return json.loads(path.read_text(encoding="utf-8"))["entity"]["sensor"]["warning_level"]

    def test_icon_outline_when_no_warnings(self):
        assert self._icons()["state"]["0"] == "mdi:alert-outline"

    def test_icon_alert_for_level_1(self):
        assert self._icons()["state"]["1"] == "mdi:alert"

    def test_icon_alert_circle_for_level_2(self):
        assert self._icons()["state"]["2"] == "mdi:alert-circle"

    def test_icon_alert_circle_for_level_3(self):
        assert self._icons()["state"]["3"] == "mdi:alert-circle"


# ---------------------------------------------------------------------------
# GeoSphereWarningSensor – extra_state_attributes
# ---------------------------------------------------------------------------

# Laufende Warnung: begonnen vor einer Stunde, endet in sechs Stunden.
_NOW_TS = int(datetime.now(timezone.utc).timestamp())
_BEGIN_TS = _NOW_TS - 3600
_END_TS = _NOW_TS + 6 * 3600


def _warning(type_id=1, level=2, begin=_BEGIN_TS, end=_END_TS,
             text="Sturmwarnung", effects="Äste", recommendations="Vorsicht",
             reason="Nordwestströmung"):
    return {
        "type_id": type_id, "level": level,
        "begin": begin, "end": end,
        "text": text, "effects": effects, "recommendations": recommendations,
        "reason": reason,
    }


class TestWarningSensorAttributes:
    def test_empty_warnings_list_in_attributes(self):
        sensor = _make_sensor(warnings=[])
        assert sensor.extra_state_attributes == {"warnings": []}

    def test_none_data_gives_empty_list(self):
        sensor = _make_sensor(warnings=None)
        assert sensor.extra_state_attributes == {"warnings": []}

    def test_type_name_resolved(self):
        sensor = _make_sensor(warnings=[_warning(type_id=1)])
        attrs = sensor.extra_state_attributes["warnings"][0]
        assert attrs["type"] == "Sturm"

    def test_black_ice_type_is_spelled_glatteis(self):
        """Warntyp 4 hieß bis 3.3.0b4 „Glatteeis“ (#109)."""
        sensor = _make_sensor(warnings=[_warning(type_id=4)])
        attrs = sensor.extra_state_attributes["warnings"][0]
        assert attrs["type"] == "Glatteis"

    def test_unknown_type_id_falls_back_to_string(self):
        sensor = _make_sensor(warnings=[_warning(type_id=99)])
        attrs = sensor.extra_state_attributes["warnings"][0]
        assert attrs["type"] == "99"

    def test_all_warning_types_known(self):
        from custom_components.geosphere_austria_plus.const import WARNING_TYPES
        for type_id in range(1, 8):
            sensor = _make_sensor(warnings=[_warning(type_id=type_id)])
            attrs = sensor.extra_state_attributes["warnings"][0]
            assert attrs["type"] == WARNING_TYPES[type_id]

    def test_begin_end_converted_to_iso(self):
        sensor = _make_sensor(warnings=[_warning(begin=_BEGIN_TS, end=_END_TS)])
        attrs = sensor.extra_state_attributes["warnings"][0]
        expected_begin = datetime.fromtimestamp(_BEGIN_TS, tz=timezone.utc).isoformat()
        expected_end = datetime.fromtimestamp(_END_TS, tz=timezone.utc).isoformat()
        assert attrs["begin"] == expected_begin
        assert attrs["end"] == expected_end

    def test_none_timestamps_omitted(self):
        sensor = _make_sensor(warnings=[_warning(begin=None, end=None)])
        attrs = sensor.extra_state_attributes["warnings"][0]
        assert "begin" not in attrs
        assert "end" not in attrs

    TEXTS = ("text", "effects", "recommendations", "reason")

    def test_texts(self):
        sensor = _make_sensor(warnings=[_warning(**{key: f"<{key}>" for key in self.TEXTS})])
        attrs = sensor.extra_state_attributes["warnings"][0]
        assert {key: attrs[key] for key in self.TEXTS} == {k: f"<{k}>" for k in self.TEXTS}

    @pytest.mark.parametrize("empty", [None, ""])
    def test_empty_texts_omitted(self, empty):
        sensor = _make_sensor(warnings=[_warning(**dict.fromkeys(self.TEXTS, empty))])
        attrs = sensor.extra_state_attributes["warnings"][0]
        assert not set(self.TEXTS) & set(attrs)

    def test_level_present_in_attributes(self):
        sensor = _make_sensor(warnings=[_warning(level=3)])
        attrs = sensor.extra_state_attributes["warnings"][0]
        assert attrs["level"] == 3

    def test_multiple_warnings_all_in_attributes(self):
        sensor = _make_sensor(warnings=[_warning(type_id=1), _warning(type_id=5)])
        result = sensor.extra_state_attributes["warnings"]
        assert len(result) == 2
        assert result[0]["type"] == "Sturm"
        assert result[1]["type"] == "Gewitter"


# ---------------------------------------------------------------------------
# GeoSphereWarningSensor – Metadaten
# ---------------------------------------------------------------------------

class TestWarningSensorMetadata:
    def test_unique_id(self):
        sensor = _make_sensor()
        assert sensor._attr_unique_id == "geosphere_plus_test_entry_id_warning_level"

    def test_translation_key(self):
        sensor = _make_sensor()
        assert sensor._attr_translation_key == "warning_level"

    def test_device_info_identifiers(self):
        sensor = _make_sensor()
        assert sensor._attr_device_info["identifiers"] == {("geosphere_austria_plus", "test_entry_id")}

    def test_device_info_name(self):
        sensor = _make_sensor()
        assert sensor._attr_device_info["name"] == "WIEN HOHE WARTE"


# ---------------------------------------------------------------------------
# GeoSphereWarningSensor – abgelaufene Warnungen (#74)
# ---------------------------------------------------------------------------

class TestUnrecordedAttributes:
    """Die Warntexte stehen am Zustand, aber nicht in der Datenbank (#162)."""

    def test_warnings(self):
        for cls in GeoSphereWarningSensor, *GeoSphereWarningSensor.__subclasses__():
            assert cls._unrecorded_attributes == {"warnings"}
        assert len(GeoSphereWarningSensor.__subclasses__()) == 2
        assert set(_make_sensor([]).extra_state_attributes) == {"warnings"}


class TestWarningSensorExpiredWarnings:
    """Liefert der Coordinator bei einem Ausfall den Cache weiter, dürfen
    Warnungen, deren Ende erreicht ist, nicht mehr zählen."""

    def test_expired_warning_not_counted(self):
        sensor = _make_sensor(warnings=[_warning(level=3, end=_NOW_TS - 60)])
        assert sensor.native_value == 0

    def test_expired_warning_not_in_attributes(self):
        sensor = _make_sensor(warnings=[_warning(level=3, end=_NOW_TS - 60)])
        assert sensor.extra_state_attributes == {"warnings": []}

    def test_only_active_warnings_drive_level(self):
        sensor = _make_sensor(warnings=[
            _warning(type_id=1, level=3, end=_NOW_TS - 60),
            _warning(type_id=2, level=1),
        ])
        assert sensor.native_value == 1
        attrs = sensor.extra_state_attributes["warnings"]
        assert [w["level"] for w in attrs] == [1]

    def test_upcoming_warning_counted(self):
        """Kommende Warnungen (Beginn in der Zukunft) bleiben wie bisher aktiv."""
        sensor = _make_sensor(warnings=[_warning(level=2, begin=_NOW_TS + 3600, end=_END_TS)])
        assert sensor.native_value == 2

    def test_warning_without_end_counted(self):
        sensor = _make_sensor(warnings=[_warning(level=2, end=None)])
        assert sensor.native_value == 2

    def test_warning_expires_while_cache_is_served(self):
        """Gleiche Daten, später abgefragt: Nach Ablauf zählt die Warnung nicht mehr."""
        sensor = _make_sensor(warnings=[_warning(level=2, end=_NOW_TS + 60)])
        sensor.coordinator.evaluation_time = _NOW_TS
        assert sensor.native_value == 2
        sensor.coordinator.evaluation_time = _NOW_TS + 300
        assert sensor.native_value == 0


# ---------------------------------------------------------------------------
# Laufende und angekündigte Warnungen (#138)
# ---------------------------------------------------------------------------

class TestCurrentAndUpcomingWarnings:
    """Jede gültige Warnung zählt bei genau einem der beiden Sensoren."""

    @staticmethod
    def _sensors(*warnings):
        coordinator = _make_coordinator(list(warnings))
        coordinator.evaluation_time = float(_NOW_TS)
        return [
            cls(coordinator, "test_entry_id", "WIEN HOHE WARTE")
            for cls in (
                GeoSphereWarningSensor,
                GeoSphereCurrentWarningSensor,
                GeoSphereUpcomingWarningSensor,
            )
        ]

    @pytest.mark.parametrize(("begin", "end", "current", "upcoming"), [
        (_NOW_TS - 60, _NOW_TS + 60, 2, 0),
        (_NOW_TS + 60, _NOW_TS + 120, 0, 2),
        (_NOW_TS, _NOW_TS + 60, 2, 0),           # beginnt genau jetzt
        (_NOW_TS - 60, _NOW_TS, 0, 0),           # endet genau jetzt
        (_NOW_TS - 120, _NOW_TS - 60, 0, 0),
        (None, _NOW_TS + 60, 2, 0),              # ohne Beginn
        (_NOW_TS - 60, None, 2, 0),              # ohne Ende
        (_NOW_TS + 60, None, 0, 2),
        (None, None, 2, 0),
        (_NOW_TS + 60, _NOW_TS - 60, 0, 0),      # ungültig
    ])
    def test_single_warning(self, begin, end, current, upcoming):
        sensors = self._sensors(_warning(level=2, begin=begin, end=end))
        assert [s.native_value for s in sensors] == [max(current, upcoming), current, upcoming]
        assert [len(s.extra_state_attributes["warnings"]) for s in sensors] == [
            int(level > 0) for level in (max(current, upcoming), current, upcoming)
        ]

    def test_attributes_are_split_and_keep_their_format(self):
        running = _warning(type_id=1, level=1)
        announced = _warning(type_id=2, level=3, begin=_NOW_TS + 3600)
        everything, current, upcoming = self._sensors(announced, running)
        assert [s.native_value for s in (everything, current, upcoming)] == [3, 1, 3]
        all_entries = everything.extra_state_attributes["warnings"]
        assert upcoming.extra_state_attributes == {"warnings": all_entries[:1]}
        assert current.extra_state_attributes == {"warnings": all_entries[1:]}

    def test_no_data(self):
        coordinator = _make_coordinator(None)
        for cls in (GeoSphereCurrentWarningSensor, GeoSphereUpcomingWarningSensor):
            sensor = cls(coordinator, "test_entry_id", "WIEN HOHE WARTE")
            assert sensor.native_value == 0
            assert sensor.extra_state_attributes == {"warnings": []}

    def test_metadata(self):
        sensors = self._sensors()
        keys = ["warning_level", "current_warning_level", "upcoming_warning_level"]
        assert [s._attr_translation_key for s in sensors] == keys
        assert [s._attr_unique_id for s in sensors] == [
            f"geosphere_plus_test_entry_id_{key}" for key in keys
        ]
        assert all(s._attr_device_info == sensors[0]._attr_device_info for s in sensors)


class TestUnreadableWarnings:
    """Meldet GeoSphere eine Warnung, darf Plus nie „Keine Warnung“ zeigen."""

    PAST = {"start": "1", "end": "2"}
    CURRENT = {"start": "1", "end": "4000000000"}
    UPCOMING = {"start": "3000000000", "end": "4000000000"}

    @staticmethod
    def _warning(level=3, times=CURRENT, **fields):
        fields = {**_SAMPLE_WARNING, "warnstufeid": level, "rawinfo": times, **fields}
        return {"type": "Warning", "properties": fields}

    @staticmethod
    async def _refresh(coordinator, *warnings):
        payload = {"properties": {"warnings": list(warnings)}}
        session = MagicMock(get=MagicMock(return_value=_make_mock_response(payload)))
        coordinator._api._session = session
        await coordinator.async_refresh()
        assert coordinator.last_update_success is True

    @staticmethod
    def _states(coordinator):
        """Warnstufe, aktuell, angekündigt; die Attribute müssen lesbar bleiben."""
        sensors = [cls(coordinator, "e", "Wien") for cls in (
            GeoSphereWarningSensor, GeoSphereCurrentWarningSensor, GeoSphereUpcomingWarningSensor,
        )]
        assert all(None not in [w["level"] for w in s.extra_state_attributes["warnings"]]
                   for s in sensors)
        return [s.native_value for s in sensors]

    @pytest.fixture
    def coordinator(self):
        return GeoSphereWarningsCoordinator(MagicMock(), 48.2, 16.4)

    BROKEN = [
        None, "x", {}, {"type": "Warning", "data": _SAMPLE_WARNING}, {"properties": None},
        *({"properties": {"warnstufeid": level}}
          for level in (None, "", False, True, 0, -1, 0.9, 1.9, "gelb", float("inf"))),
        *({"properties": {"warnstufeid": 3, "rawinfo": times}}
          for times in ({"end": 1000000000000}, {"start": 10**30}, {"start": "morgen"})),
    ]

    @pytest.mark.parametrize("broken", BROKEN)
    async def test_unknown_instead_of_all_clear(self, coordinator, broken):
        await self._refresh(coordinator)
        assert self._states(coordinator) == [0, 0, 0]
        await self._refresh(coordinator, broken)
        assert self._states(coordinator) == [None, None, None]
        await self._refresh(coordinator)
        assert self._states(coordinator) == [0, 0, 0]

    @pytest.mark.parametrize(("times", "expected"), [
        (PAST, [None, None, None]), (CURRENT, [3, 3, None]), (UPCOMING, [3, None, 3]),
    ])
    async def test_readable_warnings_survive(self, coordinator, times, expected):
        await self._refresh(coordinator, {}, self._warning(3, times))
        assert self._states(coordinator) == expected

    async def test_stays_unknown_when_the_readable_warning_ends(self, coordinator):
        """Auch ohne neuen Abruf und während eines Ausfalls."""
        await self._refresh(coordinator, {}, self._warning())
        coordinator._api.get_warnings = AsyncMock(side_effect=GeoSphereApiError("503"))
        await coordinator.async_refresh()
        assert self._states(coordinator) == [3, 3, None]
        coordinator._evaluation_time = 4000000000
        assert self._states(coordinator) == [None, None, None]

    async def test_logged_once(self, coordinator, caplog):
        for warnings in ([{}], [{}], [], [{}]):
            await self._refresh(coordinator, *warnings)
        logged = [r.levelname for r in caplog.records if "nicht lesbar" in r.message]
        assert logged == ["WARNING", "WARNING"]

    async def test_missing_times_keep_the_warning(self, coordinator):
        await self._refresh(coordinator, self._warning(times=None))
        assert self._states(coordinator) == [3, 3, 0]

    @pytest.mark.parametrize("type_id", [[], {}, None, "neu", 99])
    async def test_unknown_type_keeps_the_level(self, coordinator, type_id):
        await self._refresh(coordinator, self._warning(warntypid=type_id))
        assert self._states(coordinator) == [3, 3, 0]

    async def test_higher_level_than_documented(self, coordinator):
        await self._refresh(coordinator, self._warning("4"))
        assert self._states(coordinator) == [4, 4, 0]
