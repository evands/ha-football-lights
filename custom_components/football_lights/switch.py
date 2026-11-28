"""Light control switch for Football Lights."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import FootballLightsCoordinator
from .entity import FootballLightsEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: Any,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator: FootballLightsCoordinator = entry.runtime_data
    async_add_entities([LightControlSwitch(coordinator)])


class LightControlSwitch(FootballLightsEntity, SwitchEntity):
    def __init__(self, coordinator: FootballLightsCoordinator) -> None:
        super().__init__(coordinator, "light_control")

    @property
    def available(self) -> bool:
        # Light control works regardless of whether the last poll succeeded.
        return True

    @property
    def is_on(self) -> bool:
        return bool(self.coordinator.director.enabled)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.director.async_set_enabled(True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.director.async_set_enabled(False)
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.director.async_add_listener(self._handle_director)
        )

    @callback
    def _handle_director(self) -> None:
        self.async_write_ha_state()
