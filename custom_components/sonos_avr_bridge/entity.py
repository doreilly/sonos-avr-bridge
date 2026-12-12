"""Base entity: everything hangs off one virtual device per bridge."""

from __future__ import annotations

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity

from . import BridgeConfigEntry
from .const import DOMAIN


class BridgeEntity(Entity):
    """An entity that mirrors bridge state."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry: BridgeConfigEntry, key: str) -> None:
        self.bridge = entry.runtime_data
        self._attr_unique_id = f"{entry.entry_id}-{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="Sonos AVR Bridge",
            model="Works-with-Sonos bridge",
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_added_to_hass(self) -> None:
        """Follow bridge updates."""
        self.async_on_remove(self.bridge.async_add_listener(self._bridge_updated))

    @callback
    def _bridge_updated(self) -> None:
        self.async_write_ha_state()
