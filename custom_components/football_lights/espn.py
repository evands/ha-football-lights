"""ESPN API client and payload parsing.

The parsing functions import nothing from Home Assistant so they can be tested
with plain pytest. ``EspnClient`` needs only an ``aiohttp.ClientSession``.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import aiohttp

from .const import (
    COLLEGE_FBS_GROUP,
    ESPN_EVENT_URL,
    ESPN_SCOREBOARD_URL,
    LEAGUE_COLLEGE,
    LIVE_REQUEST_TIMEOUT,
    REQUEST_TIMEOUT,
)
from .models import GameInfo, GamePhase, Side, Snapshot, Team

USER_AGENT = "ha-football-lights/0.1"
_EASTERN = ZoneInfo("America/New_York")


class EspnError(Exception):
    """ESPN request failed or returned something we cannot use."""


# --- helpers -------------------------------------------------------------------


def _parse_datetime(value: Any) -> datetime:
    """Parse ESPN dates such as ``2026-11-29T00:30Z`` to an aware UTC datetime."""
    if not isinstance(value, str) or not value:
        raise EspnError(f"missing or invalid date: {value!r}")
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as err:
        raise EspnError(f"invalid date: {value!r}") from err
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _int(value: Any, default: int | None = None) -> int | None:
    if value is None or value == "":
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text or None


def _competition(event: dict) -> dict:
    comps = event.get("competitions") if isinstance(event, dict) else None
    if isinstance(comps, list) and comps and isinstance(comps[0], dict):
        return comps[0]
    return {}


def _status(event: dict) -> dict:
    status = event.get("status")
    if not isinstance(status, dict):
        status = _competition(event).get("status")
    return status if isinstance(status, dict) else {}


def _competitors(event: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for comp in _competition(event).get("competitors") or []:
        if isinstance(comp, dict) and comp.get("homeAway") in ("home", "away"):
            out[comp["homeAway"]] = comp
    return out


def _team(comp: dict) -> Team:
    team = comp.get("team")
    if not isinstance(team, dict) or not team.get("id"):
        raise EspnError("competitor without team id")
    name = team.get("displayName") or team.get("name") or str(team["id"])
    return Team(
        id=str(team["id"]),
        abbreviation=team.get("abbreviation") or name[:4].upper(),
        name=name,
        short_name=team.get("shortDisplayName") or name,
        color=_str(team.get("color")),
        alt_color=_str(team.get("alternateColor")),
    )


def map_phase(status: dict) -> GamePhase:
    """Map ESPN ``status`` to a ``GamePhase`` (see DESIGN.md)."""
    stype = status.get("type") if isinstance(status, dict) else None
    stype = stype if isinstance(stype, dict) else {}
    state = (stype.get("state") or "").lower()
    name = (stype.get("name") or "").upper()
    if state == "pre" and not ("POSTPONED" in name or "CANCELED" in name):
        return GamePhase.PRE
    if name == "STATUS_HALFTIME":
        return GamePhase.HALFTIME
    if "DELAY" in name or "SUSPENDED" in name:
        return GamePhase.DELAYED
    if "POSTPONED" in name or "CANCELED" in name or "CANCELLED" in name:
        return GamePhase.OFF
    if state == "in":
        return GamePhase.IN_PROGRESS
    if state == "post":
        return GamePhase.FINAL
    return GamePhase.PRE


# --- parsing --------------------------------------------------------------------


def parse_game_info(event: dict, league: str) -> GameInfo:
    """Static game facts. Raises ``EspnError`` if the payload is malformed."""
    if not isinstance(event, dict) or not event.get("id"):
        raise EspnError("event without id")
    comps = _competitors(event)
    if "home" not in comps or "away" not in comps:
        raise EspnError("event without home and away competitors")
    home = _team(comps["home"])
    away = _team(comps["away"])
    comp = _competition(event)
    start = _parse_datetime(event.get("date") or comp.get("date") or comp.get("startDate"))

    venue = comp.get("venue") if isinstance(comp.get("venue"), dict) else {}
    broadcast: str | None = None
    names: list[str] = []
    for item in comp.get("broadcasts") or []:
        if isinstance(item, dict):
            names.extend(str(n) for n in item.get("names") or [])
    if names:
        broadcast = ", ".join(names)
    elif comp.get("broadcast"):
        broadcast = str(comp["broadcast"])

    return GameInfo(
        event_id=str(event["id"]),
        league=league,
        name=event.get("name") or f"{away.name} at {home.name}",
        short_name=event.get("shortName") or f"{away.abbreviation} @ {home.abbreviation}",
        start=start,
        home=home,
        away=away,
        venue=_str(venue.get("fullName")),
        broadcast=broadcast,
    )


def parse_snapshot(event: dict, info: GameInfo) -> Snapshot:
    """Normalise one poll. Never raises on missing optional fields."""
    status = _status(event)
    stype = status.get("type") if isinstance(status.get("type"), dict) else {}
    comps = _competitors(event)

    def score(side: str) -> int:
        return _int((comps.get(side) or {}).get("score"), 0) or 0

    comp = _competition(event)
    sit = comp.get("situation")
    sit = sit if isinstance(sit, dict) else {}

    possession = info.side_of(_str(sit.get("possession")))
    yard_line = _int(sit.get("yardLine"))

    red_zone = False
    if possession is not None:
        flag = sit.get("isRedZone")
        # yardLine counts from the home goal line: home attacks toward 100.
        by_yard = None
        if yard_line is not None and 0 < yard_line < 100:
            by_yard = yard_line >= 80 if possession is Side.HOME else yard_line <= 20
        if isinstance(flag, bool):
            # ESPN sometimes sends a transient half-built situation (yardLine 0, no
            # downDistanceText, isRedZone true) mid-drive. Only trust a true flag
            # when the yard line agrees, or when there is no yard line at all.
            red_zone = flag and (by_yard is not False) and yard_line not in (0, 100)
        elif by_yard is not None:
            red_zone = by_yard

    last = sit.get("lastPlay")
    last = last if isinstance(last, dict) else {}
    ltype = last.get("type") if isinstance(last.get("type"), dict) else {}
    lteam = last.get("team") if isinstance(last.get("team"), dict) else {}

    return Snapshot(
        phase=map_phase(status),
        period=_int(status.get("period"), 0) or 0,
        clock=str(status.get("displayClock") or ""),
        status_detail=str(stype.get("shortDetail") or stype.get("detail") or ""),
        home_score=score("home"),
        away_score=score("away"),
        possession=possession,
        red_zone=red_zone,
        down=_int(sit.get("down")),
        distance=_int(sit.get("distance")),
        yard_line=yard_line,
        down_distance_text=_str(sit.get("downDistanceText")),
        last_play_id=_str(last.get("id")),
        last_play_type=_str(ltype.get("text")),
        last_play_text=_str(last.get("text")),
        last_play_side=info.side_of(_str(lteam.get("id"))),
        last_play_score_value=_int(last.get("scoreValue"), 0) or 0,
    )


# --- client -----------------------------------------------------------------------


class EspnClient:
    """Thin async wrapper around the public ESPN site API."""

    def __init__(self, session: aiohttp.ClientSession) -> None:
        self._session = session

    async def _get(
        self,
        url: str,
        params: dict[str, str] | None = None,
        timeout: float = REQUEST_TIMEOUT,
    ) -> dict:
        try:
            async with self._session.get(
                url,
                params=params,
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                if resp.status != 200:
                    raise EspnError(f"ESPN returned HTTP {resp.status} for {url}")
                data = await resp.json(content_type=None)
        except EspnError:
            raise
        except (aiohttp.ClientError, TimeoutError, asyncio.TimeoutError) as err:
            raise EspnError(f"ESPN request failed: {err!r}") from err
        except ValueError as err:  # JSON decode
            raise EspnError(f"ESPN returned invalid JSON: {err}") from err
        if not isinstance(data, dict):
            raise EspnError("ESPN returned a non-object payload")
        return data

    async def fetch_event(self, league: str, event_id: str) -> dict:
        """One event payload (same shape as a scoreboard ``events`` entry)."""
        return await self._get(
            ESPN_EVENT_URL.format(league=league, event_id=event_id),
            timeout=LIVE_REQUEST_TIMEOUT,
        )

    async def find_games(
        self, league: str, *, days: int = 7, query: str | None = None
    ) -> list[GameInfo]:
        """Games in the next ``days`` US-Eastern calendar days that are not final.

        ESPN rejects date ranges (HTTP 400, checked 2026-11-28), so this makes one
        request per day, concurrently.
        """
        today = datetime.now(_EASTERN).date()
        url = ESPN_SCOREBOARD_URL.format(league=league)

        async def one_day(offset: int) -> list[dict]:
            params = {"dates": (today + timedelta(days=offset)).strftime("%Y%m%d")}
            if league == LEAGUE_COLLEGE:
                params["groups"] = COLLEGE_FBS_GROUP
                params["limit"] = "300"
            data = await self._get(url, params)
            events = data.get("events")
            return events if isinstance(events, list) else []

        results = await asyncio.gather(
            *(one_day(i) for i in range(max(1, days))), return_exceptions=True
        )
        errors = [r for r in results if isinstance(r, BaseException)]
        if errors and len(errors) == len(results):
            err = errors[0]
            raise err if isinstance(err, EspnError) else EspnError(str(err))

        events: list[dict] = []
        for r in results:
            if not isinstance(r, BaseException):
                events.extend(r)
        return games_from_events(events, league, query=query)


def games_from_events(
    events: list[dict], league: str, *, query: str | None = None
) -> list[GameInfo]:
    """Filter scoreboard events to not-final games matching ``query``, soonest first."""
    needle = (query or "").strip().lower()
    seen: set[str] = set()
    games: list[GameInfo] = []
    for event in events:
        try:
            phase = map_phase(_status(event))
            if phase in (GamePhase.FINAL, GamePhase.OFF):
                continue
            info = parse_game_info(event, league)
        except EspnError:
            continue
        if info.event_id in seen:
            continue
        if needle:
            hay = " ".join(
                [
                    info.name,
                    info.short_name,
                    *(
                        f"{t.name} {t.short_name} {t.abbreviation}"
                        for t in (info.home, info.away)
                    ),
                ]
            ).lower()
            if needle not in hay:
                continue
        seen.add(info.event_id)
        games.append(info)
    games.sort(key=lambda g: g.start)
    return games
