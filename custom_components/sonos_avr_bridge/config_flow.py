"""UI configuration: pick devices by name in setup, tune behaviour under "Configure"."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components.media_player import ATTR_INPUT_SOURCE_LIST, ATTR_SOUND_MODE_LIST
from homeassistant.components.media_player import DOMAIN as MP_DOMAIN
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import ATTR_FRIENDLY_NAME, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector as sel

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
    SONOS_DOMAIN,
    SOUND_MODE_UNCHANGED,
    SUPPORTED_AVR_DOMAINS,
    Takeover,
    VolumeMode,
)
from .profiles import AvrProfile, profile_for


def _enum_selector(enum: type[Takeover | VolumeMode], key: str) -> sel.SelectSelector:
    return sel.SelectSelector(
        sel.SelectSelectorConfig(
            options=[m.value for m in enum],
            translation_key=key,
            mode=sel.SelectSelectorMode.LIST,
        )
    )


def _entity_label(hass: HomeAssistant, entry: er.RegistryEntry) -> str:
    if (state := hass.states.get(entry.entity_id)) and (
        name := state.attributes.get(ATTR_FRIENDLY_NAME)
    ):
        return str(name)
    return entry.name or entry.original_name or entry.entity_id


def _zones(hass: HomeAssistant, avr_entry_id: str) -> list[er.RegistryEntry]:
    """Media players of the receiver's config entry, main zone first."""
    entries = [
        e
        for e in er.async_entries_for_config_entry(er.async_get(hass), avr_entry_id)
        if e.domain == MP_DOMAIN and not e.disabled
    ]

    # denonavr unique ids end in -Main / -Zone2 / -Zone3. Elsewhere, fall back
    # to "the one without 'zone' in it", then by name.
    def rank(e: er.RegistryEntry) -> tuple[int, str]:
        uid = e.unique_id.lower()
        main = uid.endswith("-main") or "zone" not in uid
        return (0 if main else 1, uid)

    return sorted(entries, key=rank)


def _number(profile: AvrProfile) -> sel.NumberSelector:
    return sel.NumberSelector(
        sel.NumberSelectorConfig(
            min=profile.display_min,
            max=profile.display_max,
            step=profile.step,
            unit_of_measurement=profile.unit,
            mode=sel.NumberSelectorMode.BOX,
        )
    )


class SonosAvrBridgeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up a bridge: Sonos player -> receiver -> zone -> input."""

    VERSION = 1

    def __init__(self) -> None:
        self._sonos: er.RegistryEntry | None = None
        self._avr_entry: ConfigEntry | None = None
        self._zone: er.RegistryEntry | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow."""
        return SonosAvrBridgeOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose the Sonos player and the receiver."""
        receivers = [
            e
            for domain in SUPPORTED_AVR_DOMAINS
            for e in self.hass.config_entries.async_entries(domain)
            if _zones(self.hass, e.entry_id)
        ]
        if not receivers:
            return self.async_abort(reason="no_receivers")

        errors: dict[str, str] = {}
        if user_input is not None:
            registry = er.async_get(self.hass)
            self._sonos = registry.async_get(user_input[CONF_SONOS_ENTITY])
            self._avr_entry = self.hass.config_entries.async_get_entry(user_input[CONF_AVR_ENTRY])
            if self._sonos is None:
                errors[CONF_SONOS_ENTITY] = "entity_not_found"
            else:
                await self.async_set_unique_id(self._sonos.unique_id)
                self._abort_if_unique_id_configured()
                return await self.async_step_zone()

        schema = vol.Schema(
            {
                vol.Required(CONF_SONOS_ENTITY): sel.EntitySelector(
                    sel.EntitySelectorConfig(integration=SONOS_DOMAIN, domain=MP_DOMAIN)
                ),
                vol.Required(CONF_AVR_ENTRY): sel.SelectSelector(
                    sel.SelectSelectorConfig(
                        options=[
                            sel.SelectOptionDict(value=e.entry_id, label=e.title) for e in receivers
                        ]
                    )
                ),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_zone(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose the zone; skipped when the receiver has only one."""
        assert self._avr_entry is not None
        zones = _zones(self.hass, self._avr_entry.entry_id)
        if len(zones) == 1:
            self._zone = zones[0]
            return await self.async_step_source()
        if user_input is not None:
            self._zone = next(z for z in zones if z.id == user_input[CONF_AVR_ENTITY])
            return await self.async_step_source()

        schema = vol.Schema(
            {
                vol.Required(CONF_AVR_ENTITY, default=zones[0].id): sel.SelectSelector(
                    sel.SelectSelectorConfig(
                        options=[
                            sel.SelectOptionDict(value=z.id, label=_entity_label(self.hass, z))
                            for z in zones
                        ],
                        mode=sel.SelectSelectorMode.LIST,
                    )
                )
            }
        )
        return self.async_show_form(
            step_id="zone",
            data_schema=schema,
            description_placeholders={"receiver": self._avr_entry.title},
        )

    async def async_step_source(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose the input the Port is wired to, by its (renamed) source name."""
        assert self._sonos is not None and self._avr_entry is not None and self._zone is not None
        if user_input is not None:
            sonos_name = _entity_label(self.hass, self._sonos)
            return self.async_create_entry(
                title=f"{sonos_name} → {_entity_label(self.hass, self._zone)}",
                data={
                    CONF_SONOS_ENTITY: self._sonos.id,
                    CONF_AVR_ENTRY: self._avr_entry.entry_id,
                    CONF_AVR_ENTITY: self._zone.id,
                    CONF_SOURCE: user_input[CONF_SOURCE],
                },
                options={CONF_VOLUME_MODE: user_input[CONF_VOLUME_MODE]},
            )

        state = self.hass.states.get(self._zone.entity_id)
        sources: list[str] = (
            list(state.attributes.get(ATTR_INPUT_SOURCE_LIST) or []) if state else []
        )
        default = next((s for s in sources if "sonos" in s.lower()), None)
        schema = vol.Schema(
            {
                # custom_value: if the receiver is off/unreachable the list may be empty.
                vol.Required(
                    CONF_SOURCE, **({"default": default} if default else {})
                ): sel.SelectSelector(
                    sel.SelectSelectorConfig(options=sources, custom_value=True, sort=False)
                ),
                vol.Required(CONF_VOLUME_MODE, default=DEFAULT_VOLUME_MODE.value): _enum_selector(
                    VolumeMode, CONF_VOLUME_MODE
                ),
            }
        )
        return self.async_show_form(step_id="source", data_schema=schema)


class SonosAvrBridgeOptionsFlow(OptionsFlow):
    """Behaviour settings. Two steps, because the volume settings depend on the volume mode."""

    def __init__(self) -> None:
        self._options: dict[str, Any] = {}

    @property
    def _profile(self) -> AvrProfile:
        avr_entry = self.hass.config_entries.async_get_entry(self.config_entry.data[CONF_AVR_ENTRY])
        return profile_for(avr_entry.domain if avr_entry else "")

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """General behaviour."""
        if user_input is not None:
            self._options = {**self.config_entry.options, **user_input}
            return await self.async_step_volume()

        opts = self.config_entry.options
        avr = er.async_resolve_entity_id(
            er.async_get(self.hass), self.config_entry.data[CONF_AVR_ENTITY]
        )
        state = self.hass.states.get(avr) if avr else None
        modes: list[str] = list(state.attributes.get(ATTR_SOUND_MODE_LIST) or []) if state else []
        current_mode = opts.get(CONF_SOUND_MODE, SOUND_MODE_UNCHANGED)
        if current_mode != SOUND_MODE_UNCHANGED and current_mode not in modes:
            modes.append(current_mode)  # keep a saved choice selectable while the AVR is off

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_VOLUME_MODE, default=opts.get(CONF_VOLUME_MODE, DEFAULT_VOLUME_MODE)
                ): _enum_selector(VolumeMode, CONF_VOLUME_MODE),
                vol.Required(
                    CONF_TAKEOVER, default=opts.get(CONF_TAKEOVER, DEFAULT_TAKEOVER)
                ): _enum_selector(Takeover, CONF_TAKEOVER),
                vol.Required(CONF_SOUND_MODE, default=current_mode): sel.SelectSelector(
                    sel.SelectSelectorConfig(
                        options=[
                            sel.SelectOptionDict(value=SOUND_MODE_UNCHANGED, label="Leave as is"),
                            *(sel.SelectOptionDict(value=m, label=m) for m in modes),
                        ],
                        sort=False,
                    )
                ),
                vol.Required(
                    CONF_IDLE_TIMEOUT, default=opts.get(CONF_IDLE_TIMEOUT, DEFAULT_IDLE_TIMEOUT_MIN)
                ): sel.NumberSelector(
                    sel.NumberSelectorConfig(
                        min=0,
                        max=240,
                        step=1,
                        unit_of_measurement=UnitOfTime.MINUTES,
                        mode=sel.NumberSelectorMode.BOX,
                    )
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)

    async def async_step_volume(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Volume settings for the chosen mode."""
        profile, opts = self._profile, self._options
        pass_through = opts[CONF_VOLUME_MODE] == VolumeMode.PASS_THROUGH
        errors: dict[str, str] = {}
        if user_input is not None:
            if pass_through and user_input[CONF_VOLUME_MIN] >= user_input[CONF_VOLUME_MAX]:
                errors["base"] = "range"
            else:
                return self.async_create_entry(data={**opts, **user_input})

        def default(key: str, fallback: float) -> float:
            return float(opts.get(key, fallback))

        num = _number(profile)
        if pass_through:
            fields: dict[Any, Any] = {
                vol.Required(
                    CONF_VOLUME_MIN, default=default(CONF_VOLUME_MIN, profile.default_min)
                ): num,
                vol.Required(
                    CONF_VOLUME_MAX, default=default(CONF_VOLUME_MAX, profile.default_max)
                ): num,
                vol.Required(
                    CONF_START_VOLUME_MAX,
                    default=default(CONF_START_VOLUME_MAX, profile.default_start_max),
                ): num,
                vol.Required(
                    CONF_SYNC_MUTE, default=opts.get(CONF_SYNC_MUTE, True)
                ): sel.BooleanSelector(),
            }
        else:
            fields = {
                vol.Required(
                    CONF_PRESET_VOLUME, default=default(CONF_PRESET_VOLUME, profile.default_preset)
                ): num,
            }
        return self.async_show_form(
            step_id="volume",
            data_schema=vol.Schema(fields),
            errors=errors,
            description_placeholders={"unit": profile.unit},
        )
