"""Base entity for Football Lights."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, LEAGUES
from .coordinator import FootballLightsCoordinator


class FootballLightsEntity(CoordinatorEntity[FootballLightsCoordinator]):
    """Common base: unique id, translation key and shared device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: FootballLightsCoordinator, key: str) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        info = coordinator.info
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=info.short_name,
            manufacturer="ESPN",
            model=LEAGUES.get(info.league, info.league),
            entry_type=DeviceEntryType.SERVICE,
        )
