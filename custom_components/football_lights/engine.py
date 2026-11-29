"""Game engine: turns a sequence of Snapshots into a LightState and GameEvents.

Pure Python, no Home Assistant imports. See DESIGN.md "engine.py" for the rules.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from .const import PREGAME_WINDOW
from .models import (
    EngineOutput,
    EventType,
    GameEvent,
    GameInfo,
    GamePhase,
    LightState,
    Side,
    Snapshot,
)

_POSSESSION_STATE = {Side.HOME: LightState.HOME_POSSESSION, Side.AWAY: LightState.AWAY_POSSESSION}
_RED_ZONE_STATE = {Side.HOME: LightState.HOME_RED_ZONE, Side.AWAY: LightState.AWAY_RED_ZONE}

#: A replay review takes a score off the board within a few minutes of the play.
#: A drop outside this window, or of a different size, is a feed glitch.
REVERSAL_WINDOW = timedelta(minutes=5)


def classify_score(
    delta: int, last_play_type: str | None, *, after_touchdown: bool = True
) -> EventType:
    """Rule 4: map a positive per-side score delta to an event type.

    ``after_touchdown``: this side's previous score was a touchdown and nobody has
    scored since. Recordings show ESPN often updates the score one poll before
    ``lastPlay``, so a +2 can arrive with a stale play type. A two-point conversion
    always follows the same team's touchdown; a safety does not.
    """
    play = (last_play_type or "").lower()
    if delta in (6, 7, 8):
        return EventType.TOUCHDOWN
    if delta == 3:
        return EventType.FIELD_GOAL
    if delta == 1:
        return EventType.EXTRA_POINT
    if delta == 2:
        if "safety" in play:
            return EventType.SAFETY
        if "two" in play or "conversion" in play or "2pt" in play:
            return EventType.TWO_POINT
        return EventType.TWO_POINT if after_touchdown else EventType.SAFETY
    return EventType.TOUCHDOWN if "touchdown" in play else EventType.FIELD_GOAL


class GameEngine:
    """Stateful interpreter for one game."""

    def __init__(self, info: GameInfo, *, pregame_window: float = PREGAME_WINDOW) -> None:
        self.info = info
        self.pregame_window = timedelta(seconds=pregame_window)
        self.possession: Side | None = None
        self.state: LightState = LightState.IDLE
        self.red_zone: Side | None = None
        self._last: Snapshot | None = None
        #: (side, type) of the most recent score event, for the +2 heuristic.
        self._last_score: tuple[Side, EventType] | None = None
        #: Per side: when its most recent scoring event happened and for how many points.
        self._last_score_at: dict[Side, tuple[datetime, int]] = {}
        #: Per side: the score it had before an unexplained drop. ESPN sometimes shows
        #: a wrong lower score for minutes (seen live: 24 -> 18 -> 24) and the return
        #: to the true value must not be celebrated as a touchdown.
        self._glitch_peak: dict[Side, int] = {}

    # -- state ---------------------------------------------------------------

    def _compute_state(self, snap: Snapshot, now: datetime) -> LightState:
        phase = snap.phase
        if phase is GamePhase.PRE:
            if now >= self.info.start - self.pregame_window:
                return LightState.PREGAME
            return LightState.IDLE
        if phase is GamePhase.IN_PROGRESS:
            if self.red_zone is not None:
                return _RED_ZONE_STATE[self.red_zone]
            if self.possession is not None:
                return _POSSESSION_STATE[self.possession]
            return LightState.NEUTRAL
        if phase is GamePhase.HALFTIME:
            return LightState.HALFTIME
        if phase is GamePhase.FINAL:
            if snap.home_score > snap.away_score:
                return LightState.HOME_WIN
            if snap.away_score > snap.home_score:
                return LightState.AWAY_WIN
            return LightState.NEUTRAL  # tie (NFL); no win scene
        if phase is GamePhase.DELAYED:
            return LightState.NEUTRAL
        return LightState.IDLE  # OFF

    def _winner(self, snap: Snapshot) -> Side | None:
        if snap.home_score > snap.away_score:
            return Side.HOME
        if snap.away_score > snap.home_score:
            return Side.AWAY
        return None

    # -- update --------------------------------------------------------------

    def update(self, snap: Snapshot, now: datetime) -> EngineOutput:
        prev = self._last
        first = prev is None
        events: list[GameEvent] = []

        def ev(etype: EventType, side: Side | None = None, points: int = 0) -> None:
            events.append(
                GameEvent(
                    type=etype,
                    side=side,
                    points=points,
                    home_score=snap.home_score,
                    away_score=snap.away_score,
                    text=snap.last_play_text,
                )
            )

        phase = snap.phase
        prev_phase = prev.phase if prev else None

        # Rule 5: game start.
        if (
            not first
            and prev_phase is GamePhase.PRE
            and phase in (GamePhase.IN_PROGRESS, GamePhase.HALFTIME, GamePhase.DELAYED)
        ):
            ev(EventType.GAME_START)

        # Rule 4: scores from per-side deltas.
        if not first:
            for side in (Side.HOME, Side.AWAY):
                delta = snap.score(side) - prev.score(side)
                if delta > 0:
                    peak = self._glitch_peak.get(side)
                    if peak is not None:
                        if snap.score(side) <= peak:
                            # The feed is correcting itself, not a new score.
                            if snap.score(side) == peak:
                                del self._glitch_peak[side]
                            continue
                        # Only the points beyond the pre-glitch score are new.
                        delta = snap.score(side) - peak
                        del self._glitch_peak[side]
                    etype = classify_score(
                        delta,
                        snap.last_play_type,
                        after_touchdown=self._last_score == (side, EventType.TOUCHDOWN),
                    )
                    ev(etype, side, delta)
                    self._last_score = (side, etype)
                    self._last_score_at[side] = (now, delta)
                elif delta < 0:
                    ev(EventType.SCORE_REVERSED, side, delta)
                    self._last_score = None
                    recent = self._last_score_at.pop(side, None)
                    overturned = (
                        recent is not None
                        and -delta == recent[1]
                        and now - recent[0] <= REVERSAL_WINDOW
                    )
                    if not overturned:
                        self._glitch_peak[side] = max(
                            prev.score(side), self._glitch_peak.get(side, 0)
                        )

        # Rule 2 + 6: sticky possession.
        old_possession = self.possession
        if phase in (GamePhase.HALFTIME, GamePhase.FINAL, GamePhase.OFF, GamePhase.PRE):
            self.possession = None
        elif snap.possession is not None:
            self.possession = snap.possession
        if (
            not first
            and self.possession is not None
            and self.possession is not old_possession
        ):
            ev(EventType.POSSESSION_CHANGE, self.possession)

        # Rule 3: red zone (only meaningful while the game is live).
        old_red = self.red_zone
        live = phase in (GamePhase.IN_PROGRESS, GamePhase.DELAYED)
        self.red_zone = snap.possession if (live and snap.red_zone) else None
        if not first and old_red is not self.red_zone:
            if old_red is not None:
                ev(EventType.RED_ZONE_EXIT, old_red)
            if self.red_zone is not None:
                ev(EventType.RED_ZONE_ENTER, self.red_zone)

        # Rule 5: halftime / second half / final.
        if not first and phase is not prev_phase:
            if phase is GamePhase.HALFTIME:
                ev(EventType.HALFTIME)
            elif prev_phase is GamePhase.HALFTIME and phase is GamePhase.IN_PROGRESS:
                ev(EventType.SECOND_HALF_START)
            if phase is GamePhase.FINAL:
                ev(EventType.FINAL, self._winner(snap))

        self.state = self._compute_state(snap, now)
        self._last = snap
        return EngineOutput(state=self.state, events=tuple(events))
