"""Football Lights: drive scenes from a live ESPN football game."""

from __future__ import annotations

import logging

try:  # Home Assistant 2026.10+ validates with probatio (voluptuous-compatible)
    import probatio as vol
except ImportError:  # older Home Assistant
    import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .const import (
    ATTR_CONFIG_ENTRY_ID,
    ATTR_KIND,
    CONF_GAME,
    DOMAIN,
    PLATFORMS,
    SERVICE_SIMULATE,
)
from .coordinator import FootballLightsCoordinator
from .director import DATA_CARRY, DATA_RELOADING, LightDirector, simulate_kinds
from .engine import GameEngine
from .espn import EspnClient
from .models import GameInfo

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type FootballLightsConfigEntry = ConfigEntry[FootballLightsCoordinator]

SIMULATE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_CONFIG_ENTRY_ID): cv.string,
        vol.Required(ATTR_KIND): cv.string,
    }
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the domain services."""

    async def _simulate(call: ServiceCall) -> None:
        entry_id: str = call.data[ATTR_CONFIG_ENTRY_ID]
        kind: str = call.data[ATTR_KIND].strip().lower()
        entry = hass.config_entries.async_get_entry(entry_id)
        if (
            entry is None
            or entry.domain != DOMAIN
            or entry.state is not ConfigEntryState.LOADED
        ):
            raise ServiceValidationError(
                f"No loaded Football Lights entry with id {entry_id}"
            )
        if kind not in simulate_kinds():
            raise ServiceValidationError(
                f"Unknown kind '{kind}'. Valid: {', '.join(simulate_kinds())}"
            )
        coordinator: FootballLightsCoordinator = entry.runtime_data
        await coordinator.director.async_simulate(kind)

    hass.services.async_register(
        DOMAIN, SERVICE_SIMULATE, _simulate, schema=SIMULATE_SCHEMA
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: FootballLightsConfigEntry) -> bool:
    """Set up one followed game."""
    info = GameInfo.from_dict(entry.data[CONF_GAME])
    client = EspnClient(async_get_clientsession(hass))
    # State kept across an options reload, so a mid-game reload is seamless.
    carry = hass.data.get(DOMAIN, {}).get(DATA_CARRY, {}).pop(entry.entry_id, None) or {}
    engine = carry.get("engine") or GameEngine(info)
    director = LightDirector(hass, entry, info, carry)
    coordinator = FootballLightsCoordinator(hass, entry, client, engine, director, info)
    entry.runtime_data = coordinator

    await coordinator.async_config_entry_first_refresh()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    reloading: set[str] = hass.data.setdefault(DOMAIN, {}).setdefault(DATA_RELOADING, set())
    reloading.add(entry.entry_id)
    try:
        await hass.config_entries.async_reload(entry.entry_id)
    finally:
        reloading.discard(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: FootballLightsConfigEntry) -> bool:
    """Unload: stop timers and tasks, restore the lights if control was on."""
    coordinator = entry.runtime_data
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        domain_data = hass.data.setdefault(DOMAIN, {})
        keep = entry.entry_id in domain_data.get(DATA_RELOADING, ())
        await coordinator.async_shutdown()
        carry = await coordinator.director.async_shutdown(keep=keep)
        if keep:
            carry["engine"] = coordinator.engine
            domain_data.setdefault(DATA_CARRY, {})[entry.entry_id] = carry
    return unloaded
