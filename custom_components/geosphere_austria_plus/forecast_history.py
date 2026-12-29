"""Gespeicherte Vorhersagestunden, damit der heutige Tag vollständig bleibt (#156).

Die API liefert die Stunden erst ab dem Beginn des neuesten Modelllaufs. Was
davor liegt, stammt aus früheren Abrufen und übersteht hier einen Neustart.

Gespeichert wird je Modell die ganze zuletzt zusammengeführte Reihe und nicht nur
der heutige Tag: War die API oder Home Assistant über Mitternacht nicht
erreichbar, kommen die ersten Stunden des neuen Tages aus dem letzten Lauf davor.
Es sind fertige Einträge aus api.py, also Rohwerte ohne Angleichung an eine
Messung (#92), deren Intervallwerte schon vorgezogen sind. Beim Zusammenführen
wird nichts mehr verschoben.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any

from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DOMAIN
from .forecast_alignment import parse_time

_LOGGER = logging.getLogger(__name__)

_STORAGE_VERSION = 1

Hours = list[dict[str, Any]]


def _hours_between(entries: Hours, start: datetime, end: datetime | None = None) -> Hours:
    return [
        entry
        for entry in entries
        if (dt := parse_time(entry.get("datetime"))) is not None
        and start <= dt
        and (end is None or dt < end)
    ]


def merge_hours(stored: Hours, fresh: Hours, day_start: datetime) -> Hours:
    """Gespeicherte Stunden ab day_start vor den frischen, ohne Überschneidung.

    Ab dem ersten frischen Zeitstempel gilt nur der neue Lauf. Stunden vor
    day_start fallen in beiden Reihen weg: Ein Abruf über Mitternacht bringt noch
    die des Vortags mit. Ohne brauchbare frische Stunde ist das Ergebnis leer.
    """
    fresh = _hours_between(fresh, day_start)
    if not fresh:
        return []
    first = min(dt for entry in fresh if (dt := parse_time(entry["datetime"])) is not None)
    return _hours_between(stored, day_start, first) + fresh


def _is_intact(entry: Any) -> bool:
    """True für eine gespeicherte Stunde mit Zeitstempel und nur Zahlen als Werten."""
    return (
        isinstance(entry, dict)
        and parse_time(entry.get("datetime")) is not None
        and all(
            # type() statt isinstance: true und false sind sonst auch Zahlen.
            value is None or type(value) in (int, float)
            for key, value in entry.items()
            if key != "datetime"
        )
    )


def _store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    return Store(hass, _STORAGE_VERSION, f"{DOMAIN}.{entry_id}.forecast_hours")


async def async_remove_history(hass: HomeAssistant, entry_id: str) -> None:
    """Gespeicherte Stunden eines Config-Eintrags löschen."""
    await _store(hass, entry_id).async_remove()


class ForecastHistory:
    """Vorhersagestunden eines Config-Eintrags, je Modell, für einen Standort."""

    def __init__(
        self, hass: HomeAssistant, entry_id: str, lat: float, lon: float, models: list[str]
    ) -> None:
        self._hass = hass
        self._store = _store(hass, entry_id)
        self._lat = lat
        self._lon = lon
        self._models = models
        self._hours: dict[str, Hours] = {}
        self._writes: set[asyncio.Task[None]] = set()
        self._write_lock = asyncio.Lock()
        self._readable = True
        self._closed = False

    async def async_load(self) -> None:
        """Stunden laden; anderer Standort und nicht mehr gewählte Modelle fallen weg.

        Was wegfällt, verschwindet sofort aus der Datei. Sonst käme es beim
        Zurückwechseln wieder, wenn bis dahin kein Abruf gelingt.
        """
        try:
            data = await self._store.async_load()
        except Exception as err:  # noqa: BLE001
            # Ohne Speicher fehlen nur Stunden am Tagesbeginn. Die Vorhersage
            # selbst darf daran nicht scheitern. Die Datei bleibt unangetastet:
            # Sie kann von einer neueren Version der Integration stammen.
            _LOGGER.warning("Gespeicherte Vorhersagestunden nicht lesbar: %s", err)
            self._readable = False
            return
        self._hours = self._usable(data)
        if data is not None and data != self._content():
            await self._async_save()

    def _usable(self, data: Any) -> dict[str, Hours]:
        if not isinstance(data, dict) or (data.get("lat"), data.get("lon")) != (
            self._lat,
            self._lon,
        ):
            return {}
        models = data.get("models")
        if not isinstance(models, dict):
            return {}
        return {
            model: [entry for entry in hours if _is_intact(entry)]
            for model, hours in models.items()
            if model in self._models and isinstance(hours, list)
        }

    async def async_merge(self, model: str, fresh: Hours, day_start: datetime) -> Hours:
        """Frische Stunden um die gespeicherten von heute ergänzen und sichern.

        Leer, wenn fresh keine brauchbare Stunde enthält; dann bleibt alles, wie es ist.
        """
        merged = merge_hours(self._hours.get(model, []), fresh, day_start)
        if not merged:
            return []
        hours = {**self._hours, model: merged}
        # Auch die anderen Modelle: Ihr nächster Abruf kann ausbleiben.
        self._hours = {
            name: kept for name, rows in hours.items() if (kept := _hours_between(rows, day_start))
        }
        await self._async_save()
        return merged

    def _content(self) -> dict[str, Any]:
        # Kopie, weil Home Assistant außerhalb des Event-Loops serialisiert. Die
        # Reihen selbst werden nie verändert, nur ersetzt.
        return {"lat": self._lat, "lon": self._lon, "models": dict(self._hours)}

    async def _async_save(self) -> None:
        """Schreiben; bricht der Abruf ab, läuft das Schreiben trotzdem zu Ende.

        Home Assistant schreibt in einem eigenen Thread, den ein Abbruch nicht
        anhält. Als eigene Aufgabe kann async_close darauf warten.
        """
        write = asyncio.create_task(self._async_write())
        self._writes.add(write)
        write.add_done_callback(self._writes.discard)
        await asyncio.shield(write)

    async def _async_write(self) -> None:
        # Der Inhalt entsteht unter der Sperre: So schreibt ein wartender Aufruf den
        # neuesten Stand aller Modelle und nie einen älteren über einen neueren.
        async with self._write_lock:
            if self._closed or not self._readable:
                return
            if self._hass.state == CoreState.stopping:
                # Home Assistant schöbe das Schreiben bis zum Ende auf, und async_close
                # könnte nicht darauf warten. Die Datei vom letzten Abruf reicht.
                return
            try:
                if self._hours:
                    await self._store.async_save(self._content())
                else:
                    await self._store.async_remove()
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Vorhersagestunden nicht gespeichert: %s", err)

    async def async_close(self) -> None:
        """Nichts mehr schreiben und ein laufendes Schreiben abwarten.

        Ein Abruf, der das Entladen überdauert, überschriebe sonst die Datei des
        neu geladenen Eintrags oder legte eine gelöschte Datei wieder an. Auch ein
        Abbruch gilt deshalb erst, wenn das Schreiben fertig ist.
        """
        self._closed = True
        cancelled: asyncio.CancelledError | None = None
        while self._writes:
            try:
                # Bricht die Aufgaben, anders als gather, nicht mit ab.
                await asyncio.wait(self._writes)
            except asyncio.CancelledError as err:
                cancelled = err
        if cancelled is not None:
            raise cancelled
