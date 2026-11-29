"""End-to-end coordinator tests: real hass, real config entry, ESPN mocked.

Time is driven with ``freezer`` + ``async_fire_time_changed``. Under the
freezer the event loop clock is frozen too, so the colour flash's
``asyncio.sleep`` only advances when time is advanced here.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import entity_registry as er

from custom_components.football_lights import coordinator as coordinator_module
from custom_components.football_lights.const import (
    LIVE_POLL_INTERVAL,
    DOMAIN,
    HUE_BOOST_BRIGHTNESS,
    HUE_BOOST_SPEED,
    POLL_FAR_PREGAME,
    POLL_PREGAME,
)
from custom_components.football_lights.espn import (
    EspnClient,
    parse_game_info,
    parse_snapshot,
)
from custom_components.football_lights.models import EventType, LightState

pytestmark = pytest.mark.usefixtures("enable_custom_integrations")

LEAGUE = "college-football"
FIXTURES = Path(__file__).parent / "fixtures"
RECORDING = FIXTURES / "recordings" / "401862843.jsonl"

HOME_SCENE = "scene.unt_home"
AWAY_SCENE = "scene.uab_away"
HOME_RZ_SCENE = "scene.unt_red_zone"
ROOM = "light.room"
TD_DURATION = 3  # seconds; frames at +0, +1, +2, base re-applied at +3


def _read_recording(path: Path) -> list[tuple[float, dict]]:
    """``{"t", "event"}`` per line; tolerate a partial last line (live recorder)."""
    rows: list[tuple[float, dict]] = []
    with path.open() as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict) and isinstance(obj.get("event"), dict):
                rows.append((float(obj.get("t", 0)), obj["event"]))
    return rows


ROWS = _read_recording(RECORDING)
# Index -> what the recording shows (see tools/replay.py):
# 0 home possession, 1 red zone enter, 2 touchdown (still red zone),
# 3 red zone exit (home possession), 4 extra point, 5-6 nothing, 7 possession -> away
PAYLOADS = [ev for _, ev in ROWS[:8]]
# Start the frozen clock on a whole second (the recording's first t is
# ...715.6). DataUpdateCoordinator schedules the next poll at
# int(loop.time()) + stagger + interval, and async_fire_time_changed fires
# handles up to 0.5 s early; from a fractional start an early fire gets
# truncated to the previous second and the observed cadence becomes 4 s
# instead of 5 whenever the stagger is < 0.1 s. Production never fires early,
# so this is a harness artefact, not product behaviour.
T0 = datetime.fromtimestamp(int(ROWS[0][0]), UTC)
INFO = parse_game_info(PAYLOADS[0], LEAGUE)


# --------------------------------------------------------------------- helpers
class Feed:
    """What the patched ``EspnClient.fetch_event`` returns, and how often it ran."""

    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.calls = 0

    async def fetch(self, _client: EspnClient, league: str, event_id: str) -> dict:
        self.calls += 1
        return self.payload


@pytest.fixture
def feed():
    f = Feed(PAYLOADS[0])

    async def _fetch(self, league, event_id):
        return await f.fetch(self, league, event_id)

    with patch.object(EspnClient, "fetch_event", _fetch):
        yield f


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


def _eid(data: dict[str, Any]) -> str | list[str]:
    return data.get("entity_id")


async def _settle(hass: HomeAssistant) -> None:
    # Coordinator refreshes and releases run as entry background tasks, which
    # plain block_till_done does not wait for; a celebration sleeping on the
    # frozen clock would make wait_background_tasks=True hang, so spin instead.
    for _ in range(5):
        await hass.async_block_till_done()
        for _ in range(5):
            await asyncio.sleep(0)


async def _advance(hass: HomeAssistant, freezer, seconds: int, each=None) -> None:
    """Advance the frozen clock one second at a time, firing timers."""
    for _ in range(seconds):
        freezer.tick(timedelta(seconds=1))
        async_fire_time_changed(hass)
        await _settle(hass)
        if each is not None:
            each()


async def _setup(hass: HomeAssistant, payload: dict, options: dict) -> MockConfigEntry:
    info = parse_game_info(payload, LEAGUE)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=info.name,
        unique_id=f"{LEAGUE}_{info.event_id}",
        data={"league": LEAGUE, "event_id": info.event_id, "game": info.to_dict()},
        options=options,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await _settle(hass)
    assert entry.state is ConfigEntryState.LOADED
    return entry


def _entity_id(hass: HomeAssistant, entry: MockConfigEntry, platform: str, key: str) -> str:
    eid = er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{entry.entry_id}_{key}")
    assert eid is not None, key
    return eid


def _restore_scene(entry: MockConfigEntry) -> str:
    return f"scene.football_lights_restore_{entry.entry_id.lower()}"


def _base_options(**extra) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "home_possession": HOME_SCENE,
        "away_possession": AWAY_SCENE,
        "effect_lights": [ROOM],
        "touchdown_duration": TD_DURATION,
        "broadcast_delay": 0,
    }
    opts.update(extra)
    return opts


def _rgb(hex_: str) -> list[int]:
    return [int(hex_[i : i + 2], 16) for i in (0, 2, 4)]


async def _unload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await _settle(hass)


# ------------------------------------------------------- 1. replay a real game
def test_recording_has_expected_shape() -> None:
    assert len(ROWS) >= 18
    assert INFO.home.abbreviation == "UNT" and INFO.away.abbreviation == "UAB"
    assert INFO.home.color and INFO.home.alt_color


@pytest.mark.parametrize("variant", ["hue", "plain", "plain_rz_slot"])
async def test_replay_recording_end_to_end(
    hass: HomeAssistant, freezer, feed: Feed, calls, variant: str
) -> None:
    freezer.move_to(T0)
    extra: dict[str, Any] = {}
    if variant == "plain_rz_slot":
        extra["home_red_zone"] = HOME_RZ_SCENE
    if variant == "hue":
        reg = er.async_get(hass)
        reg.async_get_or_create("scene", "hue", "unt-uid", suggested_object_id="unt_home")
        reg.async_get_or_create("scene", "hue", "uab-uid", suggested_object_id="uab_away")
        # Hue scene entities report speed 0-1; the boost must put this back.
        hass.states.async_set(HOME_SCENE, "2026-11-28T00:00:00+00:00", {"speed": 0.5})
        hass.states.async_set(AWAY_SCENE, "2026-11-28T00:00:00+00:00", {"speed": 0.25})
    hue = variant == "hue"

    def home(boost: bool = False, speed: int | None = None):
        if hue:
            data: dict[str, Any] = {"entity_id": HOME_SCENE, "dynamic": True}
            if boost:
                data.update(speed=HUE_BOOST_SPEED, brightness=HUE_BOOST_BRIGHTNESS)
            elif speed is not None:
                data["speed"] = speed
            return ("hue.activate_scene", data)
        return ("scene.turn_on", {"entity_id": HOME_SCENE})

    def away():
        if hue:
            return ("hue.activate_scene", {"entity_id": AWAY_SCENE, "dynamic": True})
        return ("scene.turn_on", {"entity_id": AWAY_SCENE})

    def red_zone():
        if variant == "plain_rz_slot":
            return [("scene.turn_on", {"entity_id": HOME_RZ_SCENE})]
        if hue:
            return [home(boost=True)]
        return []  # falls back to the possession scene already showing

    entry = await _setup(hass, PAYLOADS[0], _base_options(**extra))
    coordinator = entry.runtime_data
    switch = _entity_id(hass, entry, "switch", "light_control")
    lighting = _entity_id(hass, entry, "sensor", "lighting_state")
    events: list[EventType] = []
    coordinator.async_add_event_listener(lambda ev: events.append(ev.type))
    interval = LIVE_POLL_INTERVAL

    # First data, game already in progress: auto-enable, snapshot, home scene.
    assert feed.calls == 1
    assert coordinator.update_interval == timedelta(seconds=interval)
    assert coordinator.director.enabled
    assert hass.states.get(switch).state == "on"
    assert hass.states.get(lighting).state == LightState.HOME_POSSESSION
    assert calls == [
        ("scene.create", {"scene_id": _restore_scene(entry).split(".", 1)[1], "snapshot_entities": [ROOM]}),
        home(),
    ]
    calls.clear()

    async def poll(i: int) -> None:
        """Advance until the next scheduled poll (at most one interval)."""
        feed.payload = PAYLOADS[i]
        before = feed.calls
        for _ in range(interval):
            await _advance(hass, freezer, 1)
            if feed.calls != before:
                break
        assert feed.calls == before + 1, f"payload {i} not polled"

    # 1: red zone entry.
    await poll(1)
    assert hass.states.get(lighting).state == LightState.HOME_RED_ZONE
    assert calls == red_zone()
    calls.clear()

    # 2: touchdown. Colour flash on the effect light in the home team's colours,
    # one call per second, then the (unchanged, red-zone) base is re-applied.
    events.clear()
    await poll(2)
    assert EventType.TOUCHDOWN in events
    assert coordinator.director._celebration is not None
    await _advance(hass, freezer, TD_DURATION)
    flashes = [d for s, d in calls if s == "light.turn_on"]
    assert len(flashes) == TD_DURATION
    assert all(_eid(d) == [ROOM] for d in flashes)
    assert [d["rgb_color"] for d in flashes] == [
        _rgb(INFO.home.color),
        _rgb(INFO.home.alt_color),
        _rgb(INFO.home.color),
    ]
    # Nothing but the flash until it ends; then exactly the base scene.
    non_flash = [c for c in calls if c[0] != "light.turn_on"]
    assert calls[: TD_DURATION] == [("light.turn_on", d) for d in flashes]
    if variant == "plain_rz_slot":
        assert non_flash == [("scene.turn_on", {"entity_id": HOME_RZ_SCENE})]
    elif hue:
        assert non_flash == [home(boost=True)]
    else:
        assert non_flash == [home()]
    assert coordinator.director._celebration is None
    calls.clear()

    # 3: red zone exit -> plain home scene (Hue: original speed restored).
    await poll(3)
    assert hass.states.get(lighting).state == LightState.HOME_POSSESSION
    if hue:
        assert calls == [home(speed=50)]
    elif variant == "plain_rz_slot":
        assert calls == [home()]
    else:
        assert calls == []  # already showing the home scene
    calls.clear()

    # 4: extra point -> event, but no celebration and no light calls.
    events.clear()
    await poll(4)
    assert EventType.EXTRA_POINT in events
    assert calls == []
    assert coordinator.director._celebration is None

    # 5, 6: nothing happens.
    await poll(5)
    await poll(6)
    assert calls == []

    # 7: possession change -> away scene.
    events.clear()
    await poll(7)
    assert EventType.POSSESSION_CHANGE in events
    assert hass.states.get(lighting).state == LightState.AWAY_POSSESSION
    assert calls == [away()]
    calls.clear()

    await _unload(hass, entry)
    # Unload restores the snapshot (and, Hue, nothing boosted is showing).
    assert calls == [("scene.turn_on", {"entity_id": _restore_scene(entry)})]


# ------------------------------------------------------- 2. broadcast delay
def _record_releases(coordinator, clock: list[int]) -> list[tuple[int, Any]]:
    """Wrap engine.update to log (seconds since start, snapshot) per release."""
    released: list[tuple[int, Any]] = []
    orig = coordinator.engine.update

    def _update(snap, now):
        released.append((clock[0], snap))
        return orig(snap, now)

    coordinator.engine.update = _update
    return released


# 30 s is the requested case. 32 s puts releases off the 5 s poll grid, which is
# what catches a release that reschedules (pushes back) the next poll.
@pytest.mark.parametrize("delay", [30, 32])
async def test_broadcast_delay_holds_and_releases_in_order(
    hass: HomeAssistant, freezer, feed: Feed, calls, delay: int, monkeypatch
) -> None:
    # This test scripts an exact tick-by-tick timeline for a 5 s poll.
    monkeypatch.setattr(coordinator_module, "LIVE_POLL_INTERVAL", 5)
    freezer.move_to(T0)
    opts = _base_options(home_red_zone=HOME_RZ_SCENE, broadcast_delay=delay, effect_lights=[])
    entry = await _setup(hass, PAYLOADS[0], opts)
    coordinator = entry.runtime_data
    coordinator.broadcast_delay = delay
    lighting = _entity_id(hass, entry, "sensor", "lighting_state")
    home_score = _entity_id(hass, entry, "sensor", "home_score")
    clock = [0]
    released = _record_releases(coordinator, clock)
    events: list[tuple[int, EventType]] = []
    coordinator.async_add_event_listener(lambda ev: events.append((clock[0], ev.type)))

    # Polled once at setup, but nothing released yet.
    assert feed.calls == 1
    assert coordinator.data is None
    assert coordinator.director._state is None
    assert len(coordinator._timers) == 1
    assert hass.states.get(lighting).state in ("unknown", "unavailable")
    assert calls == []

    polls_at: list[int] = []
    last = [feed.calls]
    # Payload per poll: 0 at setup, then 1, 2, 3, then 3 again for every later poll.
    upcoming = [2, 3]
    feed.payload = PAYLOADS[1]

    for _ in range(60):
        clock[0] += 1  # seconds since setup; releases log this value
        freezer.tick(timedelta(seconds=1))
        async_fire_time_changed(hass)
        await _settle(hass)
        if feed.calls != last[0]:
            polls_at.append(clock[0])
            last[0] = feed.calls
            feed.payload = PAYLOADS[upcoming.pop(0)] if upcoming else PAYLOADS[3]
        if clock[0] < delay:
            assert coordinator.data is None, clock[0]
            assert coordinator.director._state is None, clock[0]
            assert calls == [], clock[0]
            assert hass.states.get(lighting).state in ("unknown", "unavailable")

    # Polling kept its normal in-progress interval while releases were pending.
    assert polls_at == list(range(5, 61, 5)), polls_at
    assert feed.calls == 1 + 12
    assert coordinator.update_interval == timedelta(seconds=5)

    # Each poll released exactly `delay` s later, in order, no drops or duplicates.
    n = len(range(delay, 61, 5))
    expected_snaps = [parse_snapshot(PAYLOADS[min(k, 3)], INFO) for k in range(n)]
    assert [t for t, _ in released] == [delay + 5 * k for k in range(n)]
    assert [s for _, s in released] == expected_snaps

    # Entities and director only moved when the release happened.
    assert (delay + 5, EventType.RED_ZONE_ENTER) in events
    assert (delay + 10, EventType.TOUCHDOWN) in events
    assert (delay + 15, EventType.RED_ZONE_EXIT) in events
    assert [c for c in calls if c[0] == "scene.turn_on"] == [
        ("scene.turn_on", {"entity_id": HOME_SCENE}),
        ("scene.turn_on", {"entity_id": HOME_RZ_SCENE}),
        ("scene.turn_on", {"entity_id": HOME_SCENE}),
    ]
    assert hass.states.get(lighting).state == LightState.HOME_POSSESSION
    assert hass.states.get(home_score).state == "22"  # TD released, XP (payload 4) never fed
    # Still pending: the polls not yet released.
    assert len(coordinator._timers) == 13 - n

    await _unload(hass, entry)


async def test_broadcast_delay_lowered_to_zero_mid_queue(
    hass: HomeAssistant, freezer, feed: Feed, calls, monkeypatch
) -> None:
    # This test scripts an exact tick-by-tick timeline for a 5 s poll.
    monkeypatch.setattr(coordinator_module, "LIVE_POLL_INTERVAL", 5)
    freezer.move_to(T0)
    opts = _base_options(home_red_zone=HOME_RZ_SCENE, broadcast_delay=30, effect_lights=[])
    entry = await _setup(hass, PAYLOADS[0], opts)
    coordinator = entry.runtime_data
    coordinator.broadcast_delay = 30
    clock = [0]
    released = _record_releases(coordinator, clock)

    async def poll(i: int) -> None:
        feed.payload = PAYLOADS[i]
        before = feed.calls
        for _ in range(5):
            clock[0] += 1
            freezer.tick(timedelta(seconds=1))
            async_fire_time_changed(hass)
            await _settle(hass)
        assert feed.calls == before + 1

    await poll(1)
    await poll(2)
    await poll(3)  # t=15: four snapshots queued, none released
    assert released == []
    assert len(coordinator._queue) == 4

    # Lower the delay through the number entity, as a user would.
    number = _entity_id(hass, entry, "number", "broadcast_delay")
    await hass.services.async_call(
        "number", "set_value", {"entity_id": number, "value": 0}, blocking=True
    )
    assert coordinator.broadcast_delay == 0

    await poll(4)  # t=20: backlog + this poll released, in order
    assert [s for _, s in released] == [parse_snapshot(PAYLOADS[i], INFO) for i in range(5)]
    assert coordinator._queue == type(coordinator._queue)()

    # The old 30 s timers fire later and must not release anything twice.
    feed.payload = PAYLOADS[5]
    for _ in range(40):
        clock[0] += 1
        freezer.tick(timedelta(seconds=1))
        async_fire_time_changed(hass)
        await _settle(hass)
    snaps = [s for _, s in released]
    assert snaps[:5] == [parse_snapshot(PAYLOADS[i], INFO) for i in range(5)]
    # every later poll (t=25..60, 8 polls) released immediately, once each
    assert snaps[5:] == [parse_snapshot(PAYLOADS[5], INFO)] * 8
    assert [t for t, _ in released][5:] == list(range(25, 61, 5))
    assert coordinator._timers == {}
    scene_calls = [_eid(d) for s, d in calls if s == "scene.turn_on"]
    assert scene_calls == [HOME_SCENE, HOME_RZ_SCENE, HOME_SCENE]

    await _unload(hass, entry)


async def test_unload_with_pending_releases_leaves_nothing_behind(
    hass: HomeAssistant, freezer, feed: Feed, calls
) -> None:
    freezer.move_to(T0)
    entry = await _setup(hass, PAYLOADS[0], _base_options(broadcast_delay=30))
    coordinator = entry.runtime_data
    coordinator.broadcast_delay = 30
    released = _record_releases(coordinator, [0])
    for i in (1, 2, 3):
        feed.payload = PAYLOADS[i]
        for _ in range(LIVE_POLL_INTERVAL):
            freezer.tick(timedelta(seconds=1))
            async_fire_time_changed(hass)
            await _settle(hass)
    assert len(coordinator._timers) == 4 and len(coordinator._queue) == 4
    polls = feed.calls

    await _unload(hass, entry)
    assert coordinator._timers == {}
    assert not coordinator._queue
    assert not entry._background_tasks
    assert entry.state is ConfigEntryState.NOT_LOADED

    for _ in range(120):
        freezer.tick(timedelta(seconds=1))
        async_fire_time_changed(hass)
        await _settle(hass)
    assert released == []
    assert feed.calls == polls
    assert calls == []
    # Lingering timers/tasks are also checked by the pytest-homeassistant teardown.


# ------------------------------------------------------- 3. adaptive interval
async def test_adaptive_poll_interval(
    hass: HomeAssistant, freezer, feed: Feed, calls, event_pregame
) -> None:
    kickoff = datetime(2026, 11, 29, 0, 30, tzinfo=UTC)
    info = parse_game_info(event_pregame, LEAGUE)
    assert info.start == kickoff

    freezer.move_to(kickoff - timedelta(hours=5))
    feed.payload = event_pregame
    entry = await _setup(hass, event_pregame, {"auto_enable": True, "home_possession": HOME_SCENE})
    coordinator = entry.runtime_data
    assert coordinator.update_interval == timedelta(seconds=POLL_FAR_PREGAME)

    # The scheduled poll really happens at that interval.
    before = feed.calls
    freezer.tick(timedelta(seconds=POLL_FAR_PREGAME - 2))
    async_fire_time_changed(hass)
    await _settle(hass)
    assert feed.calls == before
    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass)
    await _settle(hass)
    assert feed.calls == before + 1

    # 65 min out: poll just in time for the window (5 min), not 10 min.
    freezer.move_to(kickoff - timedelta(minutes=65))
    await coordinator.async_refresh()
    assert coordinator.update_interval == timedelta(seconds=300)

    # Inside the hour before kickoff.
    freezer.move_to(kickoff - timedelta(minutes=45))
    await coordinator.async_refresh()
    await _settle(hass)
    assert coordinator.update_interval == timedelta(seconds=POLL_PREGAME)
    assert coordinator.data.state is LightState.PREGAME
    assert not coordinator.director.enabled
    assert calls == []

    # Kickoff: in-progress payload -> poll_interval, and GAME_START auto-enables.
    freezer.move_to(kickoff + timedelta(minutes=5))
    live = json.loads((FIXTURES / "event_live.json").read_text())
    feed.payload = live
    before = feed.calls
    freezer.tick(timedelta(seconds=POLL_PREGAME))
    async_fire_time_changed(hass)
    await _settle(hass)
    assert feed.calls == before + 1
    assert coordinator.update_interval == timedelta(seconds=LIVE_POLL_INTERVAL)
    assert coordinator.director.enabled
    before = feed.calls
    for _ in range(60):
        freezer.tick(timedelta(seconds=1))
        async_fire_time_changed(hass)
        await _settle(hass)
    assert feed.calls - before == 60 // LIVE_POLL_INTERVAL

    await _unload(hass, entry)


# ------------------------------------------------------- 4. options reload
async def test_options_reload_mid_game(hass: HomeAssistant, freezer, feed: Feed, calls) -> None:
    freezer.move_to(T0)
    # Row 7: UAB (away) has the ball; row 17: UNT gets it back, score unchanged.
    away_row, home_row = ROWS[7][1], ROWS[17][1]
    opts = _base_options()
    feed.payload = away_row
    entry = await _setup(hass, away_row, opts)
    first = entry.runtime_data
    switch = _entity_id(hass, entry, "switch", "light_control")
    restore = ("scene.turn_on", {"entity_id": _restore_scene(entry)})
    base = ("scene.turn_on", {"entity_id": AWAY_SCENE})

    assert hass.states.get(switch).state == "on"
    assert [c[0] for c in calls] == ["scene.create", "scene.turn_on"]
    calls.clear()

    # Change an option mid-game; the update listener reloads the entry.
    hass.config_entries.async_update_entry(entry, options={**opts, "touchdown_duration": 5})
    await _settle(hass)
    assert entry.state is ConfigEntryState.LOADED
    second = entry.runtime_data
    assert second is not first
    assert second.director.enabled
    assert hass.states.get(switch).state == "on"
    assert not any(s == "scene.create" for s, _ in calls), calls
    assert restore not in calls
    assert calls == [base]  # base scene re-applied
    calls.clear()

    # Polling still drives the lights after the reload.
    feed.payload = home_row
    for _ in range(LIVE_POLL_INTERVAL):
        freezer.tick(timedelta(seconds=1))
        async_fire_time_changed(hass)
        await _settle(hass)
    assert calls == [("scene.turn_on", {"entity_id": HOME_SCENE})]
    calls.clear()

    # Switch off by hand: restore fires once (that is the snapshot coming back).
    await hass.services.async_call("switch", "turn_off", {"entity_id": switch}, blocking=True)
    await _settle(hass)
    assert hass.states.get(switch).state == "off"
    assert calls == [restore]
    calls.clear()

    # Reload again: it must stay off and touch nothing.
    hass.config_entries.async_update_entry(entry, options={**opts, "touchdown_duration": 7})
    await _settle(hass)
    assert entry.state is ConfigEntryState.LOADED
    third = entry.runtime_data
    assert third is not second
    assert not third.director.enabled
    assert hass.states.get(switch).state == "off"
    assert calls == []

    # ...including on the next polls (no auto-enable over the user's choice).
    for _ in range(3 * LIVE_POLL_INTERVAL):
        freezer.tick(timedelta(seconds=1))
        async_fire_time_changed(hass)
        await _settle(hass)
    assert not third.director.enabled
    assert calls == []

    await _unload(hass, entry)
    assert calls == []  # control is off: unload restores nothing


@pytest.fixture(autouse=True)
def _fixed_refresh_stagger():
    """Pin DataUpdateCoordinator's random refresh stagger to a fixed 0.25 s.

    HA picks 0.05-0.5 s at random per coordinator. A fixed in-range value keeps
    the real shape (polls slightly after the whole second, so a release timer
    due on the same second is ordered before the poll) while making the timer
    heap, and so the order of same-tick callbacks, identical on every run.
    Zero is not used: it is outside HA's range and puts polls and releases on
    exactly the same instant.
    """
    with patch("homeassistant.helpers.update_coordinator.randint", return_value=250_000):
        yield
