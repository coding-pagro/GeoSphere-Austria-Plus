"""Drossel für die Anfragen an den GeoSphere DataHub (#174).

Der DataHub erlaubt 5 Anfragen pro Sekunde und 240 pro Stunde:
https://dataset.api.hub.geosphere.at/v1/docs/user-guide/request-limit.html
"""
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Mapping
from time import monotonic
from typing import Any

import aiohttp

# Eine weniger als erlaubt: Unterwegs können Anfragen näher zusammenrücken.
REQUESTS_PER_SECOND = 4
# Läge der nächste Platz später, scheitert ein Abruf ohne Anfrage und wird später wiederholt.
MAX_WAIT = 10.0
_DEFAULT_DELAY = 1.0
_MAX_DELAY = 3600.0


class RequestLimitError(aiohttp.ClientError):
    """Der DataHub nimmt gerade keine Anfragen an."""


def _delay(headers: Mapping[str, Any]) -> float:
    """Wartezeit in Sekunden aus einer Antwort 429."""
    # Dokumentiert ist nur RateLimit-Reset, ebenfalls in Sekunden.
    for name in ("Retry-After", "RateLimit-Reset"):
        value = str(headers.get(name, "")).strip()
        if value.isascii() and value.isdigit():
            return min(max(float(value), _DEFAULT_DELAY), _MAX_DELAY)
    return _DEFAULT_DELAY


class RequestLimit:
    """Verteilt die Anfragen aller Einträge und hält Sperren des DataHub ein."""

    def __init__(self, per_second: int = REQUESTS_PER_SECOND) -> None:
        self._starts: deque[float] = deque(maxlen=per_second)
        self._blocked_until = 0.0

    async def acquire(self) -> None:
        """Warten, bis eine Anfrage erlaubt ist, aber nicht planmäßig länger als MAX_WAIT.

        Ist nach einem verspäteten Aufwachen ein Platz frei, wird er trotzdem genutzt.
        """
        deadline = monotonic() + MAX_WAIT
        while (ready := self._ready_at()) > (now := monotonic()):
            if ready > deadline:
                raise RequestLimitError(
                    "Anfragelimit des DataHub erreicht, "
                    f"nächste Anfrage frühestens in {ready - now:.0f} s"
                )
            # In kurzen Schritten: Inzwischen kann eine längere Sperre gelten, oder
            # andere Wartende waren schneller.
            await asyncio.sleep(min(ready - now, 1.0))
        # Erst jetzt zählen, damit verspätete und abgebrochene Abrufe das Limit nicht verfälschen.
        self._starts.append(now)

    def _ready_at(self) -> float:
        """Frühester Zeitpunkt der nächsten Anfrage."""
        if len(self._starts) < (self._starts.maxlen or 0):
            return self._blocked_until
        return max(self._blocked_until, self._starts[0] + 1.0)

    def block(self, headers: Mapping[str, Any]) -> None:
        """Nach einer Antwort 429 alle Anfragen für die genannte Zeit anhalten."""
        self._blocked_until = max(self._blocked_until, monotonic() + _delay(headers))


# Das Limit gilt für alle Einträge zusammen, daher gibt es nur eine Drossel.
DATAHUB_LIMIT = RequestLimit()
