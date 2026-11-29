"""Tests for GameEngine (plain pytest, no Home Assistant)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from custom_components.football_lights.engine import GameEngine
from custom_components.football_lights.espn import parse_game_info, parse_snapshot
from custom_components.football_lights.models import (
    EventType as E,
    GameInfo,
    GamePhase as P,
    LightState as L,
    Side,
    Snapshot,
    Team,
)

KICKOFF = datetime(2026, 11, 29, 0, 30, tzinfo=UTC)
INFO = GameInfo(
    event_id="401856757",
    league="college-football",
    name="Auburn Tigers at Alabama Crimson Tide",
    short_name="AUB @ ALA",
    start=KICKOFF,
    home=Team("333", "ALA", "Alabama Crimson Tide", "Alabama", "9e1b32", "ffffff"),
    away=Team("2", "AUB", "Auburn Tigers", "Auburn", "002b5c", "f26522"),
)
LIVE = Snapshot(phase=P.IN_PROGRESS, period=1)
NOW = KICKOFF + timedelta(minutes=10)
H, A = Side.HOME, Side.AWAY


def run(snaps, now=NOW):
    eng = GameEngine(INFO)
    outs = [eng.update(s, now) for s in snaps]
    return eng, outs


def types(out):
    return [e.type for e in out.events]


# --- rule 1 ---------------------------------------------------------------------


def test_first_snapshot_is_baseline() -> None:
    snap = replace(LIVE, home_score=14, away_score=7, possession=A, red_zone=True)
    eng, (out,) = run([snap])
    assert out.events == ()
    assert out.state is L.AWAY_RED_ZONE
    assert eng.possession is A
    # A following identical poll emits nothing either.
    assert eng.update(snap, NOW).events == ()


def test_first_snapshot_halftime_and_final() -> None:
    _, (out,) = run([Snapshot(phase=P.HALFTIME, home_score=3)])
    assert out.state is L.HALFTIME and out.events == ()
    _, (out,) = run([Snapshot(phase=P.FINAL, home_score=3, away_score=10)])
    assert out.state is L.AWAY_WIN and out.events == ()


# --- rule 2 + 6 ------------------------------------------------------------------


def test_sticky_possession_and_change_events() -> None:
    eng, outs = run(
        [
            replace(LIVE),  # no possession known
            replace(LIVE, possession=H),
            replace(LIVE),  # omitted (timeout): stays HOME
            replace(LIVE, possession=H),  # same side: no event
            replace(LIVE, possession=A),
        ]
    )
    assert [o.state for o in outs] == [
        L.NEUTRAL,
        L.HOME_POSSESSION,
        L.HOME_POSSESSION,
        L.HOME_POSSESSION,
        L.AWAY_POSSESSION,
    ]
    assert types(outs[1]) == [E.POSSESSION_CHANGE] and outs[1].events[0].side is H
    assert outs[2].events == () and outs[3].events == ()
    assert types(outs[4]) == [E.POSSESSION_CHANGE] and outs[4].events[0].side is A
    assert eng.possession is A


# --- rule 3 ------------------------------------------------------------------------


def test_red_zone_enter_and_exit() -> None:
    _, outs = run(
        [
            replace(LIVE, possession=H),
            replace(LIVE, possession=H, red_zone=True),
            replace(LIVE, possession=H, red_zone=True),
            replace(LIVE, possession=A),  # turnover on downs
        ]
    )
    assert outs[1].state is L.HOME_RED_ZONE
    assert types(outs[1]) == [E.RED_ZONE_ENTER] and outs[1].events[0].side is H
    assert outs[2].events == ()
    assert outs[3].state is L.AWAY_POSSESSION
    assert set(types(outs[3])) == {E.POSSESSION_CHANGE, E.RED_ZONE_EXIT}
    assert next(e for e in outs[3].events if e.type is E.RED_ZONE_EXIT).side is H


def test_red_zone_exit_after_touchdown_keeps_sticky_possession() -> None:
    _, outs = run(
        [
            replace(LIVE, possession=A, red_zone=True),
            replace(LIVE, away_score=6, last_play_type="Rushing Touchdown"),
        ]
    )
    assert outs[1].state is L.AWAY_POSSESSION
    assert types(outs[1]) == [E.TOUCHDOWN, E.RED_ZONE_EXIT]


# --- rule 4 --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("delta", "play", "expected"),
    [
        (6, "Passing Touchdown", E.TOUCHDOWN),
        (6, None, E.TOUCHDOWN),
        (3, "Field Goal Good", E.FIELD_GOAL),
        (1, "Extra Point Good", E.EXTRA_POINT),
        (2, "Safety", E.SAFETY),
        (2, "Two-Point Pass Conversion", E.TWO_POINT),
        (2, None, E.SAFETY),  # no preceding touchdown by this side
        (2, "Pass Reception", E.SAFETY),
        (7, "Rushing Touchdown", E.TOUCHDOWN),
        (8, "Two-Point Rush", E.TOUCHDOWN),
        (9, "Field Goal Good", E.FIELD_GOAL),
        (9, "Passing Touchdown", E.TOUCHDOWN),
        (4, None, E.FIELD_GOAL),
    ],
)
@pytest.mark.parametrize("side", [H, A])
def test_score_deltas(delta, play, expected, side) -> None:
    base = replace(LIVE, home_score=10, away_score=10)
    after = replace(
        base,
        home_score=10 + (delta if side is H else 0),
        away_score=10 + (delta if side is A else 0),
        last_play_type=play,
        last_play_text="text",
    )
    _, (_, out) = run([base, after])
    (event,) = out.events
    assert event.type is expected
    assert event.side is side
    assert event.points == delta
    assert (event.home_score, event.away_score) == (after.home_score, after.away_score)
    assert event.text == "text"


def test_two_point_after_touchdown_with_stale_play_type() -> None:
    # ESPN updates the score a poll before lastPlay (seen in recordings).
    _, outs = run(
        [
            LIVE,
            replace(LIVE, away_score=6, last_play_type="Pass Reception"),
            replace(LIVE, away_score=8, last_play_type="Passing Touchdown"),
            replace(LIVE, away_score=8, home_score=2, last_play_type="Punt"),
        ]
    )
    assert types(outs[1]) == [E.TOUCHDOWN]
    assert types(outs[2]) == [E.TWO_POINT]
    assert types(outs[3]) == [E.SAFETY]  # home never scored a touchdown before


def test_red_zone_ignores_transient_yardline_zero() -> None:
    """Recording 401858542: home at own 8, one payload with yardLine 0 + isRedZone."""
    from custom_components.football_lights.espn import parse_snapshot as ps

    event = {
        "status": {"type": {"state": "in", "name": "STATUS_IN_PROGRESS"}},
        "competitions": [
            {
                "competitors": [
                    {"homeAway": "home", "score": "14", "team": {"id": "333"}},
                    {"homeAway": "away", "score": "3", "team": {"id": "2"}},
                ],
                "situation": {"possession": "333", "yardLine": 0, "isRedZone": True},
            }
        ],
    }
    assert ps(event, INFO).red_zone is False
    event["competitions"][0]["situation"]["yardLine"] = 92
    assert ps(event, INFO).red_zone is True
    event["competitions"][0]["situation"]["yardLine"] = 8  # flag contradicts yard line
    assert ps(event, INFO).red_zone is False


def test_both_sides_score_in_one_poll() -> None:
    _, (_, out) = run([LIVE, replace(LIVE, home_score=3, away_score=7)])
    assert {(e.type, e.side) for e in out.events} == {(E.FIELD_GOAL, H), (E.TOUCHDOWN, A)}


def test_score_reversed() -> None:
    _, outs = run(
        [
            replace(LIVE, home_score=7),
            replace(LIVE, home_score=13, last_play_type="Passing Touchdown"),
            replace(LIVE, home_score=7),
        ]
    )
    assert types(outs[1]) == [E.TOUCHDOWN]
    (ev,) = outs[2].events
    assert ev.type is E.SCORE_REVERSED and ev.side is H and ev.points == -6


# --- rule 5 ------------------------------------------------------------------------------


def test_pregame_window_and_game_start() -> None:
    pre = Snapshot(phase=P.PRE)
    eng = GameEngine(INFO, pregame_window=3600)
    assert eng.update(pre, KICKOFF - timedelta(hours=2)).state is L.IDLE
    out = eng.update(pre, KICKOFF - timedelta(minutes=59))
    assert out.state is L.PREGAME and out.events == ()
    out = eng.update(replace(LIVE), KICKOFF + timedelta(seconds=30))
    assert out.state is L.NEUTRAL and types(out) == [E.GAME_START]


def test_custom_pregame_window() -> None:
    eng = GameEngine(INFO, pregame_window=600)
    assert eng.update(Snapshot(phase=P.PRE), KICKOFF - timedelta(minutes=20)).state is L.IDLE
    assert eng.update(Snapshot(phase=P.PRE), KICKOFF - timedelta(minutes=5)).state is L.PREGAME


def test_halftime_and_second_half() -> None:
    eng, outs = run(
        [
            replace(LIVE, period=2, possession=H, red_zone=True),
            Snapshot(phase=P.HALFTIME, period=2),
            Snapshot(phase=P.HALFTIME, period=2),
            replace(LIVE, period=3),
            replace(LIVE, period=3, possession=A),
        ]
    )
    assert outs[1].state is L.HALFTIME
    assert E.HALFTIME in types(outs[1]) and E.RED_ZONE_EXIT in types(outs[1])
    assert outs[2].events == ()
    # Possession cleared at halftime: second half starts neutral.
    assert outs[3].state is L.NEUTRAL and types(outs[3]) == [E.SECOND_HALF_START]
    assert types(outs[4]) == [E.POSSESSION_CHANGE]


def test_final_and_winner() -> None:
    eng, outs = run(
        [
            replace(LIVE, period=4, home_score=21, away_score=24, possession=H),
            Snapshot(phase=P.FINAL, period=4, home_score=21, away_score=24),
            Snapshot(phase=P.FINAL, period=4, home_score=21, away_score=24),
        ]
    )
    assert outs[1].state is L.AWAY_WIN
    (ev,) = outs[1].events
    assert ev.type is E.FINAL and ev.side is A
    assert outs[2].events == ()
    assert eng.possession is None

    _, outs = run([LIVE, Snapshot(phase=P.FINAL, home_score=30, away_score=3)])
    assert outs[1].state is L.HOME_WIN
    assert types(outs[1])[-1] is E.FINAL


def test_final_with_last_second_score() -> None:
    _, outs = run(
        [
            replace(LIVE, period=4, home_score=21, away_score=20),
            Snapshot(phase=P.FINAL, home_score=21, away_score=23, last_play_type="Field Goal Good"),
        ]
    )
    assert types(outs[1]) == [E.FIELD_GOAL, E.FINAL]
    assert outs[1].state is L.AWAY_WIN


def test_delayed_and_off() -> None:
    eng, outs = run(
        [
            replace(LIVE, possession=H),
            Snapshot(phase=P.DELAYED),
            replace(LIVE),
        ]
    )
    assert outs[1].state is L.NEUTRAL and outs[1].events == ()
    assert outs[2].state is L.HOME_POSSESSION  # possession survives a delay

    _, (out,) = run([Snapshot(phase=P.OFF)])
    assert out.state is L.IDLE
    _, outs = run([Snapshot(phase=P.PRE), Snapshot(phase=P.OFF)])
    assert outs[1].state is L.IDLE and outs[1].events == ()


# --- recordings --------------------------------------------------------------------------

RECORDINGS = sorted((Path(__file__).parent / "fixtures" / "recordings").glob("*.jsonl"))
SCORE_EVENTS = {E.TOUCHDOWN, E.FIELD_GOAL, E.SAFETY, E.EXTRA_POINT, E.TWO_POINT}


def read_recording(path: Path) -> list[tuple[float, dict]]:
    rows = []
    for line in path.read_text().splitlines():
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue  # recorder may be mid-write on the last line
        if isinstance(obj, dict) and isinstance(obj.get("event"), dict):
            rows.append((obj["t"], obj["event"]))
    return rows


@pytest.mark.parametrize("path", RECORDINGS, ids=[p.stem for p in RECORDINGS])
def test_replay_recording(path: Path) -> None:
    rows = read_recording(path)
    if not rows:
        pytest.skip("empty recording")
    info = parse_game_info(rows[0][1], "college-football")
    eng = GameEngine(info)
    prev = None
    for t, event in rows:
        snap = parse_snapshot(event, info)
        out = eng.update(snap, datetime.fromtimestamp(t, UTC))
        assert isinstance(out.state, L)
        assert out.state is eng.state
        for ev in out.events:
            assert isinstance(ev.type, E)
            if ev.type in SCORE_EVENTS:
                assert prev is not None
                assert ev.side in (H, A)
                assert 1 <= ev.points <= 9, ev
                assert snap.score(ev.side) - prev.score(ev.side) == ev.points
            if ev.type is E.SCORE_REVERSED:
                assert ev.points < 0
        if snap.phase is P.IN_PROGRESS:
            assert out.state in {
                L.NEUTRAL,
                L.HOME_POSSESSION,
                L.AWAY_POSSESSION,
                L.HOME_RED_ZONE,
                L.AWAY_RED_ZONE,
            }
        prev = snap


def test_parse_every_recorded_payload() -> None:
    for path in RECORDINGS:
        rows = read_recording(path)
        if not rows:
            continue
        info = parse_game_info(rows[0][1], "college-football")
        for _, event in rows:
            assert parse_game_info(event, "college-football").event_id == info.event_id
            parse_snapshot(event, info)


# --- feed glitches: a score that dips and comes back ------------------------------


def _timed(steps):
    """Run (minutes after NOW, snapshot) pairs through one engine."""
    eng = GameEngine(INFO)
    return [eng.update(s, NOW + timedelta(minutes=m)) for m, s in steps]


def test_score_glitch_dip_and_return_is_not_a_touchdown() -> None:
    # Seen live (OU @ MIZ, 2026-11-28): 21 -> 24 field goal, five minutes later the
    # feed showed 18 for several minutes, then went back to 24.
    outs = _timed(
        [
            (0, replace(LIVE, away_score=21)),
            (1, replace(LIVE, away_score=24, last_play_type="Field Goal Good")),
            (6, replace(LIVE, away_score=18, last_play_type="End Period")),
            (13, replace(LIVE, away_score=24, last_play_type="Field Goal Good")),
            (20, replace(LIVE, away_score=31, last_play_type="Passing Touchdown")),
        ]
    )
    assert types(outs[1]) == [E.FIELD_GOAL]
    assert types(outs[2]) == [E.SCORE_REVERSED]
    assert types(outs[3]) == []  # the feed correcting itself
    assert types(outs[4]) == [E.TOUCHDOWN]  # real scores still count afterwards


def test_score_glitch_partial_return_then_beyond() -> None:
    outs = _timed(
        [
            (0, replace(LIVE, home_score=24)),
            (10, replace(LIVE, home_score=18)),
            (11, replace(LIVE, home_score=21)),  # still below the old score
            (12, replace(LIVE, home_score=27, last_play_type="Field Goal Good")),
        ]
    )
    assert types(outs[2]) == []
    (ev,) = outs[3].events  # only the 3 points beyond 24 are new
    assert ev.type is E.FIELD_GOAL and ev.points == 3 and ev.side is H


def test_overturned_touchdown_then_real_touchdown_celebrates() -> None:
    # A replay review takes the same points off within minutes of the play.
    outs = _timed(
        [
            (0, replace(LIVE, home_score=7)),
            (1, replace(LIVE, home_score=13, last_play_type="Passing Touchdown")),
            (2, replace(LIVE, home_score=7)),
            (9, replace(LIVE, home_score=13, last_play_type="Rushing Touchdown")),
        ]
    )
    assert types(outs[1]) == [E.TOUCHDOWN]
    assert types(outs[2]) == [E.SCORE_REVERSED]
    assert types(outs[3]) == [E.TOUCHDOWN]


def test_recorded_score_glitch_does_not_fire_touchdown() -> None:
    path = Path(__file__).parent / "fixtures" / "recordings" / "401856763.jsonl"
    rows = read_recording(path)
    info = parse_game_info(rows[0][1], "college-football")
    eng = GameEngine(info)
    scores = []
    for t, payload in rows:
        out = eng.update(parse_snapshot(payload, info), datetime.fromtimestamp(t, UTC))
        scores += [(e.type, e.side, e.points) for e in out.events if e.points]
    # Oklahoma (away) scored one touchdown in the recorded stretch; the 18 -> 24
    # correction near the end must not add a second.
    assert [s for s in scores if s[0] is E.TOUCHDOWN and s[1] is A] == [(E.TOUCHDOWN, A, 6)]
    assert (E.SCORE_REVERSED, A, -6) in scores
