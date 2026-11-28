"""Test buttons for Football Lights."""

from __future__ import annotations

from typing import Any

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import FootballLightsCoordinator
from .entity import FootballLightsEntity

BUTTONS: dict[str, str] = {
    "test_home_touchdown": "home_touchdown",
    "test_away_touchdown": "away_touchdown",
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: Any,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator: FootballLightsCoordinator = entry.runtime_data
    async_add_entities(
        SimulateButton(coordinator, key, kind) for key, kind in BUTTONS.items()
    )


class SimulateButton(FootballLightsEntity, ButtonEntity):
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: FootballLightsCoordinator, key: str, kind: str) -> None:
        super().__init__(coordinator, key)
        self._kind = kind

    @property
    def available(self) -> bool:
        return True

    async def async_press(self) -> None:
        await self.coordinator.director.async_simulate(self._kind)
