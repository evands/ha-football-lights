"""Sensors for Football Lights."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import FootballLightsCoordinator
from .entity import FootballLightsEntity
from .models import GameData, GameInfo, GamePhase, LightState, Side


@dataclass(frozen=True, kw_only=True)
class FootballSensorDescription(SensorEntityDescription):
    value_fn: Callable[[GameData, GameInfo], Any]
    side: Side | None = None


def _possession(data: GameData, info: GameInfo) -> str | None:
    if data.possession is None:
        return None
    return info.team(data.possession).abbreviation


def _last_play(data: GameData, info: GameInfo) -> str | None:
    text = data.snapshot.last_play_text
    return text[:255] if text else None


SENSORS: tuple[FootballSensorDescription, ...] = (
    FootballSensorDescription(
        key="game_status",
        device_class=SensorDeviceClass.ENUM,
        options=[p.value for p in GamePhase],
        value_fn=lambda d, i: d.snapshot.phase.value,
    ),
    FootballSensorDescription(
        key="lighting_state",
        device_class=SensorDeviceClass.ENUM,
        options=[s.value for s in LightState],
        value_fn=lambda d, i: d.state.value,
    ),
    FootballSensorDescription(key="possession", value_fn=_possession),
    FootballSensorDescription(
        key="home_score", side=Side.HOME, value_fn=lambda d, i: d.snapshot.home_score
    ),
    FootballSensorDescription(
        key="away_score", side=Side.AWAY, value_fn=lambda d, i: d.snapshot.away_score
    ),
    FootballSensorDescription(
        key="down_distance", value_fn=lambda d, i: d.snapshot.down_distance_text or None
    ),
    FootballSensorDescription(key="last_play", value_fn=_last_play),
    FootballSensorDescription(
        key="clock", value_fn=lambda d, i: d.snapshot.status_detail or None
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: Any,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator: FootballLightsCoordinator = entry.runtime_data
    async_add_entities(FootballSensor(coordinator, desc) for desc in SENSORS)


class FootballSensor(FootballLightsEntity, SensorEntity):
    entity_description: FootballSensorDescription

    def __init__(
        self, coordinator: FootballLightsCoordinator, description: FootballSensorDescription
    ) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description
        if description.side is not None:
            self._attr_translation_placeholders = {
                "team": coordinator.info.team(description.side).abbreviation
            }

    @property
    def native_value(self) -> Any:
        data = self.coordinator.data
        if data is None:
            return None
        return self.entity_description.value_fn(data, self.coordinator.info)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.key != "lighting_state":
            return None
        info = self.coordinator.info
        attrs: dict[str, Any] = {
            "home_team": info.home.name,
            "away_team": info.away.name,
        }
        data = self.coordinator.data
        if data is not None:
            snap = data.snapshot
            attrs.update(
                period=snap.period,
                clock=snap.clock,
                yard_line=snap.yard_line,
                down=snap.down,
                distance=snap.distance,
            )
        return attrs
