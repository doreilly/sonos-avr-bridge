# Sonos AVR Bridge

A Home Assistant integration that makes a receiver behave like a certified
"Works with Sonos" AVR for a Sonos Port wired to one of its inputs.

- **Play → on.** When the Port starts playing, the chosen zone powers on and
  switches to the chosen input, with an optional sound mode.
- **Volume.** In *Pass-through* mode, the Sonos volume slider drives the
  receiver within a range you set. Changes on the receiver move the slider, and
  mute syncs both ways. In *Fixed/Variable* mode, the receiver is set to a
  preset volume once each time it switches to Sonos.
- **Start cap.** If the slider would start playback above a set level, both the
  receiver and the slider are lowered to it.
- **Idle → off.** After *N* minutes without playback, the zone powers off,
  but only if it is still on the Sonos input.
- **Takeover.** Choose whether Sonos takes over a receiver already in use on
  another input, or leaves it alone.

It drives the receiver through Home Assistant's own media player integration,
so it works with any supported brand: `denonavr`, `onkyo`, `yamaha_musiccast`,
`anthemav`, `arcam_fmj`. Denon/Marantz volume is shown in dB; other brands
use 0–100 %.

Each bridge appears as a device with an **Enabled** switch, a **Status**
sensor (standby / starting / playing / idle / disabled / unavailable), and an
**Auto power-off** timestamp sensor.

## Requirements

- The Sonos integration and your receiver's integration, already set up.
- **Denon/Marantz:** turn on *Use telnet* (Denon AVR → Configure). Without it,
  HA polls the receiver every 10 s and volume sync lags. The bridge raises a
  Repairs notice when telnet is off.

## Development

```sh
uv sync                    # Python 3.14 venv with HA + test harness
uv run pytest              # tests against fake Sonos/Denon players
scripts/develop            # local HA at http://localhost:8123, integration loaded from source
uv run scripts/probe_port.py Basement   # watch the Port's volume/mute events (read-only)
HA_SSH=root@homeassistant.local scripts/deploy   # copy to HA OS and restart
```

In VS Code, the **Home Assistant (dev instance)** launch configuration runs HA
under the debugger. Breakpoints in `custom_components/` work.

**Versions.** The dev environment uses the HA version pinned by
`pytest-homeassistant-custom-component`, which trails upstream (2026.10.4 at
present). Bump both together in `pyproject.toml`.

**Local HA and real devices.** Run HA natively, not in Docker on macOS: Sonos
pushes events back over HTTP, and Docker Desktop's networking breaks that.
Allow Python through the macOS firewall when asked. Denon receivers have
historically allowed only one telnet client, so while the dev instance is
connected to the receiver, either leave telnet off in the dev copy of the
Denon integration or stop HA OS from using it.

## Design notes

- `bridge.py`: the state machine. State callbacks are synchronous; device I/O
  runs in background tasks owned by the config entry, so unloading the entry
  cancels everything.
- `volume.py`: the pure logic, with no HA imports.
  - **`EchoGuard`** suppresses echoes by *value*, not just by time. The bridge
    remembers what it recently sent each device and ignores reports of those
    values. A genuine change made on the other device during the window still
    gets through.
  - **`LatestWinsSender`** keeps at most one command queued per device, so a
    slider drag never builds a backlog.
  - **`VolumeMap`** is linear, and its round trip is a fixed point at every
    Sonos step (this is tested), so the two sides cannot creep apart.
- `profiles.py` holds per-brand volume scales and power-on settle times. To
  support a new brand, add a profile and its domain in `const.py`.
- Entities are stored by entity-registry ID, so renaming an `entity_id` does
  not break a bridge.
