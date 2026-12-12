"""Constants for the Sonos AVR Bridge integration."""

from __future__ import annotations

from enum import StrEnum
from typing import Final

DOMAIN: Final = "sonos_avr_bridge"

# --- config entry data (what is bridged; fixed for the entry's lifetime) ---
# Entities are stored as entity-registry ids (UUIDs), not entity_ids, so the
# bridge survives the user renaming an entity_id.
CONF_SONOS_ENTITY: Final = "sonos_entity"
CONF_AVR_ENTRY: Final = "avr_entry"
CONF_AVR_ENTITY: Final = "avr_entity"
CONF_SOURCE: Final = "source"

# --- options (behaviour; editable from "Configure") ---
CONF_VOLUME_MODE: Final = "volume_mode"
CONF_TAKEOVER: Final = "takeover"
CONF_SOUND_MODE: Final = "sound_mode"
CONF_IDLE_TIMEOUT: Final = "idle_timeout"
CONF_VOLUME_MIN: Final = "volume_min"
CONF_VOLUME_MAX: Final = "volume_max"
CONF_START_VOLUME_MAX: Final = "start_volume_max"
CONF_PRESET_VOLUME: Final = "preset_volume"
CONF_SYNC_MUTE: Final = "sync_mute"


class VolumeMode(StrEnum):
    """How the Port's line-out level is configured in the Sonos app."""

    PASS_THROUGH = "pass_through"
    FIXED = "fixed"  # also covers "variable": the AVR is preset once, Sonos does the rest


class Takeover(StrEnum):
    """What to do when Sonos starts playing while the AVR is busy elsewhere."""

    ALWAYS = "always"  # what certified "Works with Sonos" receivers do
    WHEN_OFF = "when_off"


class Status(StrEnum):
    """Bridge status, exposed as an enum sensor."""

    DISABLED = "disabled"
    UNAVAILABLE = "unavailable"
    STANDBY = "standby"  # AVR not on the Sonos source
    STARTING = "starting"  # powering on / switching input
    ACTIVE = "active"  # AVR on the Sonos source and Sonos is playing
    IDLE = "idle"  # AVR on the Sonos source, Sonos not playing, power-off timer running


SOUND_MODE_UNCHANGED: Final = "__unchanged__"

DEFAULT_IDLE_TIMEOUT_MIN: Final = 5
DEFAULT_VOLUME_MODE: Final = VolumeMode.PASS_THROUGH
DEFAULT_TAKEOVER: Final = Takeover.ALWAYS

# Media-player integrations offered as the "receiver". Anything here works
# through the generic media_player services; brands with a known volume scale
# get a nicer profile in profiles.py.
SUPPORTED_AVR_DOMAINS: Final = (
    "denonavr",
    "onkyo",
    "yamaha_musiccast",
    "anthemav",
    "arcam_fmj",
)

SONOS_DOMAIN: Final = "sonos"
SONOS_SOURCE_LINE_IN: Final = "Line-in"

# Timing (seconds). Behaviour, not settings: these are properties of the
# devices, not preferences.
POWER_ON_TIMEOUT: Final = 20.0
SOURCE_CONFIRM_TIMEOUT: Final = 4.0
SOURCE_ATTEMPTS: Final = 3
ECHO_WINDOW: Final = 3.0
