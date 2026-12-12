"""Setup and options UI."""

from __future__ import annotations

from homeassistant.config_entries import SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

from custom_components.sonos_avr_bridge.const import DOMAIN

from .conftest import AVR, AVR_Z2, SONOS, Rig


async def test_full_flow(rig: Rig) -> None:
    hass = rig.hass
    registry = er.async_get(hass)

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"sonos_entity": SONOS, "avr_entry": rig.avr_entry.entry_id}
    )

    assert result["step_id"] == "zone"
    schema = result["data_schema"].schema
    zone_key = next(k for k in schema if k == "avr_entity")
    assert (
        zone_key.default() == registry.async_get(AVR).id
    )  # Main first, despite registration order
    labels = [o["label"] for o in schema[zone_key].config["options"]]
    assert labels == ["Receiver", "Receiver Zone 2"]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"avr_entity": registry.async_get(AVR).id}
    )

    assert result["step_id"] == "source"
    schema = result["data_schema"].schema
    source_key = next(k for k in schema if k == "source")
    assert schema[source_key].config["options"] == ["TV Audio", "Sonos", "Blu-ray"]
    assert source_key.default() == "Sonos"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"source": "Sonos", "volume_mode": "pass_through"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Port → Receiver"
    assert result["data"]["avr_entity"] == registry.async_get(AVR).id
    assert result["data"]["sonos_entity"] == registry.async_get(SONOS).id

    # Same Port twice is refused.
    again = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    again = await hass.config_entries.flow.async_configure(
        again["flow_id"], {"sonos_entity": SONOS, "avr_entry": rig.avr_entry.entry_id}
    )
    assert again["type"] is FlowResultType.ABORT
    assert again["reason"] == "already_configured"


async def test_zone2_selectable(rig: Rig) -> None:
    hass = rig.hass
    zone2 = er.async_get(hass).async_get(AVR_Z2).id
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"sonos_entity": SONOS, "avr_entry": rig.avr_entry.entry_id}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"avr_entity": zone2}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"source": "Sonos", "volume_mode": "fixed"}
    )
    assert result["data"]["avr_entity"] == zone2


async def test_options_flow_pass_through(rig: Rig) -> None:
    hass = rig.hass
    entry = await rig.setup()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["step_id"] == "init"
    sound_key = next(k for k in result["data_schema"].schema if k == "sound_mode")
    modes = [o["value"] for o in result["data_schema"].schema[sound_key].config["options"]]
    assert modes == ["__unchanged__", "STEREO", "DOLBY DIGITAL", "MULTI CH STEREO"]

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "volume_mode": "pass_through",
            "takeover": "when_off",
            "sound_mode": "STEREO",
            "idle_timeout": 2,
        },
    )
    assert result["step_id"] == "volume"
    assert result["description_placeholders"] == {"unit": "dB"}

    bad = {"volume_min": -20.0, "volume_max": -40.0, "start_volume_max": -35.0, "sync_mute": True}
    result = await hass.config_entries.options.async_configure(result["flow_id"], bad)
    assert result["errors"] == {"base": "range"}

    good = {"volume_min": -55.0, "volume_max": -15.0, "start_volume_max": -30.0, "sync_mute": False}
    result = await hass.config_entries.options.async_configure(result["flow_id"], good)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await rig.settle()
    assert entry.options["takeover"] == "when_off"
    assert entry.options["volume_max"] == -15.0
    assert entry.runtime_data.config.volume_map.high == -15.0  # reloaded with new options


async def test_options_flow_fixed_asks_only_for_preset(rig: Rig) -> None:
    hass = rig.hass
    entry = await rig.setup()
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "volume_mode": "fixed",
            "takeover": "always",
            "sound_mode": "__unchanged__",
            "idle_timeout": 0,
        },
    )
    assert [str(k) for k in result["data_schema"].schema] == ["preset_volume"]
