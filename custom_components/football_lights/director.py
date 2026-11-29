"""LightDirector: turns lighting states and game events into service calls."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later

from . import effects
from .const import (
    CONF_FIELD_GOAL_DELAY,
    DEFAULT_FIELD_GOAL_DELAY,
    CONF_DYNAMIC_SCENES,
    DEFAULT_DYNAMIC_SCENES,
    BOOST_SETTLE,
    CONF_RED_ZONE_BRIGHTNESS_STEP,
    DEFAULT_RED_ZONE_BRIGHTNESS_STEP,
    CONF_AUTO_ENABLE,
    CONF_BOOST_EXCLUDE,
    CONF_EFFECT_LIGHTS,
    CONF_FINAL_HOLD,
    CONF_RED_ZONE_BOOST,
    CONF_RED_ZONE_SPEED,
    CONF_RESTORE_AFTER,
    CONF_SCORE_DURATION,
    CONF_TOUCHDOWN_DURATION,
    DEFAULT_AUTO_ENABLE,
    DEFAULT_FINAL_HOLD,
    DEFAULT_RED_ZONE_BOOST,
    DEFAULT_RED_ZONE_SPEED,
    DEFAULT_RESTORE_AFTER,
    DEFAULT_SCORE_DURATION,
    DEFAULT_TOUCHDOWN_DURATION,
    DOMAIN,
    HUE_BOOST_BRIGHTNESS,
    HUE_BOOST_SPEED,
)
from .models import (
    CELEBRATED_EVENTS,
    EngineOutput,
    EventType,
    GameInfo,
    LightState,
    Side,
)

_LOGGER = logging.getLogger(__name__)

#: States that mean the game is under way (used for auto-enable on first data).
IN_GAME_STATES = frozenset(
    {
        LightState.NEUTRAL,
        LightState.HOME_POSSESSION,
        LightState.AWAY_POSSESSION,
        LightState.HOME_RED_ZONE,
        LightState.AWAY_RED_ZONE,
        LightState.HALFTIME,
    }
)

_RED_ZONE = {LightState.HOME_RED_ZONE: Side.HOME, LightState.AWAY_RED_ZONE: Side.AWAY}
_WIN_STATES = frozenset({LightState.HOME_WIN, LightState.AWAY_WIN})

#: hass.data[DOMAIN] keys used to carry runtime state across an options reload.
DATA_CARRY = "carry"
DATA_RELOADING = "reloading"


def simulate_kinds() -> list[str]:
    """Every accepted ``kind`` for the simulate service."""
    kinds = [s.value for s in LightState]
    kinds += [f"{side}_{ev}" for side in Side for ev in sorted(CELEBRATED_EVENTS)]
    return kinds


def parse_celebration_kind(kind: str) -> tuple[Side, EventType] | None:
    """'home_touchdown' -> (HOME, TOUCHDOWN); None if not a celebration kind."""
    for side in Side:
        prefix = f"{side}_"
        if kind.startswith(prefix):
            try:
                event = EventType(kind[len(prefix) :])
            except ValueError:
                return None
            return (side, event) if event in CELEBRATED_EVENTS else None
    return None


class LightDirector:
    """Drives scenes, scripts and lights from the (delayed) game state."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        info: GameInfo,
        carry: dict[str, Any] | None = None,
    ) -> None:
        # ``carry`` is what async_shutdown(keep=True) returned before an options
        # reload, so a reload mid-game neither re-snapshots nor re-enables.
        carry = carry or {}
        self.hass = hass
        self.entry = entry
        self.info = info
        self.enabled = bool(carry.get("enabled", False))
        self._opts: dict[str, Any] = dict(entry.options)
        self._state: LightState | None = None  # live base state (None until first data)
        self._showing: tuple[str, bool] | None = None  # (entity_id, boosted) last applied
        self._celebration: asyncio.Task | None = None
        self._brighten_task: asyncio.Task | None = None
        self._auto_enabled = bool(carry.get("auto_enabled", False))
        self._snapshot_taken = bool(carry.get("snapshot_taken", False))
        #: The user switched light control off by hand; do not auto-enable over it.
        self._user_off = bool(carry.get("user_off", False))
        self._final_unsub: CALLBACK_TYPE | None = None
        self._listeners: list[Callable[[], None]] = []
        # original Hue scene speed (0-1), saved before the first red-zone boost
        self._hue_speed: dict[str, float] = dict(carry.get("hue_speed", {}))

    # ------------------------------------------------------------------ options
    def _opt(self, key: str, default: Any) -> Any:
        value = self._opts.get(key)
        return default if value is None else value

    def _slot(self, key: str) -> str | None:
        value = self._opts.get(key)
        return value or None

    @property
    def _effect_lights(self) -> list[str]:
        value = self._opts.get(CONF_EFFECT_LIGHTS) or []
        return [value] if isinstance(value, str) else list(value)

    def _bright_lights(self) -> list[str] | None:
        """Lights that may be brightened, or None when no light is excluded.

        Excluded lights (bare bulbs, say) keep the scene's own level in the
        red-zone boost and in the colour flash.
        """
        value = self._opts.get(CONF_BOOST_EXCLUDE) or []
        excluded = {value} if isinstance(value, str) else set(value)
        if not excluded:
            return None
        return [e for e in self._expand_groups(self._effect_lights) if e not in excluded]

    @property
    def _restore_scene_id(self) -> str:
        # scene.create validates scene_id with cv.slug; entry ids are upper-case ULIDs.
        return f"football_lights_restore_{self.entry.entry_id.lower()}"

    # --------------------------------------------------------------- listeners
    @callback
    def async_add_listener(self, cb: Callable[[], None]) -> Callable[[], None]:
        """Call ``cb`` whenever ``enabled`` changes. Returns an unsubscribe."""
        self._listeners.append(cb)

        @callback
        def _remove() -> None:
            if cb in self._listeners:
                self._listeners.remove(cb)

        return _remove

    def _notify(self) -> None:
        for cb in list(self._listeners):
            try:
                cb()
            except Exception:
                _LOGGER.exception("Error in light-control listener")

    # --------------------------------------------------------- enable/disable
    async def async_set_enabled(self, enabled: bool, *, by_user: bool = True) -> None:
        if by_user:
            self._user_off = not enabled
        if enabled == self.enabled:
            return
        self.enabled = enabled
        self._notify()
        if enabled:
            if self._opt(CONF_RESTORE_AFTER, DEFAULT_RESTORE_AFTER):
                await self._async_snapshot()
            self._showing = None
            await self._apply_base(force=True)
        else:
            self._cancel_celebration()
            self._cancel_final_timer()
            await self._async_restore_hue_speed()
            await self._async_restore()

    async def _async_restore_hue_speed(self) -> None:
        """A boosted scene keeps its speed on the bridge; put the original back."""
        showing = self._showing
        if not showing or not showing[1]:
            return
        entity_id = showing[0]
        speed = self._hue_speed.pop(entity_id, None)
        if speed is None:
            return
        try:
            await self.hass.services.async_call(
                "hue",
                "activate_scene",
                {
                    "entity_id": entity_id,
                    "dynamic": False,
                    "speed": max(0, min(100, round(speed * 100))),
                },
                blocking=True,
            )
        except Exception:
            _LOGGER.warning("Could not restore Hue scene speed for %s", entity_id, exc_info=True)

    async def _async_snapshot(self) -> None:
        lights = self._expand_groups(self._effect_lights)
        if not lights:
            self._snapshot_taken = False
            return
        try:
            await self.hass.services.async_call(
                "scene",
                "create",
                {"scene_id": self._restore_scene_id, "snapshot_entities": lights},
                blocking=True,
            )
            self._snapshot_taken = True
        except Exception:
            _LOGGER.warning("Could not snapshot lights for restore", exc_info=True)
            self._snapshot_taken = False

    def _expand_groups(self, entity_ids: list[str]) -> list[str]:
        """Replace light groups (e.g. a Hue room) by their member lights."""
        out: list[str] = []
        for entity_id in entity_ids:
            state = self.hass.states.get(entity_id)
            members = state.attributes.get("entity_id") if state else None
            # Hue room/zone groups expose their members as a set, HA groups as a list.
            if isinstance(members, (list, tuple, set, frozenset)) and members:
                candidates = sorted(m for m in members if isinstance(m, str))
            else:
                candidates = [entity_id]
            for m in candidates:
                if m not in out:
                    out.append(m)
        return out

    async def _async_restore(self) -> None:
        self._showing = None
        if not self._snapshot_taken:
            return
        self._snapshot_taken = False
        await self._call("scene", "turn_on", {"entity_id": f"scene.{self._restore_scene_id}"})

    # -------------------------------------------------------------- game input
    async def async_handle(self, output: EngineOutput) -> None:
        first = self._state is None
        self._state = output.state
        types = {ev.type for ev in output.events}

        if (
            self._opt(CONF_AUTO_ENABLE, DEFAULT_AUTO_ENABLE)
            and not self._auto_enabled
            and not self._user_off
        ):
            if EventType.GAME_START in types or (first and output.state in IN_GAME_STATES):
                self._auto_enabled = True
                if not self.enabled:
                    await self.async_set_enabled(True, by_user=False)  # applies base state

        if self.enabled and (
            EventType.FINAL in types or (first and output.state in _WIN_STATES)
        ):
            self._schedule_final_disable()

        if not self.enabled:
            return

        if EventType.SCORE_REVERSED in types and self._celebration is not None:
            self._cancel_celebration()
            self._showing = None

        for ev in output.events:
            if ev.type in CELEBRATED_EVENTS and ev.side is not None:
                # Field goals reach ESPN's feed sooner than touchdowns, so they can
                # be held back a little longer than everything else.
                hold = 0.0
                if ev.type is EventType.FIELD_GOAL:
                    hold = float(self._opt(CONF_FIELD_GOAL_DELAY, DEFAULT_FIELD_GOAL_DELAY))
                self._start_celebration(
                    ev.side, ev.type, return_always=False, start_delay=max(0.0, hold)
                )

        if self._celebration is None:
            await self._apply_base()
        # else: the state is remembered in self._state and applied when it ends.

    async def async_simulate(self, kind: str) -> None:
        """Show ``kind`` on the lights regardless of ``enabled``."""
        celebration = parse_celebration_kind(kind)
        if celebration is not None:
            if not self.enabled and not self._snapshot_taken:
                # Light control is off: put the lights back afterwards.
                await self._async_snapshot()
            self._start_celebration(*celebration, return_always=True)
            return
        state = LightState(kind)  # raises ValueError for unknown kinds
        self._cancel_celebration()
        self._showing = None
        await self._apply_state(state, force=True)

    # ------------------------------------------------------------- base state
    async def _apply_base(self, force: bool = False) -> None:
        if self._state is not None:
            await self._apply_state(self._state, force=force)

    def _resolve(self, state: LightState) -> tuple[str, bool] | None:
        """(entity_id, boosted) for ``state``, or None to leave lights alone."""
        if state is LightState.IDLE:
            return None
        if state in _RED_ZONE:
            side = _RED_ZONE[state]
            if slot := self._slot(f"{side}_red_zone"):
                return slot, False
            if not (slot := self._slot(f"{side}_possession")):
                return None
            boost = self._opt(CONF_RED_ZONE_BOOST, DEFAULT_RED_ZONE_BOOST)
            return slot, bool(boost and self._is_hue_scene(slot))
        slot = self._slot(state.value)
        return (slot, False) if slot else None

    async def _apply_state(self, state: LightState, force: bool = False) -> None:
        target = self._resolve(state)
        if target is None:
            # Nothing to show for this state; a red-zone brighten must not fire late.
            self._cancel_brighten()
            return
        if target == self._showing and not force:
            return
        self._showing = target
        await self._activate(*target)

    def _is_hue_scene(self, entity_id: str) -> bool:
        if not entity_id.startswith("scene."):
            return False
        entry = er.async_get(self.hass).async_get(entity_id)
        return entry is not None and entry.platform == "hue"

    async def _activate(self, entity_id: str, boosted: bool = False) -> None:
        self._cancel_brighten()
        domain = entity_id.split(".", 1)[0]
        if domain == "script":
            await self._call("script", "turn_on", {"entity_id": entity_id})
            return
        if domain == "scene" and self._is_hue_scene(entity_id):
            # HA recalls a Hue scene still unless told otherwise; the Hue app's own
            # dynamic toggle is not visible here, so this is the integration's choice.
            dynamic = boosted or bool(self._opt(CONF_DYNAMIC_SCENES, DEFAULT_DYNAMIC_SCENES))
            data: dict[str, Any] = {"entity_id": entity_id, "dynamic": dynamic}
            bright: list[str] | None = None
            if boosted:
                boost_speed = int(self._opt(CONF_RED_ZONE_SPEED, DEFAULT_RED_ZONE_SPEED))
                if boost_speed > 0:
                    # hue.activate_scene's speed is written to the scene on the bridge
                    # (HueScenePut), so remember the original to put it back later.
                    if entity_id not in self._hue_speed:
                        state = self.hass.states.get(entity_id)
                        speed = state.attributes.get("speed") if state else None
                        if isinstance(speed, (int, float)):
                            self._hue_speed[entity_id] = float(speed)
                    data["speed"] = min(100, boost_speed)
                bright = self._bright_lights()
                if bright is None:
                    data["brightness"] = HUE_BOOST_BRIGHTNESS
            elif entity_id in self._hue_speed:
                # Back to the plain scene: put its own speed back, once. The saved
                # value is dropped so a later edit of the scene in the Hue app is
                # not overwritten by a stale copy.
                data["speed"] = max(0, min(100, round(self._hue_speed.pop(entity_id) * 100)))
            if bright is None:
                await self._call("hue", "activate_scene", data)
                return
            # Some lights are excluded from brightness increases: recall the scene at
            # its own level, then brighten only the others.
            await self._call("hue", "activate_scene", data, blocking=True)
            self._schedule_brighten(bright, (entity_id, True))
            return
        if domain == "scene":
            await self._call("scene", "turn_on", {"entity_id": entity_id})
            return
        # Anything else (e.g. a light) - best effort.
        await self._call("homeassistant", "turn_on", {"entity_id": entity_id})

    def _schedule_brighten(self, lights: list[str], target: tuple[str, bool]) -> None:
        """Step ``lights`` up a little once the recalled scene has settled."""
        self._cancel_brighten()
        step = int(self._opt(CONF_RED_ZONE_BRIGHTNESS_STEP, DEFAULT_RED_ZONE_BRIGHTNESS_STEP))
        if not lights or step <= 0:
            return

        async def _run() -> None:
            me = asyncio.current_task()
            await asyncio.sleep(BOOST_SETTLE)
            if self._brighten_task is me:
                self._brighten_task = None
            if self._showing != target or self._celebration is not None:
                return
            await self._call(
                "light", "turn_on", {"entity_id": lights, "brightness_step_pct": step}
            )

        self._brighten_task = self.entry.async_create_background_task(
            self.hass, _run(), "football_lights red zone brighten"
        )

    def _cancel_brighten(self) -> None:
        task, self._brighten_task = self._brighten_task, None
        if task is not None and not task.done():
            task.cancel()

    async def _call(
        self, domain: str, service: str, data: dict[str, Any], blocking: bool = False
    ) -> None:
        try:
            await self.hass.services.async_call(domain, service, data, blocking=blocking)
        except Exception:
            _LOGGER.warning("Service %s.%s failed for %s", domain, service, data, exc_info=True)

    # ------------------------------------------------------------ celebrations
    def _start_celebration(
        self,
        side: Side,
        event: EventType,
        *,
        return_always: bool,
        start_delay: float = 0.0,
    ) -> None:
        if event is EventType.TOUCHDOWN:
            slot = self._slot(f"{side}_touchdown")
            duration = float(self._opt(CONF_TOUCHDOWN_DURATION, DEFAULT_TOUCHDOWN_DURATION))
        else:
            slot = self._slot(f"{side}_score")
            duration = float(self._opt(CONF_SCORE_DURATION, DEFAULT_SCORE_DURATION))
        lights = self._effect_lights
        if not slot and not lights:
            return
        self._cancel_celebration()
        self._showing = None  # lights are about to be altered
        team = self.info.team(side)
        self._celebration = self.entry.async_create_background_task(
            self.hass,
            self._run_celebration(
                slot, lights, team.color, team.alt_color, duration, return_always, start_delay
            ),
            f"football_lights celebration {side}_{event}",
        )

    async def _run_celebration(
        self,
        slot: str | None,
        lights: list[str],
        color: str | None,
        alt_color: str | None,
        duration: float,
        return_always: bool,
        start_delay: float = 0.0,
    ) -> None:
        me = asyncio.current_task()
        try:
            if start_delay > 0:
                # The lights keep showing what they had; base-state changes wait
                # for the celebration to finish, as they do during the flash.
                await asyncio.sleep(start_delay)
            if slot:
                await self._activate(slot)
                await asyncio.sleep(duration)
            else:
                await effects.async_color_flash(
                    self.hass,
                    lights,
                    color,
                    alt_color,
                    duration,
                    bright_ids=self._bright_lights(),
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOGGER.exception("Celebration failed")
        if self._celebration is me:
            self._celebration = None
        if self.enabled:
            # The lights were altered, so re-activate the base slot even if unchanged.
            self._showing = None
            await self._apply_base(force=True)
        elif return_always:
            # A simulated celebration while light control is off.
            if self._snapshot_taken:
                await self._async_restore()
            else:
                self._showing = None
                await self._apply_base(force=True)

    def _cancel_celebration(self) -> None:
        self._cancel_brighten()
        task, self._celebration = self._celebration, None
        if task is not None and not task.done():
            task.cancel()

    # ------------------------------------------------------------------ final
    def _schedule_final_disable(self) -> None:
        self._cancel_final_timer()
        minutes = float(self._opt(CONF_FINAL_HOLD, DEFAULT_FINAL_HOLD))

        @callback
        def _fire(_now: Any) -> None:
            self._final_unsub = None
            self.entry.async_create_background_task(
                self.hass,
                self.async_set_enabled(False, by_user=False),
                "football_lights final hold",
            )

        self._final_unsub = async_call_later(self.hass, max(0.0, minutes * 60), _fire)

    def _cancel_final_timer(self) -> None:
        if self._final_unsub is not None:
            self._final_unsub()
            self._final_unsub = None

    # --------------------------------------------------------------- shutdown
    async def async_shutdown(self, keep: bool = False) -> dict[str, Any]:
        """Cancel everything.

        Normally restores the lights if control was on. With ``keep`` (an options
        reload) the lights are left alone and the returned dict is handed to the
        next director as ``carry``.
        """
        self._cancel_celebration()
        self._cancel_final_timer()
        carry: dict[str, Any] = {}
        if keep:
            carry = {
                "enabled": self.enabled,
                "auto_enabled": self._auto_enabled,
                "snapshot_taken": self._snapshot_taken,
                "user_off": self._user_off,
                "hue_speed": dict(self._hue_speed),
            }
        elif self.enabled:
            self.enabled = False
            await self._async_restore_hue_speed()
            await self._async_restore()
        self._listeners.clear()
        return carry
