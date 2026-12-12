"""Fixtures: fake Sonos and Denon media players that behave like the real integrations."""

from __future__ import annotations

import dataclasses
from collections.abc import Generator
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.const import STATE_OFF, STATE_ON, STATE_PAUSED
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.sonos_avr_bridge.const import (
    CONF_AVR_ENTITY,
    CONF_AVR_ENTRY,
    CONF_IDLE_TIMEOUT,
    CONF_SONOS_ENTITY,
    CONF_SOURCE,
    CONF_VOLUME_MODE,
    DOMAIN,
)
from custom_components.sonos_avr_bridge.profiles import DENON

SONOS = "media_player.port"
AVR = "media_player.receiver"
AVR_Z2 = "media_player.receiver_zone2"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Allow loading custom_components/."""


@pytest.fixture(autouse=True)
def no_settle() -> Generator[None]:
    """Receivers need a pause after power-on; tests don't."""
    fast = dataclasses.replace(DENON, settle_seconds=0)
    with patch("custom_components.sonos_avr_bridge.profile_for", return_value=fast):
        yield


@dataclass
class FakePlayer:
    """A media_player whose services update its state, like a real device would."""

    hass: HomeAssistant
    entity_id: str
    state: str
    attrs: dict[str, Any]
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    # Set to False to simulate a device that ignores a command.
    obeys: bool = True

    def publish(self, state: str | None = None, **attrs: Any) -> None:
        """Simulate a change made on the device itself."""
        if state is not None:
            self.state = state
        self.attrs.update(attrs)
        self.hass.states.async_set(self.entity_id, self.state, dict(self.attrs))

    def handle(self, service: str, data: dict[str, Any]) -> None:
        self.calls.append((service, data))
        if not self.obeys:
            return
        match service:
            case "turn_on":
                self.publish(STATE_ON)
            case "turn_off":
                self.publish(STATE_OFF)
            case "select_source":
                self.publish(source=data["source"])
            case "select_sound_mode":
                self.publish(sound_mode=data["sound_mode"])
            case "volume_set":
                level = data["volume_level"]
                if self.entity_id == SONOS:
                    level = round(level * 100) / 100  # Sonos has integer steps
                else:
                    # What denonavr does over telnet: round to 0.5 dB, then send
                    # MV{int(dB + 80)}, which truncates the half step.
                    db = round((level * 100 - 80) * 2) / 2
                    level = int(db + 80) / 100
                self.publish(volume_level=level)
            case "volume_mute":
                self.publish(is_volume_muted=data["is_volume_muted"])

    def calls_to(self, service: str) -> list[dict[str, Any]]:
        return [d for s, d in self.calls if s == service]


@dataclass
class Rig:
    hass: HomeAssistant
    sonos: FakePlayer
    avr: FakePlayer
    avr_entry: MockConfigEntry

    def bridge_entry(self, **options: Any) -> MockConfigEntry:
        registry = er.async_get(self.hass)
        entry = MockConfigEntry(
            domain=DOMAIN,
            title="Port → Receiver",
            unique_id="RINCON_TEST",
            data={
                CONF_SONOS_ENTITY: registry.async_get(SONOS).id,
                CONF_AVR_ENTRY: self.avr_entry.entry_id,
                CONF_AVR_ENTITY: registry.async_get(AVR).id,
                CONF_SOURCE: "Sonos",
            },
            options={CONF_VOLUME_MODE: "pass_through", CONF_IDLE_TIMEOUT: 5, **options},
        )
        entry.add_to_hass(self.hass)
        return entry

    async def setup(self, **options: Any) -> MockConfigEntry:
        entry = self.bridge_entry(**options)
        assert await self.hass.config_entries.async_setup(entry.entry_id)
        await self.settle()
        return entry

    async def settle(self) -> None:
        await self.hass.async_block_till_done(wait_background_tasks=True)


@pytest.fixture
async def rig(hass: HomeAssistant) -> Rig:
    """A Sonos Port (paused, volume 50) and a Denon receiver (off) with two zones."""
    registry = er.async_get(hass)
    sonos_entry = MockConfigEntry(domain="sonos")
    sonos_entry.add_to_hass(hass)
    avr_entry = MockConfigEntry(
        domain="denonavr", title="Living Room AVR", unique_id="SER123", options={"use_telnet": True}
    )
    avr_entry.add_to_hass(hass)
    registry.async_get_or_create(
        "media_player", "sonos", "RINCON_TEST", config_entry=sonos_entry, suggested_object_id="port"
    )
    # Registered out of order on purpose: the flow must still default to Main.
    registry.async_get_or_create(
        "media_player",
        "denonavr",
        "SER123-Zone2",
        config_entry=avr_entry,
        suggested_object_id="receiver_zone2",
    )
    registry.async_get_or_create(
        "media_player",
        "denonavr",
        "SER123-Main",
        config_entry=avr_entry,
        suggested_object_id="receiver",
    )

    sonos = FakePlayer(
        hass,
        SONOS,
        STATE_PAUSED,
        {"friendly_name": "Port", "volume_level": 0.5, "is_volume_muted": False, "source": None},
    )
    avr = FakePlayer(
        hass,
        AVR,
        STATE_OFF,
        {
            "friendly_name": "Receiver",
            "source": "TV Audio",
            "source_list": ["TV Audio", "Sonos", "Blu-ray"],
            "sound_mode_list": ["STEREO", "DOLBY DIGITAL", "MULTI CH STEREO"],
            "sound_mode": "STEREO",
            "volume_level": DENON.to_level(-50),
            "is_volume_muted": False,
        },
    )
    z2 = FakePlayer(
        hass, AVR_Z2, STATE_OFF, {"friendly_name": "Receiver Zone 2", "source_list": ["Sonos"]}
    )
    players = {p.entity_id: p for p in (sonos, avr, z2)}

    async def dispatch(call: ServiceCall) -> None:
        ids = call.data["entity_id"]
        for eid in [ids] if isinstance(ids, str) else ids:
            data = {k: v for k, v in call.data.items() if k != "entity_id"}
            players[eid].handle(call.service, data)

    for service in (
        "turn_on",
        "turn_off",
        "select_source",
        "select_sound_mode",
        "volume_set",
        "volume_mute",
    ):
        hass.services.async_register("media_player", service, dispatch)
    for p in players.values():
        p.publish()
    return Rig(hass, sonos, avr, avr_entry)
