"""Pure volume logic."""

from __future__ import annotations

import asyncio

import pytest

from custom_components.sonos_avr_bridge.profiles import DENON, GENERIC
from custom_components.sonos_avr_bridge.volume import EchoGuard, LatestWinsSender, VolumeMap


def test_denon_scale_roundtrip() -> None:
    assert DENON.to_display(0.3) == -50.0
    assert DENON.to_level(-50.0) == pytest.approx(0.3)
    assert DENON.to_display(0.303) == -50.0  # whole dB: what denonavr's telnet path can set
    assert DENON.to_display(1.0) == 18.0  # HA allows 1.0 = +20 dB; receiver caps at +18


@pytest.mark.parametrize(
    ("sonos", "db"), [(0, -60.0), (100, -20.0), (50, -40.0), (37, -45.0), (-5, -60.0), (120, -20.0)]
)
def test_sonos_to_avr(sonos: int, db: float) -> None:
    assert VolumeMap(DENON, -60, -20).sonos_to_avr(sonos) == db


def test_avr_outside_range_pins_slider() -> None:
    vmap = VolumeMap(DENON, -60, -20)
    assert vmap.avr_to_sonos(-10) == 100
    assert vmap.avr_to_sonos(-70) == 0


def test_every_sonos_step_is_a_fixed_point() -> None:
    """Sonos -> AVR -> Sonos must not drift, or the two sides would chase each other."""
    for vmap in (VolumeMap(DENON, -60, -20), VolumeMap(DENON, -80, 0), VolumeMap(GENERIC, 10, 70)):
        for s in range(101):
            avr = vmap.sonos_to_avr(s)
            assert vmap.sonos_to_avr(vmap.avr_to_sonos(avr)) == avr


def test_echo_guard_expires() -> None:
    now = [0.0]
    guard = EchoGuard[float](3.0, lambda a, b: abs(a - b) <= 0.25, clock=lambda: now[0])
    guard.expect(-40.0)
    assert guard.is_echo(-40.0)
    assert guard.is_echo(-40.0)  # repeated reports are all echoes
    assert not guard.is_echo(-39.5)
    now[0] = 3.5
    assert not guard.is_echo(-40.0)


async def test_latest_wins_coalesces() -> None:
    sent: list[int] = []
    gate = asyncio.Event()

    async def send(v: int) -> None:
        sent.append(v)
        await gate.wait()

    sender = LatestWinsSender[int]("test", send, asyncio.ensure_future)
    for v in range(10):
        sender.submit(v)
        await asyncio.sleep(0)
    gate.set()
    await asyncio.sleep(0.01)
    assert sent == [0, 9]
