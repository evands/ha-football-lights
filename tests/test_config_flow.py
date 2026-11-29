"""Config and options flow tests."""

from __future__ import annotations

from collections.abc import Generator
from datetime import datetime
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.football_lights.const import (
    CONF_EVENT_ID,
    CONF_GAME,
    CONF_LEAGUE,
    DEFAULT_TOUCHDOWN_DURATION,
    DOMAIN,
    LEAGUE_COLLEGE,
)
from custom_components.football_lights.espn import EspnError
from custom_components.football_lights.models import GameInfo, Team

from .conftest import load_fixture

pytestmark = pytest.mark.usefixtures("enable_custom_integrations")

FIND_GAMES = "custom_components.football_lights.config_flow.EspnClient.find_games"


def _game_info() -> GameInfo:
    event = load_fixture("event_pregame.json")
    try:
        from custom_components.football_lights.espn import parse_game_info
    except ImportError:  # pragma: no cover - Core worker's file not ready
        teams = {}
        for comp in event["competitions"][0]["competitors"]:
            t = comp["team"]
            teams[comp["homeAway"]] = Team(
                id=t["id"],
                abbreviation=t["abbreviation"],
                name=t["displayName"],
                short_name=t["shortDisplayName"],
                color=t.get("color"),
                alt_color=t.get("alternateColor"),
            )
        return GameInfo(
            event_id=event["id"],
            league=LEAGUE_COLLEGE,
            name=event["name"],
            short_name=event["shortName"],
            start=datetime.fromisoformat(event["date"].replace("Z", "+00:00")),
            home=teams["home"],
            away=teams["away"],
        )
    return parse_game_info(event, LEAGUE_COLLEGE)


GAME = _game_info()

SCENES_INPUT: dict[str, Any] = {
    "home": {
        "home_possession": "scene.theater_alabama",
        "home_touchdown": "script.alabama_touchdown",
    },
    "away": {"away_possession": "scene.theater_auburn"},
    "general": {"neutral": "scene.theater_neutral", "effect_lights": ["light.theater"]},
    "behavior": {"broadcast_delay": 8},
}


@pytest.fixture(autouse=True)
def mock_setup_entry() -> Generator[AsyncMock]:
    with patch(
        "custom_components.football_lights.async_setup_entry", return_value=True
    ) as mock:
        yield mock


async def _start(hass: HomeAssistant) -> dict[str, Any]:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    return result


async def test_happy_path(hass: HomeAssistant) -> None:
    await hass.config.async_set_time_zone("America/Chicago")
    result = await _start(hass)
    with patch(FIND_GAMES, return_value=[GAME]) as find:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"league": LEAGUE_COLLEGE, "query": "alabama"}
        )
    find.assert_awaited_once_with(LEAGUE_COLLEGE, query="alabama")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "game"
    options = result["data_schema"].schema[CONF_EVENT_ID].config["options"]
    assert options == [
        {"value": "401856757", "label": "Auburn at Alabama (Sat Nov 28, 6:30 PM)"}
    ]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_EVENT_ID: "401856757"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "scenes"
    assert result["description_placeholders"] == {
        "home_team": "Alabama",
        "away_team": "Auburn",
    }

    result = await hass.config_entries.flow.async_configure(result["flow_id"], SCENES_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Auburn Tigers at Alabama Crimson Tide"
    assert result["result"].unique_id == f"{LEAGUE_COLLEGE}_401856757"
    assert result["data"] == {
        CONF_LEAGUE: LEAGUE_COLLEGE,
        CONF_EVENT_ID: "401856757",
        CONF_GAME: GAME.to_dict(),
    }
    opts = result["options"]
    assert opts["home_possession"] == "scene.theater_alabama"
    assert opts["home_touchdown"] == "script.alabama_touchdown"
    assert opts["away_possession"] == "scene.theater_auburn"
    assert opts["effect_lights"] == ["light.theater"]
    assert opts["broadcast_delay"] == 8
    assert opts["touchdown_duration"] == DEFAULT_TOUCHDOWN_DURATION
    assert opts["red_zone_boost"] is True
    assert "home_red_zone" not in opts
    assert not any(k in opts for k in ("home", "away", "general", "behavior"))
    assert GameInfo.from_dict(result["data"][CONF_GAME]) == GAME


async def test_no_games(hass: HomeAssistant) -> None:
    result = await _start(hass)
    with patch(FIND_GAMES, return_value=[]):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"league": LEAGUE_COLLEGE, "query": "nobody"}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "no_games"}


async def test_cannot_connect(hass: HomeAssistant) -> None:
    result = await _start(hass)
    with patch(FIND_GAMES, side_effect=EspnError("boom")):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"league": LEAGUE_COLLEGE}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_connect"}


async def test_duplicate_aborts(hass: HomeAssistant) -> None:
    MockConfigEntry(
        domain=DOMAIN, unique_id=f"{LEAGUE_COLLEGE}_401856757", data={}
    ).add_to_hass(hass)
    result = await _start(hass)
    with patch(FIND_GAMES, return_value=[GAME]):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"league": LEAGUE_COLLEGE}
        )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_EVENT_ID: "401856757"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_options_flow_round_trip(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"{LEAGUE_COLLEGE}_401856757",
        title=GAME.name,
        data={CONF_LEAGUE: LEAGUE_COLLEGE, CONF_EVENT_ID: "401856757", CONF_GAME: GAME.to_dict()},
        options={
            "home_possession": "scene.theater_alabama",
            "away_possession": "scene.theater_auburn",
            "broadcast_delay": 8,
        },
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    assert result["description_placeholders"]["home_team"] == "Alabama"
    home_schema = result["data_schema"].schema
    home_key = next(k for k in home_schema if k == "home")
    inner = home_schema[home_key].schema.schema
    suggested = {str(k): (k.description or {}).get("suggested_value") for k in inner}
    assert suggested["home_possession"] == "scene.theater_alabama"

    # Clear away_possession (the UI omits emptied fields), add a red-zone scene.
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "home": {"home_possession": "scene.theater_alabama", "home_red_zone": "scene.rz"},
            "away": {},
            "general": {},
            "behavior": {"broadcast_delay": 12},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["home_possession"] == "scene.theater_alabama"
    assert entry.options["home_red_zone"] == "scene.rz"
    assert "away_possession" not in entry.options
    assert entry.options["broadcast_delay"] == 12
    assert entry.options["final_hold"] == 10


# ------------------------------------------- red-zone boost options (new fields)
async def _to_scenes(hass: HomeAssistant) -> dict[str, Any]:
    result = await _start(hass)
    with patch(FIND_GAMES, return_value=[GAME]):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"league": LEAGUE_COLLEGE}
        )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_EVENT_ID: "401856757"}
    )
    assert result["step_id"] == "scenes"
    return result


def _section_keys(result: dict[str, Any], name: str) -> dict[str, Any]:
    schema = result["data_schema"].schema
    key = next(k for k in schema if k == name)
    return {str(k): k for k in schema[key].schema.schema}


async def test_config_flow_stores_red_zone_options(hass: HomeAssistant) -> None:
    result = await _to_scenes(hass)
    assert "boost_exclude_lights" in _section_keys(result, "general")
    behavior = _section_keys(result, "behavior")
    assert behavior["red_zone_speed"].default() == 100
    assert behavior["red_zone_brightness_step"].default() == 20

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            **SCENES_INPUT,
            "general": {**SCENES_INPUT["general"], "boost_exclude_lights": ["light.bulb"]},
            "behavior": {"red_zone_speed": 0, "red_zone_brightness_step": 35},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    opts = result["options"]
    assert opts["boost_exclude_lights"] == ["light.bulb"]
    assert "red_zone_speed" in opts and opts["red_zone_speed"] == 0
    assert type(opts["red_zone_speed"]) is int
    assert opts["red_zone_brightness_step"] == 35
    assert type(opts["red_zone_brightness_step"]) is int


async def test_config_flow_red_zone_defaults(hass: HomeAssistant) -> None:
    result = await _to_scenes(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], SCENES_INPUT)
    opts = result["options"]
    assert opts["red_zone_speed"] == 100
    assert opts["red_zone_brightness_step"] == 20
    assert "boost_exclude_lights" not in opts


def _red_zone_entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"{LEAGUE_COLLEGE}_401856757",
        title=GAME.name,
        data={CONF_LEAGUE: LEAGUE_COLLEGE, CONF_EVENT_ID: "401856757", CONF_GAME: GAME.to_dict()},
        options={
            "away_possession": "scene.theater_auburn",
            "effect_lights": ["light.theater"],
            "boost_exclude_lights": ["light.bulb"],
            "red_zone_speed": 50,
            "red_zone_brightness_step": 10,
        },
    )
    entry.add_to_hass(hass)
    return entry


@pytest.mark.parametrize(
    "general",
    [
        {"effect_lights": ["light.theater"], "boost_exclude_lights": []},  # emptied
        {"effect_lights": ["light.theater"]},  # UI omits the emptied field
    ],
)
async def test_options_flow_red_zone_options(
    hass: HomeAssistant, general: dict[str, Any]
) -> None:
    entry = _red_zone_entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    general_keys = _section_keys(result, "general")
    assert general_keys["boost_exclude_lights"].description == {
        "suggested_value": ["light.bulb"]
    }
    behavior = _section_keys(result, "behavior")
    assert behavior["red_zone_speed"].default() == 50
    assert behavior["red_zone_brightness_step"].default() == 10

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "home": {},
            "away": {"away_possession": "scene.theater_auburn"},
            "general": general,
            "behavior": {"red_zone_speed": 0, "red_zone_brightness_step": 40},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert "boost_exclude_lights" not in entry.options
    assert "red_zone_speed" in entry.options and entry.options["red_zone_speed"] == 0
    assert entry.options["red_zone_brightness_step"] == 40


async def test_options_flow_keeps_speed_zero_on_resave(hass: HomeAssistant) -> None:
    """A stored 0 pre-fills as 0 and survives a save that leaves it untouched."""
    entry = _red_zone_entry(hass)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "red_zone_speed": 0}
    )
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert _section_keys(result, "behavior")["red_zone_speed"].default() == 0
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "home": {},
            "away": {"away_possession": "scene.theater_auburn"},
            "general": {"effect_lights": ["light.theater"], "boost_exclude_lights": ["light.bulb"]},
            "behavior": {},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["red_zone_speed"] == 0
    assert entry.options["boost_exclude_lights"] == ["light.bulb"]
