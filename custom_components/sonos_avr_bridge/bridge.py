"""The bridge: watches a Sonos player and drives an AVR zone like a certified receiver would.

Everything here runs on the HA event loop. State callbacks are synchronous and
cheap; anything that talks to a device runs as a background task owned by the
config entry, so unloading the entry cancels it.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import datetime, timedelta
from time import monotonic
from typing import Any

from homeassistant.components.media_player import (
    ATTR_INPUT_SOURCE,
    ATTR_MEDIA_VOLUME_LEVEL,
    ATTR_MEDIA_VOLUME_MUTED,
    ATTR_SOUND_MODE,
)
from homeassistant.components.media_player import DOMAIN as MP_DOMAIN
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    SERVICE_VOLUME_MUTE,
    SERVICE_VOLUME_SET,
    STATE_OFF,
    STATE_PLAYING,
    STATE_STANDBY,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.util import dt as dt_util

from .const import (
    ECHO_WINDOW,
    POWER_ON_TIMEOUT,
    SONOS_SOURCE_LINE_IN,
    SOURCE_ATTEMPTS,
    SOURCE_CONFIRM_TIMEOUT,
    Status,
    Takeover,
    VolumeMode,
)
from .profiles import AvrProfile
from .volume import EchoGuard, LatestWinsSender, VolumeMap

_LOGGER = logging.getLogger(__name__)

_NOT_ON = frozenset({STATE_OFF, STATE_STANDBY, STATE_UNAVAILABLE, STATE_UNKNOWN})
_GONE = frozenset({STATE_UNAVAILABLE, STATE_UNKNOWN})


@dataclass(frozen=True, slots=True)
class BridgeConfig:
    """Everything the bridge needs, resolved from the config entry."""

    sonos_entity_id: str
    avr_entity_id: str
    source: str
    profile: AvrProfile
    volume_mode: VolumeMode
    takeover: Takeover
    sound_mode: str | None
    idle_timeout: timedelta | None
    volume_map: VolumeMap
    start_volume_max: float
    preset_volume: float
    sync_mute: bool


def _present(state: State | None) -> bool:
    return state is not None and state.state not in _GONE


def _sonos_playing(state: State | None) -> bool:
    # The Port's line-in is the AVR's line-out in this setup: playing it would loop.
    return (
        state is not None
        and state.state == STATE_PLAYING
        and state.attributes.get(ATTR_INPUT_SOURCE) != SONOS_SOURCE_LINE_IN
    )


def _sonos_volume(state: State | None) -> int | None:
    level = state.attributes.get(ATTR_MEDIA_VOLUME_LEVEL) if state else None
    return None if level is None else round(level * 100)


def _muted(state: State | None) -> bool | None:
    return state.attributes.get(ATTR_MEDIA_VOLUME_MUTED) if state else None


class Bridge:
    """Mediates one Sonos player and one AVR zone."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, config: BridgeConfig) -> None:
        self.hass = hass
        self.entry = entry
        self.config = config

        self._enabled = True
        self._starting = False
        self._activation: asyncio.Task[None] | None = None
        self._idle_cancel: CALLBACK_TYPE | None = None
        self._power_off_at: datetime | None = None
        self._unsubs: list[CALLBACK_TYPE] = []
        self._listeners: list[Callable[[], None]] = []
        self._status = Status.UNAVAILABLE

        step = config.profile.step
        self._avr_echo = EchoGuard[float](ECHO_WINDOW, lambda a, b: abs(a - b) <= step / 2 + 1e-6)
        self._sonos_echo = EchoGuard[int](ECHO_WINDOW, lambda a, b: a == b)
        self._avr_mute_echo = EchoGuard[bool](ECHO_WINDOW, lambda a, b: a == b)
        self._sonos_mute_echo = EchoGuard[bool](ECHO_WINDOW, lambda a, b: a == b)
        self._avr_volume = LatestWinsSender("AVR volume", self._send_avr_volume, self._spawn)
        self._sonos_volume = LatestWinsSender("Sonos volume", self._send_sonos_volume, self._spawn)

    # ------------------------------------------------------------------ public

    @property
    def status(self) -> Status:
        """Current bridge status."""
        return self._status

    @property
    def power_off_at(self) -> datetime | None:
        """When the idle timer will switch the AVR zone off, if it is running."""
        return self._power_off_at

    @property
    def enabled(self) -> bool:
        """Whether the bridge reacts to anything."""
        return self._enabled

    @callback
    def async_set_enabled(self, enabled: bool) -> None:
        """Enable or disable the bridge."""
        if enabled == self._enabled:
            return
        self._enabled = enabled
        if not enabled:
            self._halt()
        self._refresh()

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        """Register for status changes; returns an unsubscribe callback."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def async_start(self) -> None:
        """Start watching both devices."""
        self._unsubs.append(
            async_track_state_change_event(
                self.hass,
                [self.config.sonos_entity_id, self.config.avr_entity_id],
                self._on_state_changed,
            )
        )
        # No activation on start-up: only a *transition* into playing powers
        # the AVR on, so an HA restart mid-song does not grab the receiver.
        self._refresh()

    @callback
    def async_stop(self) -> None:
        """Stop watching and cancel everything in flight."""
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        self._halt()

    # ------------------------------------------------------------- state input

    @property
    def _sonos(self) -> State | None:
        return self.hass.states.get(self.config.sonos_entity_id)

    @property
    def _avr(self) -> State | None:
        return self.hass.states.get(self.config.avr_entity_id)

    def _on_our_source(self, state: State | None) -> bool:
        return (
            state is not None
            and state.state not in _NOT_ON
            and state.attributes.get(ATTR_INPUT_SOURCE) == self.config.source
        )

    @property
    def _syncing(self) -> bool:
        """Is pass-through volume sync live right now?"""
        return (
            self._enabled
            and not self._starting
            and self.config.volume_mode is VolumeMode.PASS_THROUGH
            and self._on_our_source(self._avr)
        )

    @callback
    def _on_state_changed(self, event: Event[EventStateChangedData]) -> None:
        if self._enabled:
            old, new = event.data["old_state"], event.data["new_state"]
            if event.data["entity_id"] == self.config.sonos_entity_id:
                self._sonos_changed(old, new)
            else:
                self._avr_changed(old, new)
        self._refresh()

    def _sonos_changed(self, old: State | None, new: State | None) -> None:
        # Appearing (HA start-up, reconnect) is not "starting to play".
        if _present(old) and not _sonos_playing(old) and _sonos_playing(new):
            self._activate()
            return
        if not self._syncing:
            return
        volume = _sonos_volume(new)
        if volume is not None and volume != _sonos_volume(old):
            _LOGGER.debug("Sonos volume -> %s", volume)
            if self._sonos_echo.is_echo(volume):
                _LOGGER.debug("Sonos volume %s is an echo; ignored", volume)
            else:
                self._avr_volume.submit(self.config.volume_map.sonos_to_avr(volume))
        if self.config.sync_mute:
            muted = _muted(new)
            if (
                muted is not None
                and muted != _muted(old)
                and not self._sonos_mute_echo.is_echo(muted)
            ):
                self._spawn(self._set_mute(self.config.avr_entity_id, muted, self._avr_mute_echo))

    def _avr_changed(self, old: State | None, new: State | None) -> None:
        # Only sync changes made while we were already in control; the jump that
        # comes with switching onto our source is handled by activation.
        if not (self._syncing and self._on_our_source(old)):
            return
        level = new.attributes.get(ATTR_MEDIA_VOLUME_LEVEL) if new else None
        old_level = old.attributes.get(ATTR_MEDIA_VOLUME_LEVEL) if old else None
        if level is not None and level != old_level:
            display = self.config.profile.to_display(level)
            _LOGGER.debug("AVR volume -> %s %s", display, self.config.profile.unit)
            if self._avr_echo.is_echo(display):
                _LOGGER.debug("AVR volume %s is an echo; ignored", display)
            else:
                self._sonos_volume.submit(self.config.volume_map.avr_to_sonos(display))
        if self.config.sync_mute:
            muted = _muted(new)
            if (
                muted is not None
                and muted != _muted(old)
                and not self._avr_mute_echo.is_echo(muted)
            ):
                self._spawn(
                    self._set_mute(self.config.sonos_entity_id, muted, self._sonos_mute_echo)
                )

    # -------------------------------------------------------------- activation

    def _activate(self) -> None:
        if self._activation is not None and not self._activation.done():
            return
        self._activation = self._spawn(self._run_activation())

    async def _run_activation(self) -> None:
        avr = self._avr
        if not _present(avr):
            _LOGGER.warning(
                "Sonos started playing but %s is unavailable", self.config.avr_entity_id
            )
            return
        if self._on_our_source(avr):
            return  # resumed: already ours, leave the user's volume alone
        if avr.state not in _NOT_ON and self.config.takeover is Takeover.WHEN_OFF:
            _LOGGER.info("AVR busy on %s; not taking over", avr.attributes.get(ATTR_INPUT_SOURCE))
            return

        self._starting = True
        self._refresh()
        try:
            if avr.state in _NOT_ON:
                await self._call(SERVICE_TURN_ON, self.config.avr_entity_id)
                if not await self._wait_for(
                    lambda s: s is not None and s.state not in _NOT_ON, POWER_ON_TIMEOUT
                ):
                    _LOGGER.warning("%s did not power on", self.config.avr_entity_id)
                    return
                # Receivers report "on" before they accept input changes reliably.
                await asyncio.sleep(self.config.profile.settle_seconds)
            if not await self._select_source():
                return
            await self._apply_sound_mode()
            await self._apply_start_volume()
        finally:
            self._starting = False
            self._refresh()

    async def _select_source(self) -> bool:
        for attempt in range(1, SOURCE_ATTEMPTS + 1):
            await self._call(
                "select_source", self.config.avr_entity_id, {ATTR_INPUT_SOURCE: self.config.source}
            )
            if await self._wait_for(self._on_our_source, SOURCE_CONFIRM_TIMEOUT):
                return True
            _LOGGER.debug("Source not confirmed after attempt %d", attempt)
        _LOGGER.warning("%s did not switch to %r", self.config.avr_entity_id, self.config.source)
        return False

    async def _apply_sound_mode(self) -> None:
        mode = self.config.sound_mode
        if mode and (avr := self._avr) and avr.attributes.get(ATTR_SOUND_MODE) != mode:
            await self._call(
                "select_sound_mode", self.config.avr_entity_id, {ATTR_SOUND_MODE: mode}
            )

    async def _apply_start_volume(self) -> None:
        cfg = self.config
        if cfg.volume_mode is VolumeMode.FIXED:
            await self._send_avr_volume(cfg.preset_volume)
            if _muted(self._avr):
                await self._set_mute(cfg.avr_entity_id, False, self._avr_mute_echo)
            return

        sonos = self._sonos
        volume = _sonos_volume(sonos)
        if volume is None:
            return
        target = cfg.volume_map.sonos_to_avr(volume)
        if target > cfg.start_volume_max:
            target = cfg.start_volume_max
            # Pull the Sonos slider down too, so both UIs agree.
            if (capped := cfg.volume_map.avr_to_sonos(target)) != volume:
                await self._send_sonos_volume(capped)
        await self._send_avr_volume(target)
        if cfg.sync_mute and (muted := _muted(sonos)) is not None and muted != _muted(self._avr):
            await self._set_mute(cfg.avr_entity_id, muted, self._avr_mute_echo)

    # -------------------------------------------------------------- idle timer

    def _reschedule_idle(self) -> None:
        should_run = (
            self._enabled
            and self.config.idle_timeout is not None
            and not self._starting
            and self._on_our_source(self._avr)
            and not _sonos_playing(self._sonos)
        )
        if should_run and self._idle_cancel is None:
            timeout = self.config.idle_timeout
            assert timeout is not None
            self._power_off_at = dt_util.utcnow() + timeout
            self._idle_cancel = async_call_later(self.hass, timeout, self._idle_expired)
        elif not should_run and self._idle_cancel is not None:
            self._cancel_idle()

    def _cancel_idle(self) -> None:
        if self._idle_cancel is not None:
            self._idle_cancel()
        self._idle_cancel = None
        self._power_off_at = None

    @callback
    def _idle_expired(self, _now: datetime) -> None:
        self._idle_cancel = None
        self._power_off_at = None
        if self._enabled and self._on_our_source(self._avr) and not _sonos_playing(self._sonos):
            _LOGGER.info("Sonos idle; switching off %s", self.config.avr_entity_id)
            self._spawn(self._call(SERVICE_TURN_OFF, self.config.avr_entity_id))
        self._refresh()

    # ----------------------------------------------------------------- output

    async def _send_avr_volume(self, display: float) -> None:
        # Several Sonos steps can map to one receiver step. Re-sending the current
        # value is not free: denonavr waits up to 2 s for a confirmation that a
        # no-change command may never get, and holds its send lock meanwhile.
        level = (avr := self._avr) and avr.attributes.get(ATTR_MEDIA_VOLUME_LEVEL)
        if level is not None and self.config.profile.to_display(level) == display:
            _LOGGER.debug("AVR already at %s %s; not sent", display, self.config.profile.unit)
            return
        self._avr_echo.expect(display)  # before sending: the report can beat the reply
        await self._call(
            SERVICE_VOLUME_SET,
            self.config.avr_entity_id,
            {ATTR_MEDIA_VOLUME_LEVEL: self.config.profile.to_level(display)},
        )

    async def _send_sonos_volume(self, volume: int) -> None:
        if _sonos_volume(self._sonos) == volume:
            return
        self._sonos_echo.expect(volume)
        await self._call(
            SERVICE_VOLUME_SET, self.config.sonos_entity_id, {ATTR_MEDIA_VOLUME_LEVEL: volume / 100}
        )

    async def _set_mute(self, entity_id: str, muted: bool, echo: EchoGuard[bool]) -> None:
        echo.expect(muted)
        await self._call(SERVICE_VOLUME_MUTE, entity_id, {ATTR_MEDIA_VOLUME_MUTED: muted})

    async def _call(self, service: str, entity_id: str, data: dict[str, Any] | None = None) -> None:
        started = monotonic()
        try:
            await self.hass.services.async_call(
                MP_DOMAIN, service, {ATTR_ENTITY_ID: entity_id, **(data or {})}, blocking=True
            )
        except HomeAssistantError as err:
            _LOGGER.warning("%s on %s failed: %s", service, entity_id, err)
        finally:
            # Timing for lag hunting: how long the target integration held the call.
            _LOGGER.debug(
                "%s %s %s took %.0f ms",
                service,
                entity_id,
                data or "",
                (monotonic() - started) * 1000,
            )

    # ---------------------------------------------------------------- plumbing

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        return self.entry.async_create_background_task(
            self.hass, coro, f"{self.entry.title}: bridge"
        )

    async def _wait_for(self, predicate: Callable[[State | None], bool], within: float) -> bool:
        """Wait until the AVR's state satisfies ``predicate``, or ``within`` seconds pass."""
        entity_id = self.config.avr_entity_id
        if predicate(self.hass.states.get(entity_id)):
            return True
        done = self.hass.loop.create_future()

        @callback
        def _check(event: Event[EventStateChangedData]) -> None:
            if not done.done() and predicate(event.data["new_state"]):
                done.set_result(None)

        unsub = async_track_state_change_event(self.hass, [entity_id], _check)
        try:
            async with asyncio.timeout(within):
                await done
            return True
        except TimeoutError:
            return predicate(self.hass.states.get(entity_id))
        finally:
            unsub()

    def _halt(self) -> None:
        self._cancel_idle()
        self._avr_volume.cancel()
        self._sonos_volume.cancel()
        if self._activation is not None and not self._activation.done():
            self._activation.cancel()
        self._starting = False

    def _refresh(self) -> None:
        """Re-derive timers and status, and tell entities if anything changed."""
        self._reschedule_idle()
        self._status = self._derive_status()
        for listener in list(self._listeners):
            listener()

    def _derive_status(self) -> Status:
        if not self._enabled:
            return Status.DISABLED
        if not (_present(self._avr) and _present(self._sonos)):
            return Status.UNAVAILABLE
        if self._starting:
            return Status.STARTING
        if self._on_our_source(self._avr):
            return Status.ACTIVE if _sonos_playing(self._sonos) else Status.IDLE
        return Status.STANDBY
