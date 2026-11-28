"""Game event entity for Football Lights."""

from __future__ import annotations

from typing import Any

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import FootballLightsCoordinator
from .entity import FootballLightsEntity
from .models import EventType, GameEvent


async def async_setup_entry(
    hass: HomeAssistant,
    entry: Any,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator: FootballLightsCoordinator = entry.runtime_data
    async_add_entities([GameEventEntity(coordinator)])


class GameEventEntity(FootballLightsEntity, EventEntity):
    _attr_event_types = [t.value for t in EventType]

    def __init__(self, coordinator: FootballLightsCoordinator) -> None:
        super().__init__(coordinator, "game_event")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_add_event_listener(self._handle_game_event)
        )

    @callback
    def _handle_game_event(self, event: GameEvent) -> None:
        info = self.coordinator.info
        team = info.team(event.side) if event.side is not None else None
        self._trigger_event(
            event.type.value,
            {
                "side": event.side.value if event.side is not None else None,
                "team": team.name if team is not None else None,
                "team_abbreviation": team.abbreviation if team is not None else None,
                "points": event.points,
                "home_score": event.home_score,
                "away_score": event.away_score,
                "text": event.text,
            },
        )
        self.async_write_ha_state()
