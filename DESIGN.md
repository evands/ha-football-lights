# Football Lights: design and build contract

A Home Assistant custom integration (`football_lights`, HACS-installable) that follows one
live football game on ESPN and drives lighting: a scene per team while it has the ball, a
red-zone variant, and a short animation after points are scored.

First target: Auburn at Alabama, 2026-11-28 19:30 EST, ESPN event `401856757`
(home Alabama id `333`, away Auburn id `2`), Theater lights.

Shared types live in `custom_components/football_lights/models.py` and constants in
`const.py`. **Those two files are the contract: do not change them without telling the
orchestrator.** Everything below refers to names defined there.

## Data source

- `GET https://site.api.espn.com/apis/site/v2/sports/football/{league}/scoreboard/{event_id}`
  returns one event, ~15 KB, no key. Verified 2026-11-28.
- Fields used: `status.type.{state,name,shortDetail}`, `status.{period,displayClock}`,
  `competitions[0].competitors[].{homeAway,score,team.{id,abbreviation,displayName,shortDisplayName,color,alternateColor}}`,
  `competitions[0].situation.{possession,isRedZone,down,distance,yardLine,downDistanceText,lastPlay.{id,type.text,text,scoreValue,team.id}}`.
- `situation` is `{}` before kickoff. `possession` (a team id string) is **omitted** on
  kickoffs, after scores, in timeouts and between periods. `isRedZone` can be `true` with no
  possession (seen right after a touchdown, `yardLine: 0`).
- `yardLine` counts from the home team's own goal line (home at opponent's 27 = 73; away at
  its own 20 = 80). Trust `isRedZone`; fall back to yard line only if the flag is missing.
- Game search for the config flow: `/{league}/scoreboard?dates=YYYYMMDD&groups=80&limit=300`
  (`groups=80` = FBS, college only). That response is ~800 KB, so never poll it.
- Real payload sequences are in `tests/fixtures/recordings/<event_id>.jsonl`
  (`{"t": unix, "event": <raw payload>}` per line, written on change by `tools/record_live.py`).

[ha-teamtracker](https://github.com/vasqued2/ha-teamtracker) uses the same endpoint family and a
5 s in-game poll; we follow both choices. It is GPL-3.0 and this project is MIT, so **do not
copy its code**. It also does not expose red zone, yard line or play type, which is why we
parse ESPN ourselves.

## Pipeline

```
ESPN ──poll──▶ espn.parse_snapshot ──▶ delay queue ──▶ GameEngine.update ──▶ GameData ──▶ entities
               (Snapshot)             (broadcast delay)   (LightState + GameEvents)  └──▶ LightDirector ──▶ scenes / scripts / lights
```

Everything after the delay queue is delayed together, so sensors never spoil what the lights
have not shown yet.

## Modules

| File | Owner | Contents |
|---|---|---|
| `models.py`, `const.py` | orchestrator | shared types and constants (done) |
| `espn.py` | Core | `EspnClient`, `parse_game_info`, `parse_snapshot`, `EspnError` |
| `engine.py` | Core | `GameEngine` |
| `coordinator.py` | Runtime | `FootballLightsCoordinator` |
| `director.py`, `effects.py` | Runtime | `LightDirector`, built-in colour flash |
| `__init__.py`, `services.yaml` | Runtime | entry setup/unload, `simulate` service |
| `entity.py`, `sensor.py`, `binary_sensor.py`, `switch.py`, `number.py`, `event.py`, `button.py` | Entities | entity platforms |
| `config_flow.py`, `translations/en.json`, `manifest.json` | Flow | config + options flow, all UI strings |
| `hacs.json`, `README.md`, `LICENSE`, `.gitignore`, `pytest.ini`, `requirements_test.txt`, `.github/workflows/validate.yml` | Flow | packaging |

`espn.py` parsing functions and `engine.py` import nothing from `homeassistant`.

### espn.py

```python
class EspnError(Exception): ...
def parse_game_info(event: dict, league: str) -> GameInfo        # raises EspnError if malformed
def parse_snapshot(event: dict, info: GameInfo) -> Snapshot      # never raises on missing optional fields
class EspnClient:
    def __init__(self, session: aiohttp.ClientSession) -> None
    async def fetch_event(self, league: str, event_id: str) -> dict            # raises EspnError
    async def find_games(self, league: str, *, days: int = 7, query: str | None = None) -> list[GameInfo]
```

Phase mapping: `state == "pre"` → `PRE`; `name == "STATUS_HALFTIME"` → `HALFTIME`; names
containing `DELAY` or `SUSPENDED` → `DELAYED`; `POSTPONED`/`CANCELED` → `OFF`;
`state == "in"` → `IN_PROGRESS`; `state == "post"` → `FINAL`.
`find_games` returns games not yet final, soonest first; `query` is a case-insensitive match
on team names and abbreviations.

### engine.py

```python
class GameEngine:
    def __init__(self, info: GameInfo, *, pregame_window: float = PREGAME_WINDOW) -> None
    def update(self, snap: Snapshot, now: datetime) -> EngineOutput
    possession: Side | None      # sticky
    state: LightState
```

Rules:

1. **First snapshot** sets the baseline: correct state, no events (HA may start mid-game).
2. **Possession is sticky.** When a payload omits it, keep the last known side. Clear it at
   halftime and at final. State is `NEUTRAL` while in progress with no possession known.
3. **Red zone** is `snap.red_zone` (already requires possession in the same payload) →
   `HOME_RED_ZONE` / `AWAY_RED_ZONE`, with `RED_ZONE_ENTER` / `RED_ZONE_EXIT` events.
4. **Scores come from score deltas per side**, not from play text. 6 → `TOUCHDOWN`; 3 →
   `FIELD_GOAL`; 1 → `EXTRA_POINT`; 2 → `SAFETY` if `last_play_type` contains "Safety", else
   `TWO_POINT`; 7 or 8 → `TOUCHDOWN` (missed the intermediate poll); anything else →
   `TOUCHDOWN` if `last_play_type` contains "Touchdown", else `FIELD_GOAL`.
   A decrease → `SCORE_REVERSED`.
5. `PRE` → `PREGAME` inside the pregame window, else `IDLE`. `PRE`→in progress emits
   `GAME_START`. `HALFTIME` → state `HALFTIME`, one `HALFTIME` event; leaving it emits
   `SECOND_HALF_START`. `FINAL` → `HOME_WIN`/`AWAY_WIN` by score, one `FINAL` event.
   `DELAYED` → `NEUTRAL`. `OFF` → `IDLE`.
6. Emit `POSSESSION_CHANGE` when sticky possession changes to a different side.

### coordinator.py

```python
class FootballLightsCoordinator(DataUpdateCoordinator[GameData]):
    info: GameInfo
    director: LightDirector
    broadcast_delay: float                     # seconds; the number entity sets it
    def async_add_event_listener(self, cb: Callable[[GameEvent], None]) -> Callable[[], None]
```

- `entry.runtime_data` is the coordinator.
- Polls `fetch_event` on an adaptive interval: `POLL_FAR_PREGAME`, `POLL_PREGAME` inside the
  window, `LIVE_POLL_INTERVAL` (1 s, not configurable) in progress and delayed, `POLL_HALFTIME`, `POLL_FINAL` after final.
- Each parsed snapshot is released after `broadcast_delay` seconds (`async_call_later`; in
  order; immediately when 0), then: `engine.update` → `async_set_updated_data(GameData)` →
  event listeners → `director.async_handle(output)`.
- A failed poll keeps the last data and logs once per outage (`UpdateFailed`).

### director.py and effects.py

```python
class LightDirector:
    enabled: bool
    async def async_set_enabled(self, enabled: bool) -> None
    async def async_handle(self, output: EngineOutput) -> None
    async def async_simulate(self, kind: str) -> None     # ignores `enabled`
    def async_add_listener(self, cb: Callable[[], None]) -> Callable[[], None]   # enabled changed
    async def async_shutdown(self) -> None
```

- **Base state**: on a state change, activate that state's slot. Fallbacks: `*_red_zone` →
  `*_possession`; `neutral`/`halftime`/`pregame`/`*_win` unset → leave lights as they are.
  Never re-activate the slot that is already showing.
- **Activating a slot**: `script.*` → `script.turn_on`. `scene.*` on the `hue` platform →
  `hue.activate_scene` (`dynamic: true`); anything else → `scene.turn_on`.
- **Red-zone boost**: when `*_red_zone` is unset, `red_zone_boost` is on and the possession
  scene is a Hue scene, activate it with `speed: HUE_BOOST_SPEED`,
  `brightness: HUE_BOOST_BRIGHTNESS`. Leaving the red zone re-activates the plain scene.
- **Celebrations** (`CELEBRATED_EVENTS`): `TOUCHDOWN` → `{side}_touchdown` for
  `touchdown_duration`; `FIELD_GOAL`/`SAFETY` → `{side}_score` for `score_duration`. Slot
  unset → `effects.async_color_flash` on `effect_lights`, alternating the team's `color` and
  `alt_color` once a second (one call per second, so a Hue room group is one bridge command).
  No slot and no effect lights → nothing. Afterwards re-apply the current base state. A new
  celebration replaces a running one. `SCORE_REVERSED` cancels it. Base-state changes during a
  celebration are remembered and applied when it ends.
- **Enable/disable**: enabling snapshots `effect_lights` with `scene.create`
  (`snapshot_entities`) when `restore_after` is on, then applies the current base state.
  Disabling cancels any animation and restores the snapshot. With `auto_enable`, `GAME_START`
  (or first data already in progress) enables it once; `final_hold` minutes after `FINAL` it
  disables itself.
- Service calls are non-blocking and a failure in one never stops the polling loop.

### Entities

One device per config entry (`identifiers={(DOMAIN, entry.entry_id)}`, name
`info.short_name`, `entry_type=SERVICE`). `has_entity_name = True`,
`unique_id = f"{entry.entry_id}_{key}"`, `translation_key = key`.

| Platform | Key | State |
|---|---|---|
| sensor | `game_status` | `GamePhase` value (enum) |
| sensor | `lighting_state` | `LightState` value (enum) |
| sensor | `possession` | team abbreviation, or unknown |
| sensor | `home_score`, `away_score` | int; name placeholder `{team}` = abbreviation |
| sensor | `down_distance` | `down_distance_text` |
| sensor | `last_play` | `last_play_text` (truncated to 255) |
| sensor | `clock` | `status_detail` |
| binary_sensor | `red_zone` | `LightState` is a red-zone state |
| switch | `light_control` | `director.enabled` |
| number | `broadcast_delay` | 0–`MAX_BROADCAST_DELAY` s, restored across restarts |
| event | `game_event` | `event_types` = all `EventType` values; data: side, team, points, scores, text |
| button | `test_home_touchdown`, `test_away_touchdown` | `director.async_simulate` |

### Config flow

1. `user`: `league` (select from `LEAGUES`), `query` (optional team name).
2. `game`: select from `find_games` results, labelled "Auburn at Alabama (Sat Nov 28, 7:30 PM)".
   `unique_id = f"{league}_{event_id}"`. Entry title = game name. `data` = `CONF_LEAGUE`,
   `CONF_EVENT_ID`, `CONF_GAME`.
3. `scenes`: all slots as optional `EntitySelector(domain=["scene", "script"])`, grouped in
   sections for home, away and general with team names in the labels; `effect_lights`
   (lights, multiple); the behaviour options with defaults from `const.py`. Stored in
   `options`.

Options flow shows step 3 again, pre-filled. Changing options reloads the entry.

### Service

`football_lights.simulate`: `config_entry_id`, `kind`. `kind` is a `LightState` value
(`home_red_zone`) or `<side>_<event>` (`away_touchdown`, `home_field_goal`). Shows it on the
lights without touching game state; a celebration returns to the live base state afterwards.

## Tests

- `tests/test_espn.py`, `tests/test_engine.py`: plain pytest, no HA. Cover every engine rule,
  and replay the recordings asserting no exception and sane transitions.
- `tools/replay.py <recording.jsonl>`: prints the state and event timeline of a recording.
- `tests/test_config_flow.py`, `tests/test_director.py`: `pytest-homeassistant-custom-component`
  on Python 3.14 (`uv venv --python 3.14`), ESPN mocked from fixtures.

## Out of scope for v0.1

Follow-a-team mode (auto-select each week's game), NFL-specific rules, turnover and
fourth-down effects, a dashboard card.
