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
# Länger wartet kein Abruf. Er scheitert dann ohne Anfrage und wird später wiederholt.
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
        # Startzeiten der letzten Anfragen, auch schon vergebene künftige
        self._starts: deque[float] = deque(maxlen=per_second)
        self._blocked_until = 0.0

    async def acquire(self) -> None:
        """Auf den nächsten freien Platz warten; wirft RequestLimitError bei langer Sperre."""
        while True:
            now = monotonic()
            if (blocked := self._blocked_until - now) > MAX_WAIT:
                raise RequestLimitError(
                    f"Anfragelimit des DataHub erreicht, nächste Anfrage in {blocked:.0f} s möglich"
                )
            start = max(now, self._blocked_until)
            if len(self._starts) == self._starts.maxlen:
                start = max(start, self._starts[0] + 1.0)
            # Ohne await dazwischen vergeben, daher bekommt jeder Abruf einen eigenen Platz.
            self._starts.append(start)
            if start <= now:
                return
            await asyncio.sleep(start - now)
            if self._blocked_until <= start:
                return

    def block(self, headers: Mapping[str, Any]) -> None:
        """Nach einer Antwort 429 alle Anfragen für die genannte Zeit anhalten."""
        self._blocked_until = max(self._blocked_until, monotonic() + _delay(headers))


# Das Limit gilt für alle Einträge zusammen, daher gibt es nur eine Drossel.
DATAHUB_LIMIT = RequestLimit()
