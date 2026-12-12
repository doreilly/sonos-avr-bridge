"""Per-brand knowledge of how an AVR integration expresses volume.

HA media players speak volume as a 0..1 float. That's fine on the wire but
useless in a settings form: a Denon owner thinks in dB. A profile converts
between HA's level and the unit the user sees, and quantizes to the receiver's
real step so that echo detection compares like with like.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class AvrProfile:
    """Volume scale and timing quirks for one AVR integration."""

    unit: str
    display_min: float
    display_max: float
    step: float
    # display = level * scale + offset
    scale: float = 100.0
    offset: float = 0.0
    # Pause after the AVR reports "on" before it reliably accepts input changes.
    settle_seconds: float = 1.0
    # Defaults offered when the bridge is first created, in display units.
    default_min: float = 20.0
    default_max: float = 60.0
    default_start_max: float = 35.0
    default_preset: float = 40.0

    def to_display(self, level: float) -> float:
        """HA volume level (0..1) -> display units, snapped to the device step."""
        return self.quantize(level * self.scale + self.offset)

    def to_level(self, display: float) -> float:
        """Display units -> HA volume level (0..1)."""
        return min(1.0, max(0.0, (self.quantize(display) - self.offset) / self.scale))

    def quantize(self, display: float) -> float:
        """Snap to the receiver's step and clamp to its range."""
        snapped = round(display / self.step) * self.step
        return min(self.display_max, max(self.display_min, snapped))


# denonavr: dB = level * 100 - 80, receiver range -80..+18 dB. The receiver
# itself has 0.5 dB steps, but denonavr's telnet path sends MV{int(dB + 80)}
# and truncates the half step (HTTP keeps it). With telnet on, which volume
# sync needs, only whole dB reaches the receiver, so use whole-dB steps.
# Otherwise a commanded -45.5 comes back as -46 and looks like a knob turn.
DENON = AvrProfile(
    unit="dB",
    display_min=-80.0,
    display_max=18.0,
    step=1.0,
    offset=-80.0,
    settle_seconds=2.0,
    default_min=-60.0,
    default_max=-20.0,
    default_start_max=-35.0,
    default_preset=-30.0,
)

GENERIC = AvrProfile(unit="%", display_min=0.0, display_max=100.0, step=1.0)

_PROFILES: dict[str, AvrProfile] = {"denonavr": DENON}


def profile_for(domain: str) -> AvrProfile:
    """Return the profile for an AVR integration domain."""
    return _PROFILES.get(domain, GENERIC)
