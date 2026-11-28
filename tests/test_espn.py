"""Tests for ESPN parsing and client (plain pytest, no Home Assistant)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from custom_components.football_lights.espn import (
    EspnClient,
    EspnError,
    games_from_events,
    map_phase,
    parse_game_info,
    parse_snapshot,
)
from custom_components.football_lights.models import GameInfo, GamePhase, Side

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


def test_parse_game_info_pregame() -> None:
    info = parse_game_info(load("event_pregame.json"), "college-football")
    assert info.event_id == "401856757"
    assert info.home.id == "333" and info.home.abbreviation == "ALA"
    assert info.away.id == "2" and info.away.abbreviation == "AUB"
    assert info.home.color == "9e1b32" and info.away.alt_color == "f26522"
    assert info.start == datetime(2026, 11, 29, 0, 30, tzinfo=UTC)
    assert info.start.tzinfo is not None
    assert info.short_name == "AUB @ ALA"
    assert info.venue == "Bryant-Denny Stadium"
    assert info.broadcast and "ABC" in info.broadcast
    # Round-trips through the config entry dict.
    assert GameInfo.from_dict(info.to_dict()) == info


def test_parse_snapshot_pregame() -> None:
    event = load("event_pregame.json")
    info = parse_game_info(event, "college-football")
    snap = parse_snapshot(event, info)
    assert snap.phase is GamePhase.PRE
    assert snap.home_score == 0 and snap.away_score == 0
    assert snap.possession is None and snap.red_zone is False
    assert snap.last_play_id is None


def test_parse_snapshot_live() -> None:
    event = load("event_live.json")
    info = parse_game_info(event, "college-football")
    snap = parse_snapshot(event, info)
    assert snap.phase is GamePhase.IN_PROGRESS
    assert snap.period == 4 and snap.clock == "9:52"
    assert snap.status_detail == "9:52 - 4th"
    assert snap.home_score == 14 and snap.away_score == 17
    assert snap.possession is Side.AWAY  # "2579" South Carolina
    assert snap.red_zone is False
    assert snap.down == 2 and snap.distance == 10 and snap.yard_line == 80
    assert snap.down_distance_text == "2nd & 10 at SC 20"
    assert snap.last_play_type == "Pass Incompletion"
    assert snap.last_play_side is Side.AWAY
    assert snap.last_play_id == "401856764603"


def test_red_zone_requires_possession_and_falls_back_to_yard_line() -> None:
    event = load("event_live.json")
    info = parse_game_info(event, "college-football")
    sit = event["competitions"][0]["situation"]

    sit["isRedZone"] = True
    sit.pop("possession")
    assert parse_snapshot(event, info).red_zone is False

    sit["possession"] = "2579"  # away attacks toward 0; yardLine 80 contradicts the flag
    assert parse_snapshot(event, info).red_zone is False
    sit["yardLine"] = 12
    assert parse_snapshot(event, info).red_zone is True

    sit.pop("isRedZone")
    sit["yardLine"] = 15
    assert parse_snapshot(event, info).red_zone is True
    sit["yardLine"] = 50
    assert parse_snapshot(event, info).red_zone is False
    sit["possession"] = "228"  # home attacks toward 100
    sit["yardLine"] = 85
    assert parse_snapshot(event, info).red_zone is True


def test_parse_snapshot_tolerates_missing_fields() -> None:
    info = parse_game_info(load("event_live.json"), "college-football")
    snap = parse_snapshot({"id": "1"}, info)
    assert snap.phase is GamePhase.PRE
    assert snap.home_score == 0


def test_parse_game_info_malformed() -> None:
    with pytest.raises(EspnError):
        parse_game_info({}, "college-football")
    with pytest.raises(EspnError):
        parse_game_info({"id": "1", "competitions": [{"competitors": []}]}, "nfl")
    event = load("event_pregame.json")
    event["date"] = "not a date"
    with pytest.raises(EspnError):
        parse_game_info(event, "college-football")


@pytest.mark.parametrize(
    ("state", "name", "phase"),
    [
        ("pre", "STATUS_SCHEDULED", GamePhase.PRE),
        ("in", "STATUS_IN_PROGRESS", GamePhase.IN_PROGRESS),
        ("in", "STATUS_END_PERIOD", GamePhase.IN_PROGRESS),
        ("in", "STATUS_HALFTIME", GamePhase.HALFTIME),
        ("in", "STATUS_DELAYED", GamePhase.DELAYED),
        ("in", "STATUS_RAIN_DELAY", GamePhase.DELAYED),
        ("in", "STATUS_SUSPENDED", GamePhase.DELAYED),
        ("post", "STATUS_POSTPONED", GamePhase.OFF),
        ("pre", "STATUS_POSTPONED", GamePhase.OFF),
        ("post", "STATUS_CANCELED", GamePhase.OFF),
        ("post", "STATUS_FINAL", GamePhase.FINAL),
    ],
)
def test_map_phase(state: str, name: str, phase: GamePhase) -> None:
    assert map_phase({"type": {"state": state, "name": name}}) is phase


def test_games_from_scoreboard() -> None:
    events = load("scoreboard_sample.json")["events"]
    games = games_from_events(events, "college-football")
    names = [g.short_name for g in games]
    assert "ND @ SYR" not in names  # final
    assert [g.start for g in games] == sorted(g.start for g in games)
    assert "AUB @ ALA" in names

    assert [g.short_name for g in games_from_events(events, "college-football", query="alabama")] == [
        "AUB @ ALA"
    ]
    assert [g.short_name for g in games_from_events(events, "college-football", query="aub")] == [
        "AUB @ ALA"
    ]
    assert games_from_events(events, "college-football", query="zzz") == []


# --- client ---------------------------------------------------------------------


class _Resp:
    def __init__(self, status: int, payload=None, exc: Exception | None = None) -> None:
        self.status = status
        self._payload = payload
        self._exc = exc

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def json(self, content_type=None):
        if self._exc:
            raise self._exc
        return self._payload


class _Session:
    def __init__(self, responder) -> None:
        self.responder = responder
        self.calls: list[tuple[str, dict | None, dict]] = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append((url, params, headers))
        result = self.responder(url, params)
        if isinstance(result, Exception):
            raise result
        return result


async def test_fetch_event_ok() -> None:
    payload = load("event_live.json")
    session = _Session(lambda url, params: _Resp(200, payload))
    data = await EspnClient(session).fetch_event("college-football", "401856764")
    assert data["id"] == payload["id"]
    url, _, headers = session.calls[0]
    assert url.endswith("/college-football/scoreboard/401856764")
    assert headers["User-Agent"] == "ha-football-lights/0.1"


@pytest.mark.parametrize(
    "result",
    [
        _Resp(500, {}),
        _Resp(200, None, ValueError("bad json")),
        _Resp(200, ["not", "a", "dict"]),
        TimeoutError(),
    ],
)
async def test_fetch_event_errors(result) -> None:
    import aiohttp

    session = _Session(lambda url, params: result)
    with pytest.raises(EspnError):
        await EspnClient(session).fetch_event("nfl", "1")
    session = _Session(lambda url, params: aiohttp.ClientConnectionError("down"))
    with pytest.raises(EspnError):
        await EspnClient(session).fetch_event("nfl", "1")


async def test_find_games_one_request_per_day() -> None:
    events = load("scoreboard_sample.json")["events"]
    session = _Session(lambda url, params: _Resp(200, {"events": events}))
    games = await EspnClient(session).find_games("college-football", days=3, query="Auburn")
    assert len(session.calls) == 3
    assert all(c[1]["groups"] == "80" and c[1]["limit"] == "300" for c in session.calls)
    assert len({c[1]["dates"] for c in session.calls}) == 3
    assert [g.event_id for g in games] == ["401856757"]  # de-duplicated

    session = _Session(lambda url, params: _Resp(200, {"events": []}))
    await EspnClient(session).find_games("nfl", days=2)
    assert all("groups" not in c[1] and "limit" not in c[1] for c in session.calls)

    session = _Session(lambda url, params: _Resp(503, {}))
    with pytest.raises(EspnError):
        await EspnClient(session).find_games("nfl", days=2)
