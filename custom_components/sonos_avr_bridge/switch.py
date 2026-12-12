"""Master switch for the bridge; remembered across restarts."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import STATE_OFF
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import BridgeConfigEntry
from .entity import BridgeEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BridgeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the switch."""
    async_add_entities([EnabledSwitch(entry)])


class EnabledSwitch(BridgeEntity, SwitchEntity, RestoreEntity):
    """Turn the whole bridge on or off (e.g. for a party where you don't want auto power-off)."""

    def __init__(self, entry: BridgeConfigEntry) -> None:
        super().__init__(entry, "enabled")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if (last := await self.async_get_last_state()) is not None and last.state == STATE_OFF:
            self.bridge.async_set_enabled(False)

    @property
    def is_on(self) -> bool:
        return self.bridge.enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        self.bridge.async_set_enabled(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.bridge.async_set_enabled(False)
