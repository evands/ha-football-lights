"""Coordinator: polls ESPN, delays snapshots, runs the engine, fans out."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    CONF_BROADCAST_DELAY,
    DEFAULT_BROADCAST_DELAY,
    LIVE_POLL_INTERVAL,
    DOMAIN,
    MAX_BROADCAST_DELAY,
    POLL_FAILURE_BACKOFF,
    POLL_FAILURES_BEFORE_BACKOFF,
    POLL_FAR_PREGAME,
    POLL_FINAL,
    POLL_HALFTIME,
    POLL_PREGAME,
    PREGAME_WINDOW,
)
from .director import LightDirector
from .engine import GameEngine
from .espn import EspnClient, EspnError, parse_snapshot
from .models import GameData, GameEvent, GameInfo, GamePhase, Snapshot

_LOGGER = logging.getLogger(__name__)


class FootballLightsCoordinator(DataUpdateCoordinator[GameData]):
    """Polls one ESPN event and publishes broadcast-delayed ``GameData``.

    ``data`` is None until the first snapshot has been released (with a
    broadcast delay > 0 that is ``broadcast_delay`` seconds after setup).
    """

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: EspnClient,
        engine: GameEngine,
        director: LightDirector,
        info: GameInfo,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {info.short_name}",
            update_interval=timedelta(seconds=POLL_PREGAME),
        )
        self.info = info
        self.client = client
        self.engine = engine
        self.director = director
        delay = entry.options.get(CONF_BROADCAST_DELAY)
        self.broadcast_delay: float = float(
            DEFAULT_BROADCAST_DELAY if delay is None else delay
        )
        self._poll_interval = float(LIVE_POLL_INTERVAL)
        self._event_listeners: list[Callable[[GameEvent], None]] = []
        self._queue: deque[tuple[int, Snapshot]] = deque()
        self._seq = 0
        self._timers: dict[int, CALLBACK_TYPE] = {}
        self._lock = asyncio.Lock()
        self._closed = False
        self._failures = 0  # consecutive failed requests

    # --------------------------------------------------------------- listeners
    @callback
    def async_add_event_listener(
        self, cb: Callable[[GameEvent], None]
    ) -> Callable[[], None]:
        """Call ``cb`` for every (delayed) game event. Returns an unsubscribe."""
        self._event_listeners.append(cb)

        @callback
        def _remove() -> None:
            if cb in self._event_listeners:
                self._event_listeners.remove(cb)

        return _remove

    # ----------------------------------------------------------------- polling
    async def _async_update_data(self) -> GameData:
        try:
            event = await self.client.fetch_event(self.info.league, self.info.event_id)
            snap = parse_snapshot(event, self.info)
        except EspnError as err:
            # One failed request (a timeout, say) retries at the normal interval.
            # Several in a row mean the feed is throttling or down: back off until
            # the next success, which sets the normal interval again.
            self._failures += 1
            if self._failures >= POLL_FAILURES_BEFORE_BACKOFF:
                current = self.update_interval.total_seconds() if self.update_interval else 0
                self.update_interval = timedelta(seconds=max(current, POLL_FAILURE_BACKOFF))
            raise UpdateFailed(f"ESPN request failed: {err}") from err
        except Exception as err:  # parse bug: keep polling, keep last data
            raise UpdateFailed(f"Could not parse ESPN payload: {err}") from err

        self._failures = 0
        self.update_interval = timedelta(seconds=self._interval_for(snap.phase))
        await self._enqueue(snap)
        return self.data  # type: ignore[return-value]  # may be None before first release

    def _interval_for(self, phase: GamePhase) -> float:
        if phase is GamePhase.PRE:
            until_window = (
                self.info.start - dt_util.utcnow()
            ).total_seconds() - PREGAME_WINDOW
            if until_window > 0:
                # Far out: poll slowly, but wake up in time for the window.
                return max(POLL_PREGAME, min(POLL_FAR_PREGAME, until_window))
            return POLL_PREGAME
        if phase in (GamePhase.IN_PROGRESS, GamePhase.DELAYED):
            return self._poll_interval
        if phase is GamePhase.HALFTIME:
            return POLL_HALFTIME
        return POLL_FINAL  # FINAL, OFF

    # ------------------------------------------------------------ delay queue
    async def _enqueue(self, snap: Snapshot) -> None:
        self._seq += 1
        seq = self._seq
        self._queue.append((seq, snap))
        delay = max(0.0, min(float(self.broadcast_delay), MAX_BROADCAST_DELAY))
        if delay <= 0:
            await self._release_through(seq)
            return

        @callback
        def _fire(_now: datetime) -> None:
            self._timers.pop(seq, None)
            if self._closed:
                return
            self.config_entry.async_create_background_task(
                self.hass, self._release_through(seq), f"{DOMAIN} release {seq}"
            )

        self._timers[seq] = async_call_later(self.hass, delay, _fire)

    async def _release_through(self, seq: int) -> None:
        """Release every queued snapshot up to ``seq``, oldest first."""
        async with self._lock:  # FIFO, so releases never interleave
            while self._queue and self._queue[0][0] <= seq and not self._closed:
                _, snap = self._queue.popleft()
                await self._release(snap)

    async def _release(self, snap: Snapshot) -> None:
        try:
            output = self.engine.update(snap, dt_util.utcnow())
        except Exception:
            _LOGGER.exception("Engine failed on snapshot; skipping it")
            return
        data = GameData(snapshot=snap, state=output.state, possession=self.engine.possession)
        # Not async_set_updated_data: that restarts the poll timer, so with a
        # broadcast delay every release would push the next poll back.
        self.data = data
        self.last_update_success = True
        self.async_update_listeners()
        for ev in output.events:
            for cb in list(self._event_listeners):
                try:
                    cb(ev)
                except Exception:
                    _LOGGER.exception("Error in game event listener")
        try:
            await self.director.async_handle(output)
        except Exception:
            _LOGGER.exception("Light director failed; polling continues")

    # --------------------------------------------------------------- shutdown
    async def async_shutdown(self) -> None:
        """Cancel release timers and polling."""
        self._closed = True
        for unsub in self._timers.values():
            unsub()
        self._timers.clear()
        self._queue.clear()
        await super().async_shutdown()

    def __repr__(self) -> str:  # pragma: no cover
        return f"<FootballLightsCoordinator {self.info.short_name}>"


__all__: list[Any] = ["FootballLightsCoordinator"]
