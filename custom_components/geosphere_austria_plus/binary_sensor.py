"""GeoSphere Austria Plus – „Regen erwartet“ aus dem Nowcast (#131)."""
from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import ATTRIBUTION, CONF_NAME, DATA_RAIN_NOWCAST, DOMAIN
from .coordinator import GeoSphereRainNowcastCoordinator
from .sensor import _make_device_info

# Der Coordinator ruft zentral ab, die Entität pollt nicht selbst.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """„Regen erwartet“ registrieren, wenn der Regen-Nowcast eingeschaltet ist."""
    coordinators = hass.data[DOMAIN][entry.entry_id]
    coordinator = coordinators.get(DATA_RAIN_NOWCAST)
    if coordinator is None:
        return
    location_name = (
        entry.options.get(CONF_NAME)
        or entry.data.get(CONF_NAME)
        or entry.title
    )
    entity = RainExpectedBinarySensor(coordinator, entry.entry_id, location_name)
    # Ohne diesen Eintrag entfernt das Aufräumen in __init__.py die Entität wieder
    coordinators.setdefault("_active_unique_ids", set()).add(entity.unique_id)
    async_add_entities([entity])


class RainExpectedBinarySensor(
    CoordinatorEntity[GeoSphereRainNowcastCoordinator], BinarySensorEntity
):
    """Ein, wenn einer der nächsten vier Schritte mindestens 0,02 mm bringt."""

    _attr_has_entity_name = True
    _attr_attribution = ATTRIBUTION
    _attr_translation_key = "rain_expected"

    def __init__(
        self,
        coordinator: GeoSphereRainNowcastCoordinator,
        entry_id: str,
        location_name: str,
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"geosphere_plus_{entry_id}_rain_expected"
        self._attr_device_info = _make_device_info(entry_id, location_name)

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.usable

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.outlook.expected
