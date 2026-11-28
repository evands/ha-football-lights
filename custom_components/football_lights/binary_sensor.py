"""Binary sensors for Football Lights."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import FootballLightsCoordinator
from .entity import FootballLightsEntity
from .models import LightState

RED_ZONE_STATES = frozenset({LightState.HOME_RED_ZONE, LightState.AWAY_RED_ZONE})


async def async_setup_entry(
    hass: HomeAssistant,
    entry: Any,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator: FootballLightsCoordinator = entry.runtime_data
    async_add_entities([RedZoneBinarySensor(coordinator)])


class RedZoneBinarySensor(FootballLightsEntity, BinarySensorEntity):
    def __init__(self, coordinator: FootballLightsCoordinator) -> None:
        super().__init__(coordinator, "red_zone")

    @property
    def is_on(self) -> bool | None:
        data = self.coordinator.data
        if data is None:
            return None
        return data.state in RED_ZONE_STATES
