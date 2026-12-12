"""Status and auto power-off sensors."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import BridgeConfigEntry
from .const import Status
from .entity import BridgeEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BridgeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors."""
    async_add_entities([StatusSensor(entry), PowerOffSensor(entry)])


class StatusSensor(BridgeEntity, SensorEntity):
    """What the bridge is doing."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [s.value for s in Status]

    def __init__(self, entry: BridgeConfigEntry) -> None:
        super().__init__(entry, "status")

    @property
    def native_value(self) -> str:
        return self.bridge.status.value


class PowerOffSensor(BridgeEntity, SensorEntity):
    """When the idle timer will switch the receiver zone off (unknown when not counting down)."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, entry: BridgeConfigEntry) -> None:
        super().__init__(entry, "power_off_at")

    @property
    def native_value(self) -> datetime | None:
        return self.bridge.power_off_at
