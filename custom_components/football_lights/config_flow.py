"""Config and options flow for Football Lights."""

from __future__ import annotations

from datetime import datetime
from typing import Any

try:  # Home Assistant 2026.10+ validates with probatio (voluptuous-compatible)
    import probatio as vol
except ImportError:  # pragma: no cover
    import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
)
from homeassistant.util import dt as dt_util

from .const import (
    CONF_AUTO_ENABLE,
    CONF_BROADCAST_DELAY,
    CONF_BOOST_EXCLUDE,
    CONF_DYNAMIC_SCENES,
    CONF_EFFECT_LIGHTS,
    CONF_EVENT_ID,
    CONF_FINAL_HOLD,
    CONF_GAME,
    CONF_LEAGUE,
    CONF_POLL_INTERVAL,
    CONF_RED_ZONE_BOOST,
    CONF_RED_ZONE_BRIGHTNESS_STEP,
    CONF_RED_ZONE_SPEED,
    DEFAULT_RED_ZONE_BRIGHTNESS_STEP,
    DEFAULT_RED_ZONE_SPEED,
    CONF_RESTORE_AFTER,
    CONF_SCORE_DURATION,
    CONF_TOUCHDOWN_DURATION,
    DEFAULT_AUTO_ENABLE,
    DEFAULT_BROADCAST_DELAY,
    DEFAULT_FINAL_HOLD,
    DEFAULT_DYNAMIC_SCENES,
    DEFAULT_POLL_INTERVAL,
    MIN_POLL_INTERVAL,
    DEFAULT_RED_ZONE_BOOST,
    DEFAULT_RESTORE_AFTER,
    DEFAULT_SCORE_DURATION,
    DEFAULT_TOUCHDOWN_DURATION,
    DOMAIN,
    GENERAL_SLOTS,
    LEAGUE_COLLEGE,
    LEAGUES,
    MAX_BROADCAST_DELAY,
    SIDE_SLOT_SUFFIXES,
)
from .espn import EspnClient, EspnError
from .models import GameInfo

CONF_QUERY = "query"
CONF_HOME_SECTION = "home"
CONF_AWAY_SECTION = "away"
CONF_GENERAL_SECTION = "general"
CONF_BEHAVIOR_SECTION = "behavior"

_SLOT_SELECTOR = EntitySelector(EntitySelectorConfig(domain=["scene", "script"]))
_LIGHTS_SELECTOR = EntitySelector(EntitySelectorConfig(domain="light", multiple=True))


def _seconds(minimum: int, maximum: int, unit: str = "s") -> NumberSelector:
    return NumberSelector(
        NumberSelectorConfig(
            min=minimum,
            max=maximum,
            step=1,
            unit_of_measurement=unit,
            mode=NumberSelectorMode.BOX,
        )
    )


#: (key, default, selector) for the behaviour section.
_BEHAVIOR_FIELDS: tuple[tuple[str, Any, Any], ...] = (
    (CONF_TOUCHDOWN_DURATION, DEFAULT_TOUCHDOWN_DURATION, _seconds(3, 120)),
    (CONF_SCORE_DURATION, DEFAULT_SCORE_DURATION, _seconds(3, 120)),
    (CONF_BROADCAST_DELAY, DEFAULT_BROADCAST_DELAY, _seconds(0, MAX_BROADCAST_DELAY)),
    (CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL, _seconds(MIN_POLL_INTERVAL, 60)),
    (CONF_FINAL_HOLD, DEFAULT_FINAL_HOLD, _seconds(0, 120, "min")),
    (CONF_DYNAMIC_SCENES, DEFAULT_DYNAMIC_SCENES, BooleanSelector()),
    (CONF_RED_ZONE_BOOST, DEFAULT_RED_ZONE_BOOST, BooleanSelector()),
    (CONF_RED_ZONE_SPEED, DEFAULT_RED_ZONE_SPEED, _seconds(0, 100, "%")),
    (
        CONF_RED_ZONE_BRIGHTNESS_STEP,
        DEFAULT_RED_ZONE_BRIGHTNESS_STEP,
        _seconds(0, 100, "%"),
    ),
    (CONF_AUTO_ENABLE, DEFAULT_AUTO_ENABLE, BooleanSelector()),
    (CONF_RESTORE_AFTER, DEFAULT_RESTORE_AFTER, BooleanSelector()),
)
_INT_KEYS = {key for key, default, _ in _BEHAVIOR_FIELDS if not isinstance(default, bool)}


def game_label(info: GameInfo) -> str:
    """'Auburn at Alabama (Sat Nov 28, 7:30 PM)' in HA's local time zone."""
    local: datetime = dt_util.as_local(info.start)
    hour = local.hour % 12 or 12
    when = f"{local:%a %b} {local.day}, {hour}:{local:%M %p}"
    return f"{info.away.short_name} at {info.home.short_name} ({when})"


def _slot_field(key: str, current: dict[str, Any]) -> vol.Optional:
    if current.get(key):
        return vol.Optional(key, description={"suggested_value": current[key]})
    return vol.Optional(key)


def scenes_schema(current: dict[str, Any]) -> vol.Schema:
    """Step-3 schema. ``current`` pre-fills it (empty for a new entry)."""

    def side(name: str) -> vol.Schema:
        return vol.Schema(
            {
                _slot_field(f"{name}_{suffix}", current): _SLOT_SELECTOR
                for suffix in SIDE_SLOT_SUFFIXES
            }
        )

    general: dict[Any, Any] = {_slot_field(key, current): _SLOT_SELECTOR for key in GENERAL_SLOTS}
    general[_slot_field(CONF_EFFECT_LIGHTS, current)] = _LIGHTS_SELECTOR
    general[_slot_field(CONF_BOOST_EXCLUDE, current)] = _LIGHTS_SELECTOR

    behavior = {
        vol.Optional(key, default=current.get(key, default)): selector
        for key, default, selector in _BEHAVIOR_FIELDS
    }

    return vol.Schema(
        {
            vol.Required(CONF_HOME_SECTION): section(side("home"), {"collapsed": False}),
            vol.Required(CONF_AWAY_SECTION): section(side("away"), {"collapsed": False}),
            vol.Required(CONF_GENERAL_SECTION): section(
                vol.Schema(general), {"collapsed": False}
            ),
            vol.Required(CONF_BEHAVIOR_SECTION): section(
                vol.Schema(behavior), {"collapsed": True}
            ),
        }
    )


def flatten_options(user_input: dict[str, Any]) -> dict[str, Any]:
    """Merge the section dicts into one options dict, dropping emptied fields."""
    options: dict[str, Any] = {}
    for value in user_input.values():
        if isinstance(value, dict):
            options.update(value)
    for key in list(options):
        value = options[key]
        if value is None or value == "" or value == []:
            del options[key]
        elif key in _INT_KEYS:
            options[key] = int(value)
    return options


def _placeholders(info: GameInfo) -> dict[str, str]:
    return {"home_team": info.home.short_name, "away_team": info.away.short_name}


class FootballLightsConfigFlow(ConfigFlow, domain=DOMAIN):
    """Pick a league, pick a game, map scenes."""

    VERSION = 1

    def __init__(self) -> None:
        self._league: str = LEAGUE_COLLEGE
        self._games: dict[str, GameInfo] = {}
        self._game: GameInfo | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> FootballLightsOptionsFlow:
        return FootballLightsOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            self._league = user_input[CONF_LEAGUE]
            query = (user_input.get(CONF_QUERY) or "").strip() or None
            client = EspnClient(async_get_clientsession(self.hass))
            try:
                games = await client.find_games(self._league, query=query)
            except EspnError:
                errors["base"] = "cannot_connect"
            else:
                if games:
                    self._games = {g.event_id: g for g in games}
                    return await self.async_step_game()
                errors["base"] = "no_games"

        schema = vol.Schema(
            {
                vol.Required(CONF_LEAGUE, default=self._league): SelectSelector(
                    SelectSelectorConfig(
                        options=[
                            SelectOptionDict(value=k, label=v) for k, v in LEAGUES.items()
                        ],
                        mode=SelectSelectorMode.LIST,
                        translation_key=CONF_LEAGUE,
                    )
                ),
                vol.Optional(CONF_QUERY): TextSelector(),
            }
        )
        if user_input is not None:
            schema = self.add_suggested_values_to_schema(schema, user_input)
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_game(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None and CONF_EVENT_ID in user_input:
            info = self._games[user_input[CONF_EVENT_ID]]
            await self.async_set_unique_id(f"{self._league}_{info.event_id}")
            self._abort_if_unique_id_configured()
            self._game = info
            return await self.async_step_scenes()

        schema = vol.Schema(
            {
                vol.Required(CONF_EVENT_ID): SelectSelector(
                    SelectSelectorConfig(
                        options=[
                            SelectOptionDict(value=g.event_id, label=game_label(g))
                            for g in self._games.values()
                        ],
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                )
            }
        )
        return self.async_show_form(step_id="game", data_schema=schema)

    async def async_step_scenes(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        assert self._game is not None
        info = self._game
        if user_input is not None:
            return self.async_create_entry(
                title=info.name,
                data={
                    CONF_LEAGUE: self._league,
                    CONF_EVENT_ID: info.event_id,
                    CONF_GAME: info.to_dict(),
                },
                options=flatten_options(user_input),
            )
        return self.async_show_form(
            step_id="scenes",
            data_schema=scenes_schema({}),
            description_placeholders=_placeholders(info),
        )


class FootballLightsOptionsFlow(OptionsFlowWithReload):
    """Show the scenes step again, pre-filled from the current options.

    Saving reloads the entry, unless ``__init__`` registered its own update
    listener (HA refuses automatic reload alongside one).
    """

    @property
    def automatic_reload(self) -> bool:  # type: ignore[override]
        return not self.config_entry.update_listeners

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=flatten_options(user_input))
        info = GameInfo.from_dict(self.config_entry.data[CONF_GAME])
        return self.async_show_form(
            step_id="init",
            data_schema=scenes_schema(dict(self.config_entry.options)),
            description_placeholders=_placeholders(info),
        )
