"""LightDirector tests with a real hass and mocked services."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_mock_service,
)

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.football_lights.const import DOMAIN
from custom_components.football_lights.director import LightDirector
from custom_components.football_lights.models import (
    EngineOutput,
    EventType,
    GameEvent,
    GameInfo,
    LightState,
    Side,
    Team,
)

pytestmark = pytest.mark.usefixtures("enable_custom_integrations")

INFO = GameInfo(
    event_id="401856757",
    league="college-football",
    name="Auburn Tigers at Alabama Crimson Tide",
    short_name="AUB @ ALA",
    start=datetime(2026, 11, 29, 0, 30, tzinfo=UTC),
    home=Team("333", "ALA", "Alabama Crimson Tide", "Alabama", "9e1b32", "ffffff"),
    away=Team("2", "AUB", "Auburn Tigers", "Auburn", "03244d", "f26522"),
)


def _eid(call) -> str:
    value = call.data["entity_id"]
    return value[0] if isinstance(value, list) else value


def _make(hass: HomeAssistant, **options) -> LightDirector:
    opts = {
        "home_possession": "scene.bama",
        "away_possession": "scene.auburn_hue",
        "neutral": "scene.neutral",
        "touchdown_duration": 0.05,
        "score_duration": 0.05,
        "auto_enable": False,
        "restore_after": False,
    }
    opts.update(options)
    entry = MockConfigEntry(domain=DOMAIN, data={}, options=opts)
    entry.add_to_hass(hass)
    er.async_get(hass).async_get_or_create(
        "scene", "hue", "auburn-uid", suggested_object_id="auburn_hue"
    )
    return LightDirector(hass, entry, INFO)


@pytest.fixture
def calls(hass: HomeAssistant):
    return {
        "scene": async_mock_service(hass, "scene", "turn_on"),
        "hue": async_mock_service(hass, "hue", "activate_scene"),
        "light": async_mock_service(hass, "light", "turn_on"),
        "create": async_mock_service(hass, "scene", "create"),
        "script": async_mock_service(hass, "script", "turn_on"),
    }


async def test_state_change_activates_slot(hass: HomeAssistant, calls) -> None:
    d = _make(hass)
    await d.async_set_enabled(True)
    await d.async_handle(EngineOutput(LightState.HOME_POSSESSION))
    await hass.async_block_till_done()
    assert [_eid(c) for c in calls["scene"]] == ["scene.bama"]

    # Same state again: no re-activation.
    await d.async_handle(EngineOutput(LightState.HOME_POSSESSION))
    await hass.async_block_till_done()
    assert len(calls["scene"]) == 1

    # Hue scene goes through hue.activate_scene with dynamic.
    await d.async_handle(EngineOutput(LightState.AWAY_POSSESSION))
    await hass.async_block_till_done()
    assert calls["hue"][-1].data == {"entity_id": "scene.auburn_hue", "dynamic": True}


async def test_red_zone_fallback_and_boost(hass: HomeAssistant, calls) -> None:
    d = _make(hass)
    await d.async_set_enabled(True)
    # Home red zone unset, home possession not Hue -> plain possession scene.
    await d.async_handle(EngineOutput(LightState.HOME_RED_ZONE))
    await hass.async_block_till_done()
    assert _eid(calls["scene"][-1]) == "scene.bama"
    assert not calls["hue"]

    # Away red zone unset, possession is Hue -> boosted.
    await d.async_handle(EngineOutput(LightState.AWAY_RED_ZONE))
    await hass.async_block_till_done()
    data = calls["hue"][-1].data
    assert data["speed"] == 100 and data["brightness"] == 255 and data["dynamic"] is True

    # Leaving the red zone re-activates the plain scene.
    await d.async_handle(EngineOutput(LightState.AWAY_POSSESSION))
    await hass.async_block_till_done()
    assert len(calls["hue"]) == 2
    assert "brightness" not in calls["hue"][-1].data


async def test_red_zone_slot_wins(hass: HomeAssistant, calls) -> None:
    d = _make(hass, away_red_zone="scene.auburn_rz")
    await d.async_set_enabled(True)
    await d.async_handle(EngineOutput(LightState.AWAY_RED_ZONE))
    await hass.async_block_till_done()
    assert _eid(calls["scene"][-1]) == "scene.auburn_rz"


async def test_celebration_then_back_to_base(hass: HomeAssistant, calls) -> None:
    d = _make(hass, effect_lights=["light.theater"])
    await d.async_set_enabled(True)
    await d.async_handle(EngineOutput(LightState.HOME_POSSESSION))
    await hass.async_block_till_done()
    assert len(calls["scene"]) == 1

    td = GameEvent(EventType.TOUCHDOWN, Side.HOME, 6, 7, 0)
    await d.async_handle(EngineOutput(LightState.NEUTRAL, (td,)))
    await asyncio.sleep(0.2)
    await hass.async_block_till_done()
    # No touchdown slot -> colour flash on effect lights.
    assert calls["light"]
    assert calls["light"][0].data["rgb_color"] == [0x9E, 0x1B, 0x32]
    assert _eid(calls["light"][0]) == "light.theater"
    # Afterwards the base state (neutral, changed during the celebration) is applied.
    assert _eid(calls["scene"][-1]) == "scene.neutral"


async def test_celebration_reapplies_unchanged_base(hass: HomeAssistant, calls) -> None:
    d = _make(hass, home_touchdown="scene.bama_td")
    await d.async_set_enabled(True)
    await d.async_handle(EngineOutput(LightState.HOME_POSSESSION))
    td = GameEvent(EventType.TOUCHDOWN, Side.HOME, 6, 7, 0)
    await d.async_handle(EngineOutput(LightState.HOME_POSSESSION, (td,)))
    await asyncio.sleep(0.2)
    await hass.async_block_till_done()
    assert [_eid(c) for c in calls["scene"]] == [
        "scene.bama",
        "scene.bama_td",
        "scene.bama",
    ]


async def test_disabled_makes_no_calls(hass: HomeAssistant, calls) -> None:
    d = _make(hass, effect_lights=["light.theater"])
    td = GameEvent(EventType.TOUCHDOWN, Side.HOME, 6, 7, 0)
    await d.async_handle(EngineOutput(LightState.HOME_POSSESSION))
    await d.async_handle(EngineOutput(LightState.HOME_RED_ZONE, (td,)))
    await asyncio.sleep(0.2)
    await hass.async_block_till_done()
    assert not any(calls[k] for k in calls)


async def test_simulate_ignores_enabled(hass: HomeAssistant, calls) -> None:
    d = _make(hass, home_touchdown="scene.bama_td")
    await d.async_handle(EngineOutput(LightState.HOME_POSSESSION))
    await d.async_simulate("home_touchdown")
    await asyncio.sleep(0.2)
    await hass.async_block_till_done()
    assert [_eid(c) for c in calls["scene"]] == ["scene.bama_td", "scene.bama"]
    await d.async_simulate("neutral")
    await hass.async_block_till_done()
    assert _eid(calls["scene"][-1]) == "scene.neutral"


async def test_auto_enable_snapshot_and_restore(hass: HomeAssistant, calls) -> None:
    hass.states.async_set("light.theater", "on", {"entity_id": ["light.a", "light.b"]})
    d = _make(hass, auto_enable=True, restore_after=True, effect_lights=["light.theater"])
    await d.async_handle(EngineOutput(LightState.NEUTRAL, (GameEvent(EventType.GAME_START),)))
    await hass.async_block_till_done()
    assert d.enabled
    create = calls["create"][0].data
    assert create["snapshot_entities"] == ["light.a", "light.b"]
    assert create["scene_id"] == f"football_lights_restore_{d.entry.entry_id.lower()}"
    await d.async_set_enabled(False)
    await hass.async_block_till_done()
    assert _eid(calls["scene"][-1]) == f"scene.{create['scene_id']}"


async def test_entry_setup_service_unload(hass: HomeAssistant, calls) -> None:
    """Full setup from the live fixture, simulate service validation, unload."""
    import json
    from pathlib import Path
    from unittest.mock import patch

    from homeassistant.exceptions import ServiceValidationError
    from homeassistant.setup import async_setup_component

    event = json.loads((Path(__file__).parent / "fixtures" / "event_live.json").read_text())
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"league": "college-football", "event_id": INFO.event_id, "game": INFO.to_dict()},
        options={"auto_enable": False},
    )
    entry.add_to_hass(hass)
    with patch(
        "custom_components.football_lights.espn.EspnClient.fetch_event",
        return_value=event,
    ):
        assert await async_setup_component(hass, DOMAIN, {})
        await hass.async_block_till_done()
        coordinator = entry.runtime_data
        assert coordinator.data is not None
        with pytest.raises(ServiceValidationError):
            await hass.services.async_call(
                DOMAIN, "simulate", {"config_entry_id": "nope", "kind": "neutral"}, blocking=True
            )
        with pytest.raises(ServiceValidationError):
            await hass.services.async_call(
                DOMAIN,
                "simulate",
                {"config_entry_id": entry.entry_id, "kind": "bogus"},
                blocking=True,
            )
        await hass.services.async_call(
            DOMAIN,
            "simulate",
            {"config_entry_id": entry.entry_id, "kind": "home_touchdown"},
            blocking=True,
        )
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
