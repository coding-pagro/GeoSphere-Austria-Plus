"""Gespeicherte Vorhersagestunden (#156)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.core import CoreState

from custom_components.geosphere_austria_plus import coordinator as coordinator_module
from custom_components.geosphere_austria_plus.api import GeoSphereApiError
from custom_components.geosphere_austria_plus.const import FORECAST_MAX_CACHE_AGE
from custom_components.geosphere_austria_plus.coordinator import (
    GeoSphereForecastCoordinator,
    UpdateFailed,
)
from custom_components.geosphere_austria_plus.daily_forecast import summarize_days
from custom_components.geosphere_austria_plus.forecast_history import (
    ForecastHistory,
    Store,
    async_remove_history,
    merge_hours,
)

NWP, ENSEMBLE, NOWCAST = "nwp-v2-1h-1km", "ensemble-v2-1h-1km", "nowcast-v1-15min-1km"
KEY = "geosphere_austria_plus.e1.forecast_hours"
HOUR = timedelta(hours=1)
# 15. Juni 2026, Mitternacht Ortszeit
MIDNIGHT = datetime(2026, 6, 14, 22, tzinfo=timezone.utc)
NEXT_MIDNIGHT = MIDNIGHT + 24 * HOUR


def _run(first, count=60, t2m=10.0):
    """Einträge eines Modelllaufs ab der Stunde first nach Mitternacht."""
    return [
        {"datetime": (MIDNIGHT + (first + i) * HOUR).isoformat(), "t2m": t2m, "rain_acc": 0.5}
        for i in range(count)
    ]


def _history(models=(NWP, ENSEMBLE), lat=48.2, lon=16.37):
    return ForecastHistory(MagicMock(), "e1", lat, lon, list(models))


async def _loaded(**kwargs):
    history = _history(**kwargs)
    await history.async_load()
    return history


def _file():
    """Inhalt der Datei, wie sie auf der Platte steht; None ohne Datei."""
    import json

    raw = Store.files.get(KEY)
    return None if raw is None else json.loads(raw)


class TestMergeHours:
    def test_newer_run_replaces_the_older_one_from_its_start(self):
        old, new = _run(0, 6, 1.0), _run(3, 6, 2.0)
        assert merge_hours(old, new, MIDNIGHT) == old[:3] + new

    def test_values_are_not_shifted_again(self):
        """Niederschlag, Böe und Symbol sind schon vorgezogen (api.py)."""
        old, new = _run(0, 3), _run(3, 3)
        for i, entry in enumerate(old + new):
            entry.update(rain_acc=float(i), wind_gust_speed=float(i), sy=i)
        merged = merge_hours(merge_hours([], old, MIDNIGHT), new, MIDNIGHT)
        assert merged == merge_hours(merged, new, MIDNIGHT) == old + new

    def test_hours_before_midnight_are_dropped_in_both_series(self):
        assert merge_hours(_run(-5, 6), _run(-2, 4), MIDNIGHT) == _run(0, 2)
        assert merge_hours(_run(-5, 7), _run(2, 4), MIDNIGHT) == _run(0, 6)

    def test_unordered_and_broken_entries(self):
        new = _run(3, 3)
        broken = [{}, {"datetime": None}, {"datetime": "x"}, {"datetime": "2026-06-15T01:00"}]
        merged = merge_hours([*broken, *_run(0, 6)], [*broken, *new[::-1]], MIDNIGHT)
        assert merged == _run(0, 3) + new[::-1]

    @pytest.mark.parametrize("fresh", [[], [{"datetime": "x"}], _run(-5, 5)])
    def test_no_usable_fresh_hour(self, fresh):
        assert merge_hours(_run(0, 3), fresh, MIDNIGHT) == []


class TestPersistence:
    async def test_day_stays_complete_after_a_restart(self):
        """Der Höchstwert vom Mittag steht abends nur noch in der Datei."""
        morning = _run(1, t2m=12.0)
        morning[12]["t2m"] = 25.0  # 13 Uhr
        first = await _loaded()
        await first.async_merge(NWP, _run(0, t2m=12.0), MIDNIGHT)
        await first.async_merge(NWP, morning, MIDNIGHT)

        restarted = await _loaded()
        merged = await restarted.async_merge(NWP, _run(18, t2m=20.0), MIDNIGHT)

        assert merged[0]["datetime"] == MIDNIGHT.isoformat()
        now = MIDNIGHT + 20 * HOUR
        today = summarize_days(merged, now, 16.37, symbols=True)[0]
        assert (today.temperature_max, today.temperature_min) == (25.0, 12.0)
        assert today.precipitation == 12.0

    async def test_first_hours_come_from_the_last_run_before_an_outage(self):
        """Über Mitternacht nicht erreichbar: Die ganze Reihe war gespeichert."""
        await (await _loaded()).async_merge(NWP, _run(15, t2m=1.0), MIDNIGHT)
        merged = await (await _loaded()).async_merge(NWP, _run(30, t2m=2.0), NEXT_MIDNIGHT)
        assert [e["t2m"] for e in merged[:7]] == [1.0] * 6 + [2.0]
        assert merged[0]["datetime"] == NEXT_MIDNIGHT.isoformat()

    async def test_day_change_drops_the_old_day_for_all_models(self):
        history = await _loaded()
        await history.async_merge(ENSEMBLE, _run(0, 26), MIDNIGHT)
        await history.async_merge(NWP, _run(0, 40), MIDNIGHT)
        await history.async_merge(NWP, _run(25, 40), NEXT_MIDNIGHT)
        models = _file()["models"]
        assert len(models[ENSEMBLE]) == 2
        assert {rows[0]["datetime"] for rows in models.values()} == {NEXT_MIDNIGHT.isoformat()}

    async def test_model_without_remaining_hours_disappears(self):
        history = await _loaded()
        await history.async_merge(ENSEMBLE, _run(0, 10), MIDNIGHT)
        await history.async_merge(NWP, _run(20, 40), NEXT_MIDNIGHT)
        assert list(_file()["models"]) == [NWP]

    async def test_other_location_drops_everything_at_once(self):
        """Standort A → B ohne gelungenen Abruf → A bringt nichts zurück."""
        await (await _loaded()).async_merge(NWP, _run(0), MIDNIGHT)
        await _loaded(lat=47.1)
        assert _file() is None
        again = await _loaded()
        assert await again.async_merge(NWP, _run(5), MIDNIGHT) == _run(5)

    async def test_deselected_models_are_dropped_at_once(self):
        history = await _loaded()
        await history.async_merge(NWP, _run(0), MIDNIGHT)
        await history.async_merge(ENSEMBLE, _run(0), MIDNIGHT)
        await _loaded(models=[ENSEMBLE])
        assert list(_file()["models"]) == [ENSEMBLE]
        await _loaded(models=[])
        assert _file() is None

    async def test_loading_usable_data_writes_nothing(self):
        await (await _loaded()).async_merge(NWP, _run(0), MIDNIGHT)
        with patch.object(Store, "async_save", AsyncMock()) as save:
            await _loaded()
        save.assert_not_called()

    async def test_nothing_usable_changes_nothing(self):
        history = await _loaded()
        await history.async_merge(NWP, _run(0), MIDNIGHT)
        before = _file()
        assert await history.async_merge(NWP, [], MIDNIGHT) == []
        assert _file() == before
        assert len(await history.async_merge(NWP, _run(5), MIDNIGHT)) == 65

    async def test_remove_deletes_the_file(self):
        await (await _loaded()).async_merge(NWP, _run(0), MIDNIGHT)
        await async_remove_history(MagicMock(), "e1")
        assert _file() is None

    @pytest.mark.parametrize("content", [
        [], "x", {}, {"lat": 48.2, "lon": 16.37},
        {"lat": 48.2, "lon": 16.37, "models": [1]},
        {"lat": 48.2, "lon": 16.37, "models": {NWP: "x", ENSEMBLE: None}},
        {"lat": 48.2, "lon": 16.37, "models": {NWP: ["x", None, {"t2m": 1.0}]}},
    ])
    async def test_unexpected_content(self, content):
        import json

        Store.files[KEY] = json.dumps(content)
        history = await _loaded()
        assert await history.async_merge(NWP, _run(3), MIDNIGHT) == _run(3)

    @pytest.mark.parametrize("value", ["kaputt", True, [1.0], {"a": 1}])
    async def test_hours_with_damaged_values_are_dropped(self, value):
        """Sonst scheiterte die Berechnung der Tageswerte."""
        import json

        hours = _run(0, 3)
        hours[1]["rain_acc"] = value
        hours[2]["snow_acc"] = None
        Store.files[KEY] = json.dumps({"lat": 48.2, "lon": 16.37, "models": {NWP: hours}})
        history = await _loaded()
        assert _file()["models"][NWP] == [hours[0], hours[2]]
        merged = await history.async_merge(NWP, _run(3), MIDNIGHT)
        assert merged == [hours[0], hours[2], *_run(3)]
        assert summarize_days(merged, MIDNIGHT, 16.37, symbols=True)[0].precipitation == 11.5

    async def test_load_error_keeps_the_file_untouched(self, caplog):
        """Etwa eine höhere Speicherversion nach einem Downgrade."""
        Store.files[KEY] = '"neuere Version"'
        with patch.object(Store, "async_load", AsyncMock(side_effect=RuntimeError("Version 2"))):
            history = await _loaded()
        assert "Version 2" in caplog.text
        assert await history.async_merge(NWP, _run(0), MIDNIGHT) == _run(0)
        # Im Speicher geht es trotzdem weiter
        assert len(await history.async_merge(NWP, _run(5), MIDNIGHT)) == 65
        assert Store.files[KEY] == '"neuere Version"'

    async def test_write_error_does_not_break_the_forecast(self, caplog):
        history = await _loaded()
        with patch.object(Store, "async_save", AsyncMock(side_effect=OSError("voll"))):
            assert await history.async_merge(NWP, _run(0), MIDNIGHT) == _run(0)
        assert "voll" in caplog.text


class _SlowDisk:
    """Schreiben hängt, bis release gesetzt ist; ein Abbruch hält es nicht auf."""

    def __init__(self):
        self.release = asyncio.Event()
        self.started = asyncio.Event()
        self.written = []

    async def save(self, data):
        self.started.set()
        await self.release.wait()
        self.written.append({name: len(rows) for name, rows in data["models"].items()})


class TestWriting:
    async def test_two_models_at_the_same_time(self):
        """Der zweite Schreibvorgang wartet und enthält beide Modelle."""
        history, disk = await _loaded(), _SlowDisk()
        with patch.object(Store, "async_save", AsyncMock(side_effect=disk.save)):
            merges = [
                asyncio.create_task(history.async_merge(NWP, _run(0, 3), MIDNIGHT)),
                asyncio.create_task(history.async_merge(ENSEMBLE, _run(0, 4), MIDNIGHT)),
            ]
            await disk.started.wait()
            await asyncio.sleep(0)
            assert disk.written == []
            disk.release.set()
            await asyncio.gather(*merges)
        assert disk.written[-1] == {NWP: 3, ENSEMBLE: 4}

    async def test_close_waits_for_a_write_whose_caller_was_cancelled(self):
        history, disk = await _loaded(), _SlowDisk()
        with patch.object(Store, "async_save", AsyncMock(side_effect=disk.save)):
            merge = asyncio.create_task(history.async_merge(NWP, _run(0, 3), MIDNIGHT))
            await disk.started.wait()
            merge.cancel()
            with pytest.raises(asyncio.CancelledError):
                await merge
            close = asyncio.create_task(history.async_close())
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            assert not close.done()
            disk.release.set()
            await close
        assert disk.written == [{NWP: 3}]

    async def test_cancelled_close_still_waits_for_the_write(self):
        """Der Thread von HA schreibt trotz Abbruch weiter, also gilt der Abbruch erst danach."""
        history, disk = await _loaded(), _SlowDisk()
        with patch.object(Store, "async_save", AsyncMock(side_effect=disk.save)):
            merge = asyncio.create_task(history.async_merge(NWP, _run(0, 3), MIDNIGHT))
            await disk.started.wait()
            close = asyncio.create_task(history.async_close())
            await asyncio.sleep(0)
            for _ in range(2):
                close.cancel()
                for _ in range(3):
                    await asyncio.sleep(0)
                assert not close.done()
            disk.release.set()
            with pytest.raises(asyncio.CancelledError):
                await close
            await merge
        assert disk.written == [{NWP: 3}]

    async def test_waiting_write_is_skipped_after_close(self):
        history, disk = await _loaded(), _SlowDisk()
        with patch.object(Store, "async_save", AsyncMock(side_effect=disk.save)):
            first = asyncio.create_task(history.async_merge(NWP, _run(0, 3), MIDNIGHT))
            await disk.started.wait()
            second = asyncio.create_task(history.async_merge(ENSEMBLE, _run(0, 4), MIDNIGHT))
            await asyncio.sleep(0)
            close = asyncio.create_task(history.async_close())
            await asyncio.sleep(0)
            disk.release.set()
            await asyncio.gather(first, second, close)
        assert disk.written == [{NWP: 3}]

    async def test_no_write_while_home_assistant_stops(self):
        """HA schöbe das Schreiben auf; async_close könnte nicht darauf warten."""
        history = await _loaded()
        await history.async_merge(NWP, _run(0, 3), MIDNIGHT)
        history._hass.state = CoreState.stopping
        assert len(await history.async_merge(NWP, _run(2, 9), MIDNIGHT)) == 11
        assert len(_file()["models"][NWP]) == 3

    @pytest.mark.parametrize("method", ["async_save", "async_remove"])
    async def test_failed_cleanup_does_not_stop_the_setup(self, method, caplog):
        await (await _loaded()).async_merge(NWP, _run(0), MIDNIGHT)
        await (await _loaded()).async_merge(ENSEMBLE, _run(0), MIDNIGHT)
        with patch.object(Store, method, AsyncMock(side_effect=OSError("gesperrt"))):
            await _loaded(models=[NWP] if method == "async_save" else [])
        assert "gesperrt" in caplog.text

    async def test_nothing_is_written_after_close(self):
        """Ein Abruf, der das Entladen überdauert, legt die Datei nicht neu an."""
        history = await _loaded()
        await history.async_merge(NWP, _run(0), MIDNIGHT)
        await history.async_close()
        await async_remove_history(MagicMock(), "e1")
        assert await history.async_merge(NWP, _run(1), MIDNIGHT) == _run(0, 1) + _run(1)
        assert _file() is None


class TestCoordinator:
    """Abruf ab Mitternacht, Zusammenführen und Zwischenspeicher."""

    @pytest.fixture(autouse=True)
    def clock(self):
        with patch.object(coordinator_module.dt_util, "utcnow") as utcnow:
            utcnow.return_value = MIDNIGHT + 9 * HOUR + timedelta(minutes=5)
            self.utcnow = utcnow
            yield

    async def _coordinator(self, model=NWP, history=None, **kwargs):
        history = history or await _loaded()
        coord = GeoSphereForecastCoordinator(
            MagicMock(), 48.2, 16.37, model, history=history, **kwargs
        )
        coord._retry_init(FORECAST_MAX_CACHE_AGE)
        coord._api = MagicMock()
        return coord

    @pytest.mark.parametrize("model", [NWP, ENSEMBLE])
    async def test_request_starts_at_local_midnight(self, model):
        coord = await self._coordinator(model)
        coord._api.get_forecast = AsyncMock(return_value=_run(6))
        assert await coord._async_update_data() == _run(6)
        coord._api.get_forecast.assert_awaited_once_with(48.2, 16.37, model, MIDNIGHT)

    async def test_nowcast_has_no_history(self):
        coord = await self._coordinator(NOWCAST)
        coord._api.get_forecast = AsyncMock(return_value=_run(9, 3))
        assert await coord._async_update_data() == _run(9, 3)
        coord._api.get_forecast.assert_awaited_once_with(48.2, 16.37, NOWCAST, None)
        assert _file() is None

    async def test_cache_contains_the_whole_day(self):
        coord = await self._coordinator()
        coord._api.get_forecast = AsyncMock(
            side_effect=[_run(0), _run(6), GeoSphereApiError("500")]
        )
        await coord._async_update_data()
        merged = await coord._async_update_data()
        assert merged == _run(0, 6) + _run(6)
        assert await coord._async_update_data() == merged

    async def test_empty_first_answer_is_an_error(self):
        coord = await self._coordinator()
        coord._api.get_forecast = AsyncMock(return_value=[])
        with pytest.raises(UpdateFailed):
            await coord._async_update_data()

    async def test_empty_answer_keeps_the_last_forecast(self):
        coord = await self._coordinator()
        coord._api.get_forecast = AsyncMock(side_effect=[_run(0), []])
        first = await coord._async_update_data()
        assert await coord._async_update_data() == first
        assert len(_file()["models"][NWP]) == 60

    async def test_answer_with_only_ended_hours_keeps_the_last_forecast(self):
        coord = await self._coordinator()
        coord._api.get_forecast = AsyncMock(side_effect=[_run(0), _run(0, 9), _run(0, 10)])
        first = await coord._async_update_data()
        assert await coord._async_update_data() == first
        assert len(_file()["models"][NWP]) == 60
        # Die laufende Stunde (9 Uhr) reicht
        assert len(await coord._async_update_data()) == 10

    async def test_request_across_midnight(self):
        coord = await self._coordinator()
        self.utcnow.return_value = NEXT_MIDNIGHT - timedelta(seconds=10)

        async def _slow(*args):
            assert args[3] == MIDNIGHT
            self.utcnow.return_value = NEXT_MIDNIGHT + timedelta(seconds=15)
            return _run(18)

        coord._api.get_forecast = _slow
        assert await coord._async_update_data() == _run(24, 54)
        assert _file()["models"][NWP] == _run(24, 54)

    async def test_parallel_requests_run_one_after_the_other(self):
        """Eine verspätete ältere Antwort darf neuere Stunden nicht ersetzen."""
        coord = await self._coordinator()
        release, running, calls = asyncio.Event(), 0, 0

        async def _get(*_):
            nonlocal running, calls
            calls += 1
            call, running = calls, running + 1
            assert running == 1
            if call == 1:
                await release.wait()
            running -= 1
            return _run(6, t2m=float(call))

        coord._api.get_forecast = _get
        updates = [asyncio.create_task(coord._async_update_data()) for _ in range(2)]
        for _ in range(3):
            await asyncio.sleep(0)
        assert calls == 1
        release.set()
        await asyncio.gather(*updates)
        assert coord._last_good_data[0]["t2m"] == 2.0
        assert _file()["models"][NWP][0]["t2m"] == 2.0

    async def test_station_retry_waits_for_the_running_request(self):
        """Sonst ersetzte seine ältere Antwort die neuere Stationsreihe."""
        coord = await self._coordinator(station_point=lambda: (47.0, 15.0))
        coord.last_update_success, coord.data = True, _run(0)
        coord._station_forecast_stale = True
        release, station_calls = asyncio.Event(), 0

        async def _get(lat, *_):
            nonlocal station_calls
            station_calls += lat == 47.0
            await release.wait()
            return _run(0)

        coord._api.get_forecast = _get
        update = asyncio.create_task(coord._async_update_data())
        await asyncio.sleep(0)
        retry = asyncio.create_task(coord.async_retry_station_forecast())
        for _ in range(3):
            await asyncio.sleep(0)
        assert not retry.done()
        release.set()
        await asyncio.gather(update, retry)
        # Der reguläre Abruf hat die Reihe schon geholt
        assert station_calls == 1
        assert coord.station_forecast == _run(0)

    async def test_station_at_the_same_point_keeps_its_coverage(self):
        """Für den Versatz zählt die Reihe wie bisher erst ab der laufenden Stunde."""
        coord = await self._coordinator(station_point=lambda: (48.2, 16.37))
        coord._api.get_forecast = AsyncMock(return_value=_run(0))
        data = await coord._async_update_data()
        assert len(data) == 60
        assert coord.station_forecast == _run(9, 51)

    async def test_station_elsewhere_is_fetched_without_start(self):
        coord = await self._coordinator(station_point=lambda: (47.0, 15.0))
        coord._api.get_forecast = AsyncMock(return_value=_run(0))
        await coord._async_update_data()
        assert coord._api.get_forecast.await_args_list[1].args == (47.0, 15.0, NWP)
