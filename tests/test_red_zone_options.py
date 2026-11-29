"""Red-zone boost options: boost_exclude_lights, red_zone_speed, red_zone_brightness_step.

LightDirector with a real hass and mocked services, as in ``test_director.py``.
Time is driven as in ``test_coordinator.py``: ``freezer`` from a whole second
plus ``async_fire_time_changed``. Under the freezer the loop clock is frozen
too, so the delayed brighten's ``asyncio.sleep(BOOST_SETTLE)`` and the colour
flash's per-second sleeps only advance when time is advanced here.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import entity_registry as er

from custom_components.football_lights import effects
from custom_components.football_lights.const import (
    BOOST_SETTLE,
    DOMAIN,
    HUE_BOOST_BRIGHTNESS,
)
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
AWAY_RGB = [0x03, 0x24, 0x4D]
AWAY_ALT_RGB = [0xF2, 0x65, 0x22]

#: Whole-second start, for the same reason as T0 in test_coordinator.py.
T0 = datetime(2026, 11, 29, 1, 0, 0, tzinfo=UTC)

HUE_SCENE = "scene.auburn_hue"  # away possession, a Hue scene -> boosted in the red zone
ROOM = "light.theater"  # Hue room group
ROOM_MEMBERS = {"light.a", "light.b", "light.bulb"}  # Hue exposes a set
BULB = "light.bulb"  # bare bulb: never brightened
ORIGINAL_SPEED = 0.4  # Hue scene entity's own speed attribute (0-1)

RZ = EngineOutput(LightState.AWAY_RED_ZONE)
AWAY = EngineOutput(LightState.AWAY_POSSESSION)


# --------------------------------------------------------------------- helpers
@pytest.fixture
def calls(hass: HomeAssistant) -> list[tuple[str, dict[str, Any]]]:
    """Ordered log of every light-related service call, across domains."""
    log: list[tuple[str, dict[str, Any]]] = []

    def _register(domain: str, service: str) -> None:
        async def _handler(call: ServiceCall) -> None:
            log.append((f"{domain}.{service}", dict(call.data)))

        hass.services.async_register(domain, service, _handler)

    for domain, service in (
        ("scene", "turn_on"),
        ("scene", "create"),
        ("hue", "activate_scene"),
        ("light", "turn_on"),
        ("script", "turn_on"),
    ):
        _register(domain, service)
    return log


def _of(calls, service: str) -> list[dict[str, Any]]:
    return [data for name, data in calls if name == service]


def _steps(calls) -> list[dict[str, Any]]:
    return [d for d in _of(calls, "light.turn_on") if "brightness_step_pct" in d]


def _ids(data: dict[str, Any]) -> set[str]:
    value = data["entity_id"]
    return {value} if isinstance(value, str) else set(value)


def _make(hass: HomeAssistant, **options) -> LightDirector:
    opts: dict[str, Any] = {
        "home_possession": "scene.bama",
        "away_possession": HUE_SCENE,
        "neutral": "scene.neutral",
        "effect_lights": [ROOM],
        "touchdown_duration": 5,
        "score_duration": 5,
        "auto_enable": False,
        "restore_after": False,
    }
    opts.update(options)
    opts = {k: v for k, v in opts.items() if v is not None}
    entry = MockConfigEntry(domain=DOMAIN, data={}, options=opts)
    entry.add_to_hass(hass)
    er.async_get(hass).async_get_or_create(
        "scene", "hue", "auburn-uid", suggested_object_id="auburn_hue"
    )
    hass.states.async_set(HUE_SCENE, "scening", {"speed": ORIGINAL_SPEED})
    hass.states.async_set(ROOM, "on", {"entity_id": set(ROOM_MEMBERS)})
    return LightDirector(hass, entry, INFO)


async def _settle(hass: HomeAssistant) -> None:
    for _ in range(5):
        await hass.async_block_till_done()
        for _ in range(5):
            await asyncio.sleep(0)


async def _advance(hass: HomeAssistant, freezer, seconds: float) -> None:
    """Advance the frozen clock in steps of at most one second, firing timers."""
    left = seconds
    while left > 0:
        step = min(1.0, left)
        freezer.tick(timedelta(seconds=step))
        async_fire_time_changed(hass)
        await _settle(hass)
        left -= step


async def _enabled(hass: HomeAssistant, freezer, **options) -> LightDirector:
    freezer.move_to(T0)
    d = _make(hass, **options)
    await d.async_set_enabled(True)
    await _settle(hass)
    return d


TD_AWAY = GameEvent(EventType.TOUCHDOWN, Side.AWAY, 0, 6, 0)


# ---------------------------------------------- 1. no excluded lights: one call
@pytest.mark.parametrize(("speed", "expected_speed"), [(None, 100), (60, 60), (0, None)])
async def test_boost_without_exclude_is_one_scene_call(
    hass: HomeAssistant, freezer, calls, speed, expected_speed
) -> None:
    d = await _enabled(hass, freezer, red_zone_speed=speed)
    await d.async_handle(RZ)
    await _settle(hass)
    await _advance(hass, freezer, BOOST_SETTLE + 3)

    expected: dict[str, Any] = {
        "entity_id": HUE_SCENE,
        "dynamic": True,
        "brightness": HUE_BOOST_BRIGHTNESS,
    }
    if expected_speed is not None:
        expected["speed"] = expected_speed
    assert _of(calls, "hue.activate_scene") == [expected]
    assert _of(calls, "light.turn_on") == []


# ------------------------------------ 2. excluded lights: scene, then delayed step
async def test_boost_with_exclude_steps_others_after_settle(
    hass: HomeAssistant, freezer, calls
) -> None:
    d = await _enabled(
        hass,
        freezer,
        effect_lights=[ROOM, "light.lamp"],
        boost_exclude_lights=[BULB],
        red_zone_speed=70,
        red_zone_brightness_step=35,
    )
    await d.async_handle(RZ)
    await _settle(hass)
    assert _of(calls, "hue.activate_scene") == [
        {"entity_id": HUE_SCENE, "dynamic": True, "speed": 70}
    ]
    assert _of(calls, "light.turn_on") == []

    # Checked 1 s before BOOST_SETTLE (2.5 s), not 0.5 s: async_fire_time_changed
    # fires handles up to 0.5 s early (harness artefact, see test_coordinator.py).
    await _advance(hass, freezer, 1.5)
    assert _of(calls, "light.turn_on") == []

    await _advance(hass, freezer, 1.5)
    lights = _of(calls, "light.turn_on")
    assert len(lights) == 1
    assert lights[0]["brightness_step_pct"] == 35
    assert set(lights[0]) == {"entity_id", "brightness_step_pct"}
    # Room expanded to its members, the excluded bulb removed, the plain light kept.
    assert _ids(lights[0]) == {"light.a", "light.b", "light.lamp"}

    await _advance(hass, freezer, 10)
    assert len(_of(calls, "light.turn_on")) == 1
    assert all(BULB not in _ids(c) for c in _of(calls, "light.turn_on"))


async def test_boost_with_exclude_step_zero_never_brightens(
    hass: HomeAssistant, freezer, calls
) -> None:
    d = await _enabled(
        hass, freezer, boost_exclude_lights=[BULB], red_zone_brightness_step=0
    )
    await d.async_handle(RZ)
    await _advance(hass, freezer, BOOST_SETTLE + 3)
    hue = _of(calls, "hue.activate_scene")
    assert len(hue) == 1 and "brightness" not in hue[0]
    assert _of(calls, "light.turn_on") == []


async def test_boost_with_exclude_default_step(hass: HomeAssistant, freezer, calls) -> None:
    d = await _enabled(hass, freezer, boost_exclude_lights=[BULB])
    await d.async_handle(RZ)
    await _advance(hass, freezer, BOOST_SETTLE + 1)
    steps = _steps(calls)
    assert len(steps) == 1 and steps[0]["brightness_step_pct"] == 20
    assert _ids(steps[0]) == {"light.a", "light.b"}


# ----------------------------------------- 3. the delayed brighten is cancelled
async def test_brighten_cancelled_when_leaving_red_zone(
    hass: HomeAssistant, freezer, calls
) -> None:
    d = await _enabled(hass, freezer, boost_exclude_lights=[BULB])
    await d.async_handle(RZ)
    await _advance(hass, freezer, 1)
    await d.async_handle(AWAY)
    await _advance(hass, freezer, BOOST_SETTLE + 3)
    assert _steps(calls) == []
    assert d._brighten_task is None


async def test_brighten_cancelled_when_leaving_red_zone_to_unmapped_state(
    hass: HomeAssistant, freezer, calls
) -> None:
    d = await _enabled(hass, freezer, boost_exclude_lights=[BULB], neutral=None)
    await d.async_handle(RZ)
    await _advance(hass, freezer, 1)
    await d.async_handle(EngineOutput(LightState.NEUTRAL))  # no neutral slot configured
    await _advance(hass, freezer, BOOST_SETTLE + 3)
    assert _steps(calls) == []


async def test_brighten_cancelled_by_celebration(hass: HomeAssistant, freezer, calls) -> None:
    d = await _enabled(hass, freezer, boost_exclude_lights=[BULB], touchdown_duration=5)
    await d.async_handle(RZ)
    await _advance(hass, freezer, 1)
    await d.async_handle(EngineOutput(LightState.AWAY_RED_ZONE, (TD_AWAY,)))
    await _settle(hass)
    # Through the whole celebration (and past the original fire time): no step.
    for _ in range(5):
        await _advance(hass, freezer, 1)
        assert _steps(calls) == []
    # Celebration over: the boosted base is re-applied and its own brighten
    # follows BOOST_SETTLE later, after every flash call.
    await _advance(hass, freezer, BOOST_SETTLE + 2)
    assert d._celebration is None
    steps = _steps(calls)
    assert len(steps) == 1
    names = [n for n, _ in calls]
    step_index = next(i for i, (_, data) in enumerate(calls) if "brightness_step_pct" in data)
    last_flash = max(i for i, (_, data) in enumerate(calls) if "rgb_color" in data)
    assert step_index > last_flash
    assert names[step_index - 1] == "hue.activate_scene"


async def test_brighten_does_not_fire_during_celebration(
    hass: HomeAssistant, freezer, calls
) -> None:
    """A brighten scheduled while a celebration is already running stays quiet."""
    freezer.move_to(T0)
    d = _make(hass, boost_exclude_lights=[BULB], touchdown_duration=10)
    # Light control off: a simulated celebration runs, the state is remembered.
    await d.async_simulate("away_touchdown")
    await d.async_handle(RZ)
    await _settle(hass)
    assert d._celebration is not None
    # Switching control on mid-celebration applies the boosted base (scheduling
    # a brighten) without cancelling the celebration.
    await d.async_set_enabled(True)
    await _settle(hass)
    assert d._celebration is not None
    await _advance(hass, freezer, BOOST_SETTLE + 2)
    assert d._celebration is not None
    assert _steps(calls) == []


async def test_brighten_cancelled_when_control_switched_off(
    hass: HomeAssistant, freezer, calls
) -> None:
    d = await _enabled(hass, freezer, boost_exclude_lights=[BULB])
    await d.async_handle(RZ)
    await _advance(hass, freezer, 1)
    task = d._brighten_task
    assert task is not None
    await d.async_set_enabled(False)
    await _advance(hass, freezer, BOOST_SETTLE + 3)
    assert _steps(calls) == []
    assert d._brighten_task is None and task.done()


@pytest.mark.parametrize("keep", [False, True])
async def test_brighten_cancelled_on_shutdown(
    hass: HomeAssistant, freezer, calls, keep: bool
) -> None:
    """Unload (keep=False) and options reload (keep=True) both go through async_shutdown."""
    d = await _enabled(hass, freezer, boost_exclude_lights=[BULB])
    await d.async_handle(RZ)
    await _advance(hass, freezer, 1)
    task = d._brighten_task
    assert task is not None
    await d.async_shutdown(keep=keep)
    await _advance(hass, freezer, BOOST_SETTLE + 3)
    assert _steps(calls) == []
    assert task.done()


# ------------------------------------------------------- 4. scene speed restore
@pytest.mark.parametrize("exclude", [None, [BULB]])
async def test_speed_restored_after_boost(
    hass: HomeAssistant, freezer, calls, exclude
) -> None:
    d = await _enabled(hass, freezer, red_zone_speed=70, boost_exclude_lights=exclude)
    await d.async_handle(RZ)
    await _advance(hass, freezer, BOOST_SETTLE + 1)
    await d.async_handle(AWAY)
    await _settle(hass)
    hue = _of(calls, "hue.activate_scene")
    assert len(hue) == 2
    assert hue[0]["speed"] == 70
    assert hue[1] == {
        "entity_id": HUE_SCENE,
        "dynamic": True,
        "speed": round(ORIGINAL_SPEED * 100),
    }


@pytest.mark.parametrize("exclude", [None, [BULB]])
async def test_speed_zero_never_sends_speed(
    hass: HomeAssistant, freezer, calls, exclude
) -> None:
    d = await _enabled(hass, freezer, red_zone_speed=0, boost_exclude_lights=exclude)
    await d.async_handle(RZ)
    await _advance(hass, freezer, BOOST_SETTLE + 1)
    await d.async_handle(AWAY)
    await _settle(hass)
    await d.async_handle(RZ)
    await _advance(hass, freezer, 1)
    await d.async_set_enabled(False)  # would restore a saved speed
    await _settle(hass)
    hue = _of(calls, "hue.activate_scene")
    assert len(hue) == 3
    assert all("speed" not in data for data in hue)
    assert d._hue_speed == {}


# ---------------------------------------------------------- 5. colour flash
async def test_flash_with_exclude_brightens_only_others_once(
    hass: HomeAssistant, freezer, calls
) -> None:
    d = await _enabled(
        hass, freezer, boost_exclude_lights=[BULB], touchdown_duration=3, away_possession=None
    )
    await d.async_handle(EngineOutput(LightState.NEUTRAL, (TD_AWAY,)))
    await _settle(hass)
    await _advance(hass, freezer, 4)
    assert d._celebration is None

    lights = _of(calls, "light.turn_on")
    first, frames = lights[0], lights[1:]
    assert _ids(first) == {"light.a", "light.b"}
    assert first["brightness"] == 255
    assert len(frames) == 3
    for i, frame in enumerate(frames):
        assert frame["entity_id"] == [ROOM]
        assert frame["rgb_color"] == (AWAY_RGB if i % 2 == 0 else AWAY_ALT_RGB)
        assert "brightness" not in frame
    for data in lights:
        if "brightness" in data or "brightness_step_pct" in data:
            assert BULB not in _ids(data)


async def test_flash_without_exclude_keeps_full_brightness(
    hass: HomeAssistant, freezer, calls
) -> None:
    d = await _enabled(hass, freezer, touchdown_duration=3, away_possession=None)
    await d.async_handle(EngineOutput(LightState.NEUTRAL, (TD_AWAY,)))
    await _settle(hass)
    await _advance(hass, freezer, 4)

    frames = _of(calls, "light.turn_on")
    assert len(frames) == 3
    for i, frame in enumerate(frames):
        assert frame["entity_id"] == [ROOM]
        assert frame["rgb_color"] == (AWAY_RGB if i % 2 == 0 else AWAY_ALT_RGB)
        assert frame["brightness"] == 255


async def _flash(hass, freezer, bright_ids, primary, alt, duration=3) -> None:
    freezer.move_to(T0)
    # Background task: block_till_done must not wait on it (it sleeps on the frozen clock).
    task = hass.async_create_background_task(
        effects.async_color_flash(hass, [ROOM], primary, alt, duration, bright_ids=bright_ids),
        "test colour flash",
    )
    await _settle(hass)
    await _advance(hass, freezer, duration + 1)
    assert task.done()


async def test_flash_all_excluded_makes_no_brightening_call(
    hass: HomeAssistant, freezer, calls
) -> None:
    await _flash(hass, freezer, [], "03244d", "f26522")
    frames = _of(calls, "light.turn_on")
    assert len(frames) == 3
    assert all("brightness" not in f and f["entity_id"] == [ROOM] for f in frames)


async def test_flash_with_exclude_single_colour_pulses_only_bright_lights(
    hass: HomeAssistant, freezer, calls
) -> None:
    # With one colour the flash is a brightness pulse, so it runs on the lights
    # that may be brightened and never on the room group (which holds the
    # excluded bulbs).
    await _flash(hass, freezer, ["light.a", "light.b"], None, None)
    flashes = _of(calls, "light.turn_on")
    assert flashes
    assert all(f["entity_id"] == ["light.a", "light.b"] for f in flashes)
    assert all("brightness" in f for f in flashes)


# ------------------------------------------- still scenes, motion only in the red zone
async def test_dynamic_scenes_off_plain_is_still_and_red_zone_moves(
    hass: HomeAssistant, freezer, calls
) -> None:
    d = await _enabled(hass, freezer, dynamic_scenes=False, red_zone_speed=70)
    await d.async_handle(AWAY)
    await _settle(hass)
    assert _of(calls, "hue.activate_scene")[-1] == {"entity_id": HUE_SCENE, "dynamic": False}

    await d.async_handle(RZ)
    await _settle(hass)
    boost = _of(calls, "hue.activate_scene")[-1]
    assert boost["dynamic"] is True and boost["speed"] == 70

    # Leaving the red zone stops the motion and puts the scene's own speed back.
    await d.async_handle(AWAY)
    await _settle(hass)
    assert _of(calls, "hue.activate_scene")[-1] == {
        "entity_id": HUE_SCENE,
        "dynamic": False,
        "speed": round(ORIGINAL_SPEED * 100),
    }


async def test_dynamic_scenes_default_keeps_plain_scenes_moving(
    hass: HomeAssistant, freezer, calls
) -> None:
    d = await _enabled(hass, freezer)
    await d.async_handle(AWAY)
    await _settle(hass)
    assert _of(calls, "hue.activate_scene")[-1] == {"entity_id": HUE_SCENE, "dynamic": True}


# ----------------------------------------------------- field goals can be held back
async def test_field_goal_delay_holds_the_flash_but_not_touchdowns(
    hass: HomeAssistant, freezer, calls
) -> None:
    from custom_components.football_lights.models import EventType, GameEvent, Side

    d = await _enabled(hass, freezer, field_goal_delay=6)
    await d.async_handle(AWAY)
    await _settle(hass)
    calls.clear()

    fg = EngineOutput(
        LightState.AWAY_POSSESSION, (GameEvent(EventType.FIELD_GOAL, Side.AWAY, 3),)
    )
    await d.async_handle(fg)
    await _settle(hass)
    await _advance(hass, freezer, 4)
    assert _of(calls, "light.turn_on") == []  # still holding
    await _advance(hass, freezer, 4)
    assert _of(calls, "light.turn_on")  # the flash has started

    # Let it finish, then a touchdown flashes at once.
    await _advance(hass, freezer, 8)
    calls.clear()
    td = EngineOutput(
        LightState.AWAY_POSSESSION, (GameEvent(EventType.TOUCHDOWN, Side.AWAY, 6),)
    )
    await d.async_handle(td)
    await _settle(hass)
    await _advance(hass, freezer, 1)
    assert _of(calls, "light.turn_on")
