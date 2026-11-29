"""Built-in light effects (used when no celebration scene is configured)."""

from __future__ import annotations

import asyncio
import logging

from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

WHITE = "ffffff"
FLASH_PERIOD = 1.0  # seconds per colour
FLASH_TRANSITION = 0.2  # seconds


def hex_to_rgb(value: str | None) -> list[int] | None:
    """Convert 'rrggbb' (with or without '#') to [r, g, b]; None if invalid."""
    if not value:
        return None
    value = value.strip().lstrip("#")
    if len(value) != 6:
        return None
    try:
        return [int(value[i : i + 2], 16) for i in (0, 2, 4)]
    except ValueError:
        return None


async def async_color_flash(
    hass: HomeAssistant,
    light_ids: list[str],
    primary_hex: str | None,
    alt_hex: str | None,
    duration: float,
    bright_ids: list[str] | None = None,
) -> None:
    """Alternate two colours on ``light_ids`` once a second for ``duration`` s.

    One ``light.turn_on`` call per second for all lights together (so a Hue room
    group is a single bridge command). Service calls are fire-and-forget; the
    coroutine itself runs for ``duration`` and is cancellable (cancel the task
    that awaits it). It does not restore anything afterwards: the caller
    re-applies the base state.

    ``bright_ids``: when given, only these lights are raised to full brightness
    (once, at the start) and the per-second calls change colour only, so every
    other light in ``light_ids`` keeps the level it had.
    """
    if not light_ids or duration <= 0:
        return
    primary = hex_to_rgb(primary_hex) or hex_to_rgb(alt_hex) or [255, 255, 255]
    alt = hex_to_rgb(alt_hex) if hex_to_rgb(primary_hex) else None
    alt = alt or [255, 255, 255]
    # Same colour twice (e.g. no colours at all): pulse brightness instead.
    frames: list[dict] = (
        [
            {"rgb_color": primary, "brightness": 255},
            {"rgb_color": primary, "brightness": 60},
        ]
        if alt == primary
        else [
            {"rgb_color": primary, "brightness": 255},
            {"rgb_color": alt, "brightness": 255},
        ]
    )
    if bright_ids is not None and alt != primary:
        frames = [{"rgb_color": primary}, {"rgb_color": alt}]
        if bright_ids:
            try:
                await hass.services.async_call(
                    "light",
                    "turn_on",
                    {"entity_id": list(bright_ids), "brightness": 255, "rgb_color": primary},
                    blocking=False,
                )
            except Exception:  # noqa: BLE001
                _LOGGER.warning("Colour flash: could not brighten lights", exc_info=True)
    targets = list(light_ids)
    if bright_ids is not None and alt == primary:
        # One colour: the pulse changes brightness, so only lights that may be
        # brightened take part.
        targets = list(bright_ids)
        if not targets:
            return
    loop = asyncio.get_running_loop()
    end = loop.time() + duration
    i = 0
    while loop.time() < end:
        data = {"entity_id": targets, "transition": FLASH_TRANSITION}
        data.update(frames[i % 2])
        try:
            await hass.services.async_call("light", "turn_on", data, blocking=False)
        except Exception:  # noqa: BLE001 - never let an effect crash the caller
            _LOGGER.warning("Colour flash: light.turn_on failed", exc_info=True)
        i += 1
        await asyncio.sleep(min(FLASH_PERIOD, max(0.0, end - loop.time())))
