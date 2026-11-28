"""Broadcast delay number for Football Lights."""

from __future__ import annotations

from typing import Any

from homeassistant.components.number import NumberMode, RestoreNumber
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_BROADCAST_DELAY, DOMAIN, MAX_BROADCAST_DELAY
from .coordinator import FootballLightsCoordinator
from .entity import FootballLightsEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: Any,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator: FootballLightsCoordinator = entry.runtime_data
    async_add_entities([BroadcastDelayNumber(coordinator)])


class BroadcastDelayNumber(FootballLightsEntity, RestoreNumber):
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_min_value = 0
    _attr_native_max_value = MAX_BROADCAST_DELAY
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: FootballLightsCoordinator) -> None:
        super().__init__(coordinator, "broadcast_delay")

    @property
    def available(self) -> bool:
        return True

    @property
    def native_value(self) -> float:
        return float(self.coordinator.broadcast_delay)

    async def async_set_native_value(self, value: float) -> None:
        self.coordinator.broadcast_delay = float(value)
        self.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # The options flow also has a delay field. If it was just edited (this is a
        # reload and the option differs from last time), it wins over the restored
        # value; otherwise the number keeps whatever it was last set to.
        entry = self.coordinator.config_entry
        option = entry.options.get(CONF_BROADCAST_DELAY)
        seen: dict[str, Any] = self.hass.data.setdefault(DOMAIN, {}).setdefault(
            "delay_option_seen", {}
        )
        option_changed = entry.entry_id in seen and seen[entry.entry_id] != option
        seen[entry.entry_id] = option
        if option_changed:
            return
        last = await self.async_get_last_number_data()
        if last is not None and last.native_value is not None:
            value = max(0.0, min(float(MAX_BROADCAST_DELAY), float(last.native_value)))
            self.coordinator.broadcast_delay = value
            self.async_write_ha_state()
