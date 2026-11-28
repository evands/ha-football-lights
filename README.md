# Football Lights

A Home Assistant integration that follows one live football game and changes your lights
to match: a scene for each team while it has the ball, a red-zone variant, and a short
celebration after a touchdown, field goal or safety.

Scores and game status come from ESPN's public scoreboard endpoints (no account or API key).
College football (FBS) and the NFL are supported.

## Install

1. In HACS, open the menu, choose **Custom repositories**, add
   `https://github.com/evands/ha-football-lights` with category **Integration**.
2. Install **Football Lights** and restart Home Assistant.

## Set up

**Settings → Devices & services → Add integration → Football Lights**

1. Pick the league and, optionally, type part of a team name.
2. Pick the game from the list of games in the next week (times in your time zone).
3. Choose a scene or script for each moment you care about. Everything is optional.

Add one entry per game. You can change scenes and timing later from the integration's
**Configure** button.

## Scene slots

| Slot | When it plays | If left empty |
|---|---|---|
| Home / away **has the ball** | That team has possession | Lights stay as they are |
| Home / away **red zone** | That team is inside the opponent's 20 | Uses the "has the ball" scene (boosted if it is a Hue scene) |
| Home / away **touchdown** | Briefly after a touchdown | Flashes the effect lights in team colours |
| Home / away **field goal or safety** | Briefly after a field goal or safety | Flashes the effect lights in team colours |
| Home / away **win** | After the final whistle | Lights stay as they are |
| **Pregame** | The hour before kickoff | Lights stay as they are |
| **Nobody has the ball** | Kickoffs, or when possession is unknown | Lights stay as they are |
| **Halftime** | Halftime | Lights stay as they are |

**Effect lights** are the colour lights flashed for a celebration that has no scene. Scripts
work anywhere a scene does, so you can play a sound or announce the score too.

Light control switches on by itself at kickoff and hands the lights back a few minutes after
the final whistle (both adjustable). The **Light control** switch turns it on or off any time.

## Tip: match your TV

TV and streaming broadcasts run behind the live score, sometimes by 30 seconds or more. Set
the **TV delay** number entity so the lights change when you see the play, not before. All the
game sensors are delayed by the same amount, so nothing spoils the play early.

An easy way to measure it: note the game clock on TV when the **Clock** sensor changes, and
add the difference to the delay.

## Testing your scenes

The **Test home touchdown** and **Test away touchdown** buttons play a celebration right away.
For anything else, call the `football_lights.simulate` action:

```yaml
action: football_lights.simulate
data:
  config_entry_id: <your entry id>
  kind: home_red_zone   # or away_touchdown, home_field_goal, halftime, away_win, ...
```

`kind` is a lighting state (`pregame`, `neutral`, `home_possession`, `away_red_zone`,
`halftime`, `home_win`, ...) or a side plus an event (`home_touchdown`, `away_field_goal`,
`home_safety`). It only changes the lights; the game sensors are untouched.

## Entities

Game status, lighting state, possession, both scores, down and distance, last play and clock
sensors; a red-zone binary sensor; a **Game event** entity you can trigger automations from
(touchdown, field goal, change of possession, halftime, final and more).

## License

MIT. Not affiliated with ESPN.
