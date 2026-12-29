"""Laufzeitdaten eines Eintrags (entry.runtime_data)."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry

from .coordinator import (
    GeoSphereAirQualityCoordinator,
    GeoSphereCurrentCoordinator,
    GeoSphereForecastCoordinator,
    GeoSphereLocationCurrentCoordinator,
    GeoSphereOpenMeteoDailyCoordinator,
    GeoSpherePrecipitationLocationCoordinator,
    GeoSpherePrecipitationTodayCoordinator,
    GeoSphereRainNowcastCoordinator,
    GeoSphereWarningsCoordinator,
)
from .forecast_history import ForecastHistory

if TYPE_CHECKING:
    from .weather import GeoSphereWeatherEntity

type GeoSphereCoordinator = (
    GeoSphereForecastCoordinator
    | GeoSphereCurrentCoordinator
    | GeoSpherePrecipitationTodayCoordinator
    | GeoSphereLocationCurrentCoordinator
    | GeoSphereRainNowcastCoordinator
    | GeoSphereWarningsCoordinator
    | GeoSphereAirQualityCoordinator
    | GeoSphereOpenMeteoDailyCoordinator
)


@dataclass
class GeoSphereRuntimeData:
    """Coordinatoren und Merker eines Eintrags. None: Quelle nicht eingerichtet."""

    forecasts: dict[str, GeoSphereForecastCoordinator] = field(default_factory=dict)
    current: GeoSphereCurrentCoordinator | None = None
    precipitation_today: GeoSpherePrecipitationTodayCoordinator | None = None
    precipitation_today_location: GeoSpherePrecipitationLocationCoordinator | None = None
    location_current: GeoSphereLocationCurrentCoordinator | None = None
    rain_nowcast: GeoSphereRainNowcastCoordinator | None = None
    warnings: GeoSphereWarningsCoordinator | None = None
    air_quality: GeoSphereAirQualityCoordinator | None = None
    open_meteo_daily: GeoSphereOpenMeteoDailyCoordinator | None = None

    forecast_history: ForecastHistory | None = None
    # Abmeldung des Listeners, der Stationsreihen nachholt
    cancel_station_retrier: Callable[[], None] | None = None
    # True, sobald die Plattformen eingerichtet werden
    platforms_forwarded: bool = False
    # Von den Plattformen angelegt; alle übrigen Entitäten des Eintrags sind veraltet
    active_unique_ids: set[str | None] = field(default_factory=set)
    # Für die Diagnose (Referenz und Versatz der Angleichung, #92)
    weather_entities: list[GeoSphereWeatherEntity] = field(default_factory=list)

    def coordinators(self) -> list[GeoSphereCoordinator]:
        """Alle eingerichteten Coordinatoren."""
        optional = (
            self.current,
            self.precipitation_today,
            self.precipitation_today_location,
            self.location_current,
            self.rain_nowcast,
            self.warnings,
            self.air_quality,
            self.open_meteo_daily,
        )
        return [*self.forecasts.values(), *(c for c in optional if c is not None)]


type GeoSphereConfigEntry = ConfigEntry[GeoSphereRuntimeData]
