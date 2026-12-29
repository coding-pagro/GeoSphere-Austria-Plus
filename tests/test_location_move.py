"""Kennung (unique_id) beim Verschieben eines Eintrags (#162)."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.geosphere_austria_plus import _async_update_listener, config_flow
from custom_components.geosphere_austria_plus.api import GeoSphereApi, GeoSphereOutOfDomainError
from custom_components.geosphere_austria_plus.config_flow import (
    GeoSphereAustriaPlusConfigFlow,
    GeoSphereOptionsFlowHandler,
)

X, Y, Z = (48.1, 16.1), (48.2, 16.2), (48.3, 16.3)


def _id(place):
    return f"{place[0]}_{place[1]}"


def _input(place, **extra):
    return {
        "name": "Ort", "lat": place[0], "lon": place[1], "station_id": "",
        "forecast_models": [], **extra,
    }


class _Entries:
    """Einträge wie in Home Assistant: async_update_entry ändert sie wirklich."""

    def __init__(self, *entries):
        self.entries = list(entries)
        self.updates = []
        self.async_schedule_reload = MagicMock()

    def async_entries(self, _domain):
        return list(self.entries)

    def async_update_entry(self, entry, **changes):
        self.updates.append(changes)
        for key, value in changes.items():
            setattr(entry, key, value)
        return True


def _entry(entry_id, place, unique_id=None, options=None):
    return SimpleNamespace(
        entry_id=entry_id, title="Ort", unique_id=unique_id or _id(place),
        data=_input(place), options=options or {}, update_listeners=[_async_update_listener],
    )


def _prepare(flow, entries):
    flow.hass = MagicMock()
    flow.hass.config_entries = entries
    flow._stations = []
    flow.async_show_form = lambda **kwargs: {"type": "form", **kwargs}
    flow.async_abort = lambda reason: {"type": "abort", "reason": reason}
    flow.async_create_entry = lambda title, data: {"type": "create_entry", "data": data}
    return flow


def _options(entries, entry, place, **extra):
    flow = _prepare(GeoSphereOptionsFlowHandler(), entries)
    flow.config_entry = entry
    flow._build_schema = lambda **kwargs: kwargs
    return flow.async_step_init(_input(place, **extra))


def _reconfigure(entries, entry, place, **extra):
    flow = _prepare(GeoSphereAustriaPlusConfigFlow(), entries)
    flow.async_set_unique_id = AsyncMock()
    flow._get_reconfigure_entry = lambda: entry
    flow._schema_from_defaults = lambda **kwargs: kwargs
    return flow.async_step_reconfigure(_input(place, **extra))


def _setup(entries, place):
    flow = _prepare(GeoSphereAustriaPlusConfigFlow(), entries)
    flow.async_set_unique_id = AsyncMock()
    flow._abort_if_unique_id_configured = MagicMock()
    return flow.async_step_user(_input(place))


@pytest.fixture(autouse=True)
def inca(monkeypatch):
    fetch = AsyncMock(return_value={"has_rr": False})
    monkeypatch.setattr(GeoSphereApi, "get_precipitation_today_location", fetch)
    return fetch


MOVES = pytest.mark.parametrize("move", [_options, _reconfigure])


class TestMove:
    async def test_options_update_everything_at_once(self):
        """Zwei Aufrufe lüden den Eintrag zweimal neu."""
        a = _entry("a", X)
        entries = _Entries(a)
        result = await _options(entries, a, Y, name="Neu")
        assert result["type"] == "create_entry"
        assert entries.updates == [
            {"title": "Neu", "unique_id": _id(Y), "options": result["data"]}
        ]
        assert (await _setup(entries, X))["type"] == "create_entry"
        assert await _setup(entries, Y) == {"type": "abort", "reason": "already_configured"}

    async def test_reconfigure_to_a_free_place(self):
        a = _entry("a", X)
        await _reconfigure(_Entries(a), a, Y)
        assert a.unique_id == _id(Y)

    async def test_options_to_a_taken_place_keep_the_input(self, inca):
        a = _entry("a", X)
        entries = _Entries(a, _entry("b", Y))
        result = await _options(
            entries, a, Y, enable_precipitation_location=True, enable_location_current=True
        )
        assert result["type"] == "form"
        assert result["errors"] == {"base": "already_configured"}
        shown = result["data_schema"]
        assert (shown["lat"], shown["lon"]) == Y
        assert shown["enable_precipitation_location"] is shown["enable_location_current"] is True
        assert entries.updates == []
        inca.assert_not_awaited()

    async def test_reconfigure_to_a_place_taken_by_its_options(self, inca):
        """Der andere Eintrag trägt noch die Kennung seines alten Orts."""
        a, b = _entry("a", X), _entry("b", Z, options=_input(Y))
        entries = _Entries(a, b)
        assert await _reconfigure(entries, a, Y) == {
            "type": "abort", "reason": "reconfigure_unique_id_mismatch",
        }
        assert entries.updates == []
        inca.assert_not_awaited()

    @MOVES
    async def test_outside_inca_switches_both_off(self, move, inca):
        inca.side_effect = GeoSphereOutOfDomainError("outside")
        a = _entry("a", X)
        result = await move(
            _Entries(a), a, Y, enable_precipitation_location=True, enable_location_current=True
        )
        assert result["errors"] == {"base": "inca_out_of_domain"}
        shown = result["data_schema"]
        assert shown["enable_precipitation_location"] is shown["enable_location_current"] is False


class TestEarlierMoves:
    """Bis v3.4 behielt ein über die Optionen verschobener Eintrag seine alte Kennung."""

    @MOVES
    async def test_saving_corrects_the_id(self, move):
        a = _entry("a", X, options=_input(Y))
        entries = _Entries(a)
        await move(entries, a, Y)
        assert a.unique_id == _id(Y)
        assert (await _setup(entries, X))["type"] == "create_entry"

    async def test_both_places_are_taken_until_then(self):
        a, b = _entry("a", X, options=_input(Y)), _entry("b", Z)
        entries = _Entries(a, b)
        for place in (X, Y):
            assert (await _options(entries, b, place))["errors"] == {"base": "already_configured"}
            assert (await _setup(entries, place))["reason"] == "already_configured"
        await _options(entries, a, Y)
        assert (await _options(entries, b, X))["type"] == "create_entry"

    @MOVES
    async def test_two_entries_at_one_place_stay_editable(self, move):
        a, b = _entry("a", X, options=_input(Y)), _entry("b", Y)
        entries = _Entries(a, b)
        await move(entries, a, Y, name="Neu")
        assert (a.title, a.unique_id) == ("Neu", _id(X))
        entries.entries.remove(b)
        await move(entries, a, Y)
        assert a.unique_id == _id(Y)

    @MOVES
    async def test_swapped_places(self, move):
        a, b = _entry("a", X, options=_input(Y)), _entry("b", Y, options=_input(X))
        entries = _Entries(a, b)
        await move(entries, a, Y)
        await move(entries, b, X)
        assert (a.unique_id, b.unique_id) == (_id(X), _id(Y))
        await move(entries, a, Z)
        await move(entries, b, X)
        assert (a.unique_id, b.unique_id) == (_id(Z), _id(X))

    async def test_entry_without_coordinates_counts_by_its_id_only(self):
        old = SimpleNamespace(entry_id="old", unique_id=_id(X), data={}, options={})
        entries = _Entries(old)
        assert (await _setup(entries, X))["reason"] == "already_configured"
        assert (await _setup(entries, Y))["type"] == "create_entry"


@pytest.mark.parametrize("first", [_options, _reconfigure, None])
async def test_overlapping_flows_save_only_once(first, inca):
    """Ein anderer Eintrag belegt den Ort, während dieser Flow auf INCA wartet."""
    started, release = asyncio.Event(), asyncio.Event()

    async def _slow(*_args):
        if not started.is_set():
            started.set()
            await release.wait()

    inca.side_effect = _slow
    a, b = _entry("a", X), _entry("b", Z)
    entries = _Entries(a, b)
    waiting = asyncio.create_task(
        _setup(entries, Y) if first is None else first(entries, a, Y)
    )
    await started.wait()
    assert (await _options(entries, b, Y))["type"] == "create_entry"
    release.set()
    result = await waiting
    assert result["type"] in ("form", "abort")
    assert result.get("reason") != "reconfigure_successful"
    assert (a.unique_id, b.unique_id) == (_id(X), _id(Y))
    assert len(entries.updates) == 1


def test_id_format_is_unchanged():
    assert config_flow._location_unique_id(48.2081743, 16.3738189) == "48.20817_16.37382"
    assert config_flow._location_unique_id(48.2, -0.000001) == "48.2_0.0"
