"""Sonos AVR Bridge: make any AVR behave like a "Works with Sonos" receiver."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.config_entries import (
    SIGNAL_CONFIG_ENTRY_CHANGED,
    ConfigEntry,
    ConfigEntryChange,
)
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .bridge import Bridge, BridgeConfig
from .const import (
    CONF_AVR_ENTITY,
    CONF_AVR_ENTRY,
    CONF_IDLE_TIMEOUT,
    CONF_PRESET_VOLUME,
    CONF_SONOS_ENTITY,
    CONF_SOUND_MODE,
    CONF_SOURCE,
    CONF_START_VOLUME_MAX,
    CONF_SYNC_MUTE,
    CONF_TAKEOVER,
    CONF_VOLUME_MAX,
    CONF_VOLUME_MIN,
    CONF_VOLUME_MODE,
    DEFAULT_IDLE_TIMEOUT_MIN,
    DEFAULT_TAKEOVER,
    DEFAULT_VOLUME_MODE,
    DOMAIN,
    SOUND_MODE_UNCHANGED,
    Takeover,
    VolumeMode,
)
from .profiles import profile_for
from .volume import VolumeMap

PLATFORMS = [Platform.SENSOR, Platform.SWITCH]

type BridgeConfigEntry = ConfigEntry[Bridge]


def _build_config(hass: HomeAssistant, entry: ConfigEntry) -> BridgeConfig:
    registry = er.async_get(hass)
    sonos = er.async_resolve_entity_id(registry, entry.data[CONF_SONOS_ENTITY])
    avr = er.async_resolve_entity_id(registry, entry.data[CONF_AVR_ENTITY])
    if sonos is None or avr is None:
        raise ConfigEntryNotReady("The Sonos player or the receiver zone no longer exists")
    avr_entry = hass.config_entries.async_get_entry(entry.data[CONF_AVR_ENTRY])
    profile = profile_for(avr_entry.domain if avr_entry else "")

    opts = entry.options
    sound_mode = opts.get(CONF_SOUND_MODE, SOUND_MODE_UNCHANGED)
    idle = opts.get(CONF_IDLE_TIMEOUT, DEFAULT_IDLE_TIMEOUT_MIN)
    return BridgeConfig(
        sonos_entity_id=sonos,
        avr_entity_id=avr,
        source=entry.data[CONF_SOURCE],
        profile=profile,
        volume_mode=VolumeMode(opts.get(CONF_VOLUME_MODE, DEFAULT_VOLUME_MODE)),
        takeover=Takeover(opts.get(CONF_TAKEOVER, DEFAULT_TAKEOVER)),
        sound_mode=None if sound_mode == SOUND_MODE_UNCHANGED else sound_mode,
        idle_timeout=timedelta(minutes=idle) if idle else None,
        volume_map=VolumeMap(
            profile,
            opts.get(CONF_VOLUME_MIN, profile.default_min),
            opts.get(CONF_VOLUME_MAX, profile.default_max),
        ),
        start_volume_max=opts.get(CONF_START_VOLUME_MAX, profile.default_start_max),
        preset_volume=opts.get(CONF_PRESET_VOLUME, profile.default_preset),
        sync_mute=opts.get(CONF_SYNC_MUTE, True),
    )


def _check_denon_telnet(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Pass-through sync needs push updates; denonavr polls every 10 s unless telnet is on."""
    issue_id = f"denon_telnet_{entry.entry_id}"
    avr_entry = hass.config_entries.async_get_entry(entry.data[CONF_AVR_ENTRY])
    needs_push = entry.options.get(CONF_VOLUME_MODE, DEFAULT_VOLUME_MODE) == VolumeMode.PASS_THROUGH
    if (
        needs_push
        and avr_entry is not None
        and avr_entry.domain == "denonavr"
        and not avr_entry.options.get("use_telnet", False)
    ):
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="denon_telnet_disabled",
            translation_placeholders={"bridge": entry.title, "receiver": avr_entry.title},
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, issue_id)


async def async_setup_entry(hass: HomeAssistant, entry: BridgeConfigEntry) -> bool:
    """Set up a bridge from a config entry."""
    bridge = Bridge(hass, entry, _build_config(hass, entry))
    entry.runtime_data = bridge
    _check_denon_telnet(hass, entry)

    @callback
    def _avr_entry_changed(change: ConfigEntryChange, changed: ConfigEntry) -> None:
        # Clear or raise the telnet notice as soon as the user changes the Denon options.
        if changed.entry_id == entry.data[CONF_AVR_ENTRY]:
            _check_denon_telnet(hass, entry)

    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_CONFIG_ENTRY_CHANGED, _avr_entry_changed)
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    bridge.async_start()
    entry.async_on_unload(bridge.async_stop)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def _async_reload(hass: HomeAssistant, entry: BridgeConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: BridgeConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Clean up the repair issue when the bridge is deleted."""
    ir.async_delete_issue(hass, DOMAIN, f"denon_telnet_{entry.entry_id}")
