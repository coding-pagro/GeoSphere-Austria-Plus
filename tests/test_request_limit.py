"""Drossel für den DataHub (#174): Limit über alle Einträge, Sperre nach 429."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import MagicMock, patch

import aiohttp
import pytest
from multidict import CIMultiDict

from custom_components.geosphere_austria_plus import api as api_module
from custom_components.geosphere_austria_plus import request_limit
from custom_components.geosphere_austria_plus.api import GeoSphereApi, GeoSphereApiError
from custom_components.geosphere_austria_plus.request_limit import RequestLimit, RequestLimitError


class _Clock:
    """Uhr, die nur beim Warten weiterläuft; Wartende wachen der Reihe nach auf."""

    def __init__(self):
        self.now = 1000.0
        self.waiting = []

    async def sleep(self, delay):
        future = asyncio.get_running_loop().create_future()
        self.waiting.append((self.now + delay, len(self.waiting), future))
        await future

    async def run(self, *coros):
        """Aufgaben bis zum Ende ausführen und die Uhr dabei von Termin zu Termin stellen."""
        tasks = [asyncio.ensure_future(coro) for coro in coros]
        while not all(task.done() for task in tasks):
            for _ in range(20):
                await asyncio.sleep(0)
            due = [entry for entry in self.waiting if not entry[2].done()]
            if due:
                self.now, _, future = min(due)
                future.set_result(None)
        return await asyncio.gather(*tasks, return_exceptions=True)


@pytest.fixture
def clock(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(request_limit, "monotonic", lambda: clock.now)
    monkeypatch.setattr(request_limit, "asyncio", MagicMock(sleep=clock.sleep))
    monkeypatch.setattr(api_module, "DATAHUB_LIMIT", RequestLimit())
    return clock


class _Hub:
    """DataHub mit festem Zeitfenster je Sekunde; `answers` geht der Reihe nach vor."""

    def __init__(self, clock, *answers, answer_after=0):
        self.clock, self.answers, self.times = clock, list(answers), []
        self.answer_after = answer_after

    @asynccontextmanager
    async def get(self, _url, **_kwargs):
        self.times.append(self.clock.now)
        status, headers = self.answers.pop(0) if self.answers else (200, {})
        if self.answer_after:
            await self.clock.sleep(self.answer_after)
        response = MagicMock(status=status, headers=headers)

        async def _json(**_kwargs):
            return {"stations": []}

        response.json = _json
        if status >= 400:
            response.raise_for_status.side_effect = aiohttp.ClientResponseError(
                MagicMock(), (), status=status, message="Too Many Requests"
            )
        yield response

    def busiest_second(self):
        return max(sum(1 for t in self.times if s <= t < s + 1) for s in self.times)


async def test_all_entries_together_stay_below_the_limit(clock):
    """Zwei Einträge mit eigenem Client starten zugleich, wie bei einem Neustart."""
    hub = _Hub(clock)
    clients = [GeoSphereApi(hub), GeoSphereApi(hub)]
    results = await clock.run(*(clients[i % 2].get_stations() for i in range(20)))
    assert results == [[]] * 20
    assert hub.busiest_second() == request_limit.REQUESTS_PER_SECOND < 5
    assert hub.times[-1] - hub.times[0] == 4.0


async def test_few_requests_are_not_delayed(clock):
    hub = _Hub(clock)
    await clock.run(*(GeoSphereApi(hub).get_stations() for _ in range(4)))
    assert hub.times == [1000.0] * 4


@pytest.mark.parametrize(("headers", "delay"), [
    ({"Retry-After": "3", "RateLimit-Reset": "1"}, 3),
    ({"RateLimit-Reset": "2"}, 2),
    (CIMultiDict({"ratelimit-reset": "2"}), 2),  # so liest aiohttp die Header
    ({"Retry-After": "0"}, 1),
    ({"Retry-After": "Tue, 29 Dec 2026 20:00:00 GMT"}, 1),
    ({"Retry-After": "²"}, 1),
    ({}, 1),
])
async def test_429_waits_as_long_as_told_and_repeats_once(clock, headers, delay):
    hub = _Hub(clock, (429, headers))
    assert await clock.run(GeoSphereApi(hub).get_stations()) == [[]]
    assert hub.times == [1000.0, 1000.0 + delay]


async def test_second_429_in_a_row_is_an_error(clock):
    hub = _Hub(clock, (429, {}), (429, {}))
    (error,) = await clock.run(GeoSphereApi(hub).get_stations())
    assert isinstance(error, GeoSphereApiError)
    assert "429" in str(error)
    assert len(hub.times) == 2


async def test_429_also_holds_requests_that_already_wait(clock):
    """Kommt die Ablehnung erst, während andere warten, fragen sie nicht mitten in der Sperre an."""
    hub = _Hub(clock, *[(200, {})] * 3, (429, {"Retry-After": "5"}), answer_after=0.5)
    results = await clock.run(*(GeoSphereApi(hub).get_stations() for _ in range(8)))
    assert results == [[]] * 8
    assert hub.times[:4] == [1000.0] * 4
    assert min(hub.times[4:]) == 1005.5
    assert hub.busiest_second() <= request_limit.REQUESTS_PER_SECOND


async def test_long_block_ends_the_wait_of_others_soon(clock):
    limit = RequestLimit()
    limit.block({"Retry-After": "9"})

    async def _block_longer():
        await clock.sleep(0.5)
        limit.block({"Retry-After": "900"})

    error, _ = await clock.run(limit.acquire(), _block_longer())
    assert isinstance(error, RequestLimitError)
    assert clock.now <= 1001.0


async def test_stalled_event_loop_does_not_release_a_burst(clock):
    """Hängt Home Assistant, laufen viele Wartezeiten zugleich ab."""
    limit, starts = RequestLimit(), []

    async def _request():
        await limit.acquire()
        starts.append(clock.now)

    tasks = [asyncio.create_task(_request()) for _ in range(12)]
    for _ in range(20):
        await asyncio.sleep(0)
    clock.now += 2.1
    for *_, future in clock.waiting:
        future.set_result(None)
    for _ in range(20):
        await asyncio.sleep(0)
    assert starts == [1000.0] * 4 + [1002.1] * 4
    await clock.run(*tasks)
    assert starts[8:] == [1003.1] * 4


@pytest.mark.parametrize("blocked", [0, 10])
async def test_nobody_waits_longer_than_the_maximum(clock, blocked):
    limit, waited = RequestLimit(), []
    if blocked:
        limit.block({"Retry-After": str(blocked)})

    async def _request():
        try:
            await limit.acquire()
        finally:
            waited.append(clock.now - 1000.0)

    results = await clock.run(*(_request() for _ in range(50)))
    assert max(waited) <= request_limit.MAX_WAIT
    sent = sum(result is None for result in results)
    assert sent == (4 if blocked else 44)
    assert all(isinstance(r, RequestLimitError) for r in results if r is not None)


async def test_repeated_blocks_do_not_add_up(clock):
    limit = RequestLimit()
    limit.block({"Retry-After": "8"})

    async def _block_again():
        await clock.sleep(7.5)
        limit.block({"Retry-After": "8"})

    error, _ = await clock.run(limit.acquire(), _block_again())
    assert isinstance(error, RequestLimitError)
    assert clock.now - 1000.0 <= request_limit.MAX_WAIT


async def test_cancelled_requests_leave_no_gap(clock):
    """Entlädt Home Assistant einen Eintrag, bremsen seine Abrufe die anderen nicht."""
    limit = RequestLimit()
    tasks = [asyncio.create_task(limit.acquire()) for _ in range(40)]
    for _ in range(5):
        await asyncio.sleep(0)
    for task in tasks[4:]:
        task.cancel()
    results = await asyncio.gather(*tasks, return_exceptions=True)
    assert sum(isinstance(r, asyncio.CancelledError) for r in results) == 36
    clock.waiting.clear()
    assert await clock.run(limit.acquire()) == [None]
    assert clock.now == 1001.0


async def test_exhausted_hour_sends_nothing_until_it_is_over(clock):
    """Coordinatoren warten nicht Minuten, sondern liefern ihre letzten Daten weiter."""
    hub = _Hub(clock, (429, {"RateLimit-Reset": "900"}))
    client = GeoSphereApi(hub)
    (first,) = await clock.run(client.get_stations())
    clock.now += 600
    (second,) = await clock.run(client.get_stations())
    assert "in 900 s" in str(first) and "in 300 s" in str(second)
    assert isinstance(second, GeoSphereApiError)
    assert len(hub.times) == 1

    clock.now += 300
    assert await clock.run(client.get_stations()) == [[]]


async def test_block_is_never_shortened_and_capped(clock):
    limit = RequestLimit()
    limit.block({"Retry-After": "999999"})
    limit.block({"Retry-After": "1"})
    with pytest.raises(RequestLimitError, match="3600 s"):
        await limit.acquire()


async def test_warnings_do_not_count(clock):
    """Die Warnungen liegen auf einem anderen Server und laufen trotz Sperre weiter."""
    hub = _Hub(clock)
    api_module.DATAHUB_LIMIT.block({"Retry-After": "900"})
    with patch.object(hub, "get", wraps=hub.get) as get:
        with pytest.raises(GeoSphereApiError):
            await GeoSphereApi(hub).get_warnings(48.2, 16.4)
    assert get.call_count == 1
