"""End-to-end behaviour of the bridge against fake devices."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.const import STATE_OFF, STATE_ON, STATE_PAUSED, STATE_PLAYING, STATE_UNAVAILABLE
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.sonos_avr_bridge.const import DOMAIN
from custom_components.sonos_avr_bridge.profiles import DENON

from .conftest import Rig

STATUS = "sensor.port_receiver_status"


def db(level: float) -> float:
    return DENON.to_display(level)


async def start_playing(rig: Rig) -> None:
    rig.sonos.publish(STATE_PLAYING)
    await rig.settle()


async def test_play_powers_on_and_selects_input(rig: Rig) -> None:
    await rig.setup(start_volume_max=-35.0)
    assert rig.hass.states.get(STATUS).state == "standby"

    await start_playing(rig)

    assert rig.avr.state == STATE_ON
    assert rig.avr.attrs["source"] == "Sonos"
    # Sonos 50 maps to -40 dB (range -60..-20), under the -35 dB start cap: no change to Sonos.
    assert db(rig.avr.attrs["volume_level"]) == -40.0
    assert rig.sonos.calls_to("volume_set") == []
    assert rig.hass.states.get(STATUS).state == "active"


async def test_start_volume_is_capped_and_sonos_follows(rig: Rig) -> None:
    await rig.setup(start_volume_max=-35.0)
    rig.sonos.publish(volume_level=0.9)  # would be -24 dB

    await start_playing(rig)

    assert db(rig.avr.attrs["volume_level"]) == -35.0
    assert rig.sonos.attrs["volume_level"] == 0.62  # -35 dB maps back to 62 (62.5 rounds to even)


async def test_sound_mode_on_start(rig: Rig) -> None:
    await rig.setup(sound_mode="MULTI CH STEREO")
    await start_playing(rig)
    assert rig.avr.attrs["sound_mode"] == "MULTI CH STEREO"


async def test_retries_input_switch(rig: Rig) -> None:
    await rig.setup()
    original = rig.avr.handle
    dropped = []

    def flaky(service: str, data: dict) -> None:
        # The first select_source after power-on is ignored, as real receivers sometimes do.
        if service == "select_source" and not dropped:
            dropped.append(data)
            rig.avr.calls.append((service, data))
            return
        original(service, data)

    rig.avr.handle = flaky  # type: ignore[method-assign]
    await start_playing(rig)
    assert len(rig.avr.calls_to("select_source")) == 2
    assert rig.avr.attrs["source"] == "Sonos"


async def test_volume_syncs_both_ways_without_ping_pong(rig: Rig) -> None:
    await rig.setup()
    await start_playing(rig)
    rig.avr.calls.clear()
    rig.sonos.calls.clear()

    # Sonos slider -> receiver
    rig.sonos.publish(volume_level=0.37)
    await rig.settle()
    assert db(rig.avr.attrs["volume_level"]) == -45.0
    assert rig.sonos.calls_to("volume_set") == []  # the receiver's echo did not bounce back

    # Receiver knob -> Sonos slider
    rig.avr.publish(volume_level=DENON.to_level(-30.0))
    await rig.settle()
    assert rig.sonos.attrs["volume_level"] == 0.75
    assert len(rig.avr.calls_to("volume_set")) == 1  # only the first change; no echo back


async def test_slider_steps_within_one_db_send_nothing(rig: Rig) -> None:
    """Range -60..-20 is 0.4 dB per Sonos step; re-sending the same dB stalls denonavr."""
    await rig.setup()
    await start_playing(rig)  # Sonos 50 -> -40 dB
    rig.avr.calls.clear()

    for volume in (0.51, 0.52):  # -39.6, -39.2: both round to -40 / -39
        rig.sonos.publish(volume_level=volume)
        await rig.settle()

    sent = [db(c["volume_level"]) for c in rig.avr.calls_to("volume_set")]
    assert sent == [-39.0]


async def test_knob_beyond_range_does_not_fight(rig: Rig) -> None:
    await rig.setup()
    await start_playing(rig)
    rig.avr.calls.clear()

    rig.avr.publish(volume_level=DENON.to_level(-10.0))  # above the -20 dB max
    await rig.settle()

    assert rig.sonos.attrs["volume_level"] == 1.0
    assert db(rig.avr.attrs["volume_level"]) == -10.0  # not dragged back to -20
    assert rig.avr.calls_to("volume_set") == []


async def test_mute_syncs_both_ways(rig: Rig) -> None:
    await rig.setup()
    await start_playing(rig)

    rig.sonos.publish(is_volume_muted=True)
    await rig.settle()
    assert rig.avr.attrs["is_volume_muted"] is True

    rig.avr.publish(is_volume_muted=False)
    await rig.settle()
    assert rig.sonos.attrs["is_volume_muted"] is False
    assert len(rig.sonos.calls_to("volume_mute")) == 1


async def test_no_sync_when_receiver_on_another_input(rig: Rig) -> None:
    await rig.setup()
    rig.avr.publish(STATE_ON, source="TV Audio")
    await rig.settle()

    rig.sonos.publish(volume_level=0.8)
    rig.avr.publish(volume_level=DENON.to_level(-30.0))
    await rig.settle()

    assert rig.avr.calls_to("volume_set") == []
    assert rig.sonos.calls_to("volume_set") == []


async def test_idle_timeout_powers_off_zone(rig: Rig) -> None:
    await rig.setup(idle_timeout=5)
    await start_playing(rig)

    rig.sonos.publish(STATE_PAUSED)
    await rig.settle()
    assert rig.hass.states.get(STATUS).state == "idle"
    assert rig.hass.states.get("sensor.port_receiver_auto_power_off").state not in ("unknown", None)

    async_fire_time_changed(rig.hass, dt_util.utcnow() + timedelta(minutes=4))
    await rig.settle()
    assert rig.avr.state == STATE_ON

    async_fire_time_changed(rig.hass, dt_util.utcnow() + timedelta(minutes=6))
    await rig.settle()
    assert rig.avr.state == STATE_OFF
    assert rig.hass.states.get("sensor.port_receiver_auto_power_off").state == "unknown"


async def test_resuming_cancels_idle_timer_and_keeps_volume(rig: Rig) -> None:
    await rig.setup(idle_timeout=5)
    await start_playing(rig)
    rig.sonos.publish(STATE_PAUSED)
    await rig.settle()
    rig.avr.calls.clear()

    await start_playing(rig)
    async_fire_time_changed(rig.hass, dt_util.utcnow() + timedelta(minutes=10))
    await rig.settle()

    assert rig.avr.state == STATE_ON
    assert rig.avr.calls == []  # already on Sonos: no re-selection, no volume reset


async def test_switching_away_cancels_idle_timer(rig: Rig) -> None:
    await rig.setup(idle_timeout=5)
    await start_playing(rig)
    rig.sonos.publish(STATE_PAUSED)
    rig.avr.publish(source="TV Audio")
    await rig.settle()

    async_fire_time_changed(rig.hass, dt_util.utcnow() + timedelta(minutes=10))
    await rig.settle()
    assert rig.avr.state == STATE_ON


async def test_takeover_when_off_leaves_busy_receiver_alone(rig: Rig) -> None:
    await rig.setup(takeover="when_off")
    rig.avr.publish(STATE_ON, source="TV Audio")
    await start_playing(rig)
    assert rig.avr.attrs["source"] == "TV Audio"


async def test_takeover_always_switches_busy_receiver(rig: Rig) -> None:
    await rig.setup()
    rig.avr.publish(STATE_ON, source="TV Audio")
    await start_playing(rig)
    assert rig.avr.attrs["source"] == "Sonos"
    assert rig.avr.calls_to("turn_on") == []


async def test_line_in_is_not_playback(rig: Rig) -> None:
    await rig.setup()
    rig.sonos.publish(STATE_PLAYING, source="Line-in")
    await rig.settle()
    assert rig.avr.state == STATE_OFF


async def test_sonos_appearing_mid_song_does_not_grab_receiver(rig: Rig) -> None:
    rig.sonos.publish(STATE_UNAVAILABLE)
    await rig.setup()
    await start_playing(rig)
    assert rig.avr.state == STATE_OFF


async def test_fixed_mode_presets_volume_and_ignores_slider(rig: Rig) -> None:
    await rig.setup(volume_mode="fixed", preset_volume=-25.0)
    rig.avr.attrs["is_volume_muted"] = True
    await start_playing(rig)

    assert db(rig.avr.attrs["volume_level"]) == -25.0
    assert rig.avr.attrs["is_volume_muted"] is False

    rig.sonos.publish(volume_level=0.1)
    await rig.settle()
    assert db(rig.avr.attrs["volume_level"]) == -25.0


async def test_disable_switch(rig: Rig) -> None:
    await rig.setup()
    await rig.hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.port_receiver_enabled"}, blocking=True
    )
    await start_playing(rig)
    assert rig.avr.state == STATE_OFF
    assert rig.hass.states.get(STATUS).state == "disabled"


async def test_telnet_repair_issue(rig: Rig) -> None:
    rig.hass.config_entries.async_update_entry(rig.avr_entry, options={"use_telnet": False})
    entry = await rig.setup()
    issues = ir.async_get(rig.hass)
    issue_id = f"denon_telnet_{entry.entry_id}"
    assert issues.async_get_issue(DOMAIN, issue_id) is not None

    rig.hass.config_entries.async_update_entry(rig.avr_entry, options={"use_telnet": True})
    await rig.settle()
    assert issues.async_get_issue(DOMAIN, issue_id) is None
