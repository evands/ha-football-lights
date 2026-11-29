"""Constants for Football Lights."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "football_lights"
PLATFORMS: Final = ["binary_sensor", "button", "event", "number", "sensor", "switch"]

# --- ESPN -------------------------------------------------------------------
ESPN_BASE: Final = "https://site.api.espn.com/apis/site/v2/sports/football"
#: Single game, ~15 KB. Same shape as one entry of the scoreboard's ``events``.
ESPN_EVENT_URL: Final = ESPN_BASE + "/{league}/scoreboard/{event_id}"
#: Day's games. Params: dates=YYYYMMDD, groups=<conference>, limit=300.
ESPN_SCOREBOARD_URL: Final = ESPN_BASE + "/{league}/scoreboard"
LEAGUE_COLLEGE: Final = "college-football"
LEAGUE_NFL: Final = "nfl"
LEAGUES: Final = {LEAGUE_COLLEGE: "College football (FBS)", LEAGUE_NFL: "NFL"}
COLLEGE_FBS_GROUP: Final = "80"
REQUEST_TIMEOUT: Final = 10  # seconds; game search (large scoreboard payloads)
#: Live polls must not wait long: a request that hangs holds up every later poll.
#: Seen live 2026-11-28: one 10 s hang delayed a touchdown by about 13 s.
LIVE_REQUEST_TIMEOUT: Final = 3  # seconds

# --- entry.data --------------------------------------------------------------
CONF_LEAGUE: Final = "league"
CONF_EVENT_ID: Final = "event_id"
CONF_GAME: Final = "game"  # GameInfo.to_dict()

# --- entry.options: scene slots (each a scene.* or script.* entity id, optional)
SLOT_PREGAME: Final = "pregame"
SLOT_NEUTRAL: Final = "neutral"
SLOT_HALFTIME: Final = "halftime"
SIDE_SLOT_SUFFIXES: Final = ("possession", "red_zone", "touchdown", "score", "win")
#: home_possession, home_red_zone, home_touchdown, home_score, home_win, away_...
SIDE_SLOTS: Final = tuple(
    f"{side}_{suffix}" for side in ("home", "away") for suffix in SIDE_SLOT_SUFFIXES
)
GENERAL_SLOTS: Final = (SLOT_PREGAME, SLOT_NEUTRAL, SLOT_HALFTIME)
ALL_SLOTS: Final = SIDE_SLOTS + GENERAL_SLOTS

# --- entry.options: behaviour --------------------------------------------------
CONF_EFFECT_LIGHTS: Final = "effect_lights"  # light entity ids for built-in animation
CONF_TOUCHDOWN_DURATION: Final = "touchdown_duration"  # seconds
CONF_SCORE_DURATION: Final = "score_duration"  # seconds (field goal, safety)
#: Extra seconds to hold a field-goal flash, on top of the TV delay. ESPN posts
#: field goals sooner after the play than touchdowns, so one delay cannot fit both.
CONF_FIELD_GOAL_DELAY: Final = "field_goal_delay"
CONF_BROADCAST_DELAY: Final = "broadcast_delay"  # seconds; initial value of the number
CONF_RED_ZONE_BOOST: Final = "red_zone_boost"  # Hue scenes: dynamic + fast + bright
#: Hue scenes outside the red-zone boost: recall them with the moving palette (True)
#: or still, each light on its own colour (False). The boost is always moving.
CONF_DYNAMIC_SCENES: Final = "dynamic_scenes"
CONF_RED_ZONE_SPEED: Final = "red_zone_speed"  # Hue scene speed 1-100 in the red zone; 0 = leave it
CONF_BOOST_EXCLUDE: Final = "boost_exclude_lights"  # lights left out of brightness increases
#: Red zone, when lights are excluded: raise the others by this many percentage
#: points above their level in the scene (0 = no brightening).
CONF_RED_ZONE_BRIGHTNESS_STEP: Final = "red_zone_brightness_step"
CONF_AUTO_ENABLE: Final = "auto_enable"  # switch light control on at kickoff
CONF_RESTORE_AFTER: Final = "restore_after"  # put lights back when control ends
CONF_FINAL_HOLD: Final = "final_hold"  # minutes to hold the win scene

DEFAULT_TOUCHDOWN_DURATION: Final = 20
DEFAULT_SCORE_DURATION: Final = 10
DEFAULT_FIELD_GOAL_DELAY: Final = 0
#: Seconds between polls while the game is live. Not a setting: nobody wants the
#: lights slower. ESPN caches the single-game endpoint for 2 s (cache-control
#: max-age=2), so 1 s polling sees each new copy within a second of it appearing.
LIVE_POLL_INTERVAL: Final = 1
#: After this many failed requests in a row, wait at least POLL_FAILURE_BACKOFF
#: seconds between attempts, so a throttled or struggling feed is not hit every
#: second. A single failure retries at the normal interval.
POLL_FAILURES_BEFORE_BACKOFF: Final = 3
POLL_FAILURE_BACKOFF: Final = 5
DEFAULT_BROADCAST_DELAY: Final = 0
DEFAULT_RED_ZONE_BOOST: Final = True
DEFAULT_DYNAMIC_SCENES: Final = True
DEFAULT_RED_ZONE_SPEED: Final = 100
DEFAULT_RED_ZONE_BRIGHTNESS_STEP: Final = 20
DEFAULT_AUTO_ENABLE: Final = True
DEFAULT_RESTORE_AFTER: Final = True
DEFAULT_FINAL_HOLD: Final = 10
MAX_BROADCAST_DELAY: Final = 120

# --- polling cadence (seconds) ---------------------------------------------------
POLL_FAR_PREGAME: Final = 600  # more than PREGAME_WINDOW before kickoff
POLL_PREGAME: Final = 30
POLL_HALFTIME: Final = 15
POLL_FINAL: Final = 600
PREGAME_WINDOW: Final = 60 * 60  # seconds before kickoff that count as "pregame"

# --- Hue red-zone boost -------------------------------------------------------------
HUE_BOOST_SPEED: Final = 100  # hue.activate_scene speed, 0-100
HUE_BOOST_BRIGHTNESS: Final = 255  # hue.activate_scene brightness, 1-255
#: Seconds to let light states settle after a scene recall before stepping brightness
#: (light.turn_on's brightness_step_pct is computed from the state HA knows).
BOOST_SETTLE: Final = 2.5

# --- services ---------------------------------------------------------------------------
SERVICE_SIMULATE: Final = "simulate"
ATTR_KIND: Final = "kind"  # a LightState value, or "<side>_<event type>"
ATTR_CONFIG_ENTRY_ID: Final = "config_entry_id"
