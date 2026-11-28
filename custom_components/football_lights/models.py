"""Shared data types for Football Lights.

No Home Assistant imports: everything here (and in ``espn.py`` parsing and
``engine.py``) must be testable with plain pytest.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any


class Side(StrEnum):
    """Which team, relative to the game's home/away designation."""

    HOME = "home"
    AWAY = "away"

    @property
    def other(self) -> Side:
        return Side.AWAY if self is Side.HOME else Side.HOME


class GamePhase(StrEnum):
    """Coarse game status, mapped from ESPN ``status.type``."""

    PRE = "pre"  # scheduled, not started
    IN_PROGRESS = "in_progress"  # includes end-of-period breaks other than halftime
    HALFTIME = "halftime"
    DELAYED = "delayed"  # weather or other suspension mid-game
    FINAL = "final"
    OFF = "off"  # postponed or canceled


class LightState(StrEnum):
    """The base lighting state the engine wants. One scene slot per state."""

    IDLE = "idle"  # not controlling lights (long before kickoff, postponed, unknown)
    PREGAME = "pregame"
    NEUTRAL = "neutral"  # game on, possession not known yet
    HOME_POSSESSION = "home_possession"
    AWAY_POSSESSION = "away_possession"
    HOME_RED_ZONE = "home_red_zone"
    AWAY_RED_ZONE = "away_red_zone"
    HALFTIME = "halftime"
    HOME_WIN = "home_win"
    AWAY_WIN = "away_win"


class EventType(StrEnum):
    """Discrete things that happen. Scoring ones trigger transient animations."""

    GAME_START = "game_start"
    TOUCHDOWN = "touchdown"
    FIELD_GOAL = "field_goal"
    SAFETY = "safety"
    EXTRA_POINT = "extra_point"
    TWO_POINT = "two_point"
    SCORE_REVERSED = "score_reversed"  # a score came off the board (replay review)
    POSSESSION_CHANGE = "possession_change"
    RED_ZONE_ENTER = "red_zone_enter"
    RED_ZONE_EXIT = "red_zone_exit"
    HALFTIME = "halftime"
    SECOND_HALF_START = "second_half_start"
    FINAL = "final"


#: Events that get a light celebration by default.
CELEBRATED_EVENTS = frozenset({EventType.TOUCHDOWN, EventType.FIELD_GOAL, EventType.SAFETY})


@dataclass(frozen=True, slots=True)
class Team:
    id: str  # ESPN team id, e.g. "333"
    abbreviation: str  # "ALA"
    name: str  # "Alabama Crimson Tide"
    short_name: str  # "Alabama"
    color: str | None = None  # primary, hex without '#', e.g. "9e1b32"
    alt_color: str | None = None


@dataclass(frozen=True, slots=True)
class GameInfo:
    """Static facts about one game. Stored in the config entry as a dict."""

    event_id: str
    league: str  # ESPN league path segment, e.g. "college-football"
    name: str  # "Auburn Tigers at Alabama Crimson Tide"
    short_name: str  # "AUB @ ALA"
    start: datetime  # timezone-aware UTC kickoff
    home: Team
    away: Team
    venue: str | None = None
    broadcast: str | None = None

    def team(self, side: Side) -> Team:
        return self.home if side is Side.HOME else self.away

    def side_of(self, team_id: str | None) -> Side | None:
        if team_id is None:
            return None
        if str(team_id) == self.home.id:
            return Side.HOME
        if str(team_id) == self.away.id:
            return Side.AWAY
        return None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["start"] = self.start.isoformat()
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GameInfo:
        return cls(
            **{
                **data,
                "start": datetime.fromisoformat(data["start"]),
                "home": Team(**data["home"]),
                "away": Team(**data["away"]),
            }
        )


@dataclass(frozen=True, slots=True)
class Snapshot:
    """One poll of the game, normalised. Produced by ``espn.parse_snapshot``."""

    phase: GamePhase
    period: int = 0
    clock: str = ""  # ESPN displayClock, e.g. "9:59"
    status_detail: str = ""  # ESPN shortDetail, e.g. "9:59 - 4th"
    home_score: int = 0
    away_score: int = 0
    #: Team with the ball *as reported in this payload* (None when ESPN omits it:
    #: kickoffs, after scores, timeouts, between periods). The engine makes it sticky.
    possession: Side | None = None
    #: True only when ``possession`` is present in this payload and the offense is
    #: inside the opponent's 20.
    red_zone: bool = False
    down: int | None = None
    distance: int | None = None
    yard_line: int | None = None  # yards from the HOME team's own goal line (0-100)
    down_distance_text: str | None = None  # "2nd & 10 at SC 20"
    last_play_id: str | None = None
    last_play_type: str | None = None  # "Rushing Touchdown", "Field Goal Good", "Punt", ...
    last_play_text: str | None = None
    last_play_side: Side | None = None
    last_play_score_value: int = 0

    def score(self, side: Side) -> int:
        return self.home_score if side is Side.HOME else self.away_score


@dataclass(frozen=True, slots=True)
class GameEvent:
    type: EventType
    side: Side | None = None  # team the event belongs to (scorer, new possessor)
    points: int = 0
    home_score: int = 0
    away_score: int = 0
    text: str | None = None  # last play description when available


@dataclass(frozen=True, slots=True)
class EngineOutput:
    state: LightState
    events: tuple[GameEvent, ...] = ()


@dataclass(frozen=True, slots=True)
class GameData:
    """What the coordinator publishes to entities (already broadcast-delayed)."""

    snapshot: Snapshot
    state: LightState
    #: Sticky possession as the engine sees it (may differ from snapshot.possession).
    possession: Side | None = None
