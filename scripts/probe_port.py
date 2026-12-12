"""Watch a Sonos player's RenderingControl events, to learn how its line-out modes behave.

Read-only: it changes nothing on the speaker.

    uv run scripts/probe_port.py "Living Room"          # name as shown in the Sonos app
    uv run scripts/probe_port.py 192.168.1.50           # or its IP

Run it once per line-out mode (Sonos app -> Settings -> System -> Port -> Line-Out Level),
moving the volume slider and toggling mute each time. What we want to learn:

  1. In Pass-through, do Volume/Mute events still arrive when the slider moves?
  2. Does any variable distinguish Pass-through from Fixed (OutputFixed alone may not)?

The first event after subscribing carries the full state, so diffing the "initial state"
dump between modes answers (2).

macOS will ask to allow incoming connections for Python: allow it, or no events arrive.
"""

from __future__ import annotations

import ipaddress
import queue
import sys
import time

import soco
from soco.events import event_listener


def find(target: str) -> soco.SoCo:
    try:
        ipaddress.ip_address(target)
        return soco.SoCo(target)
    except ValueError:
        pass
    speaker = soco.discovery.by_name(target)
    if speaker is None:
        names = sorted(s.player_name for s in soco.discover(timeout=5) or ())
        sys.exit(f"No player named {target!r}. Found: {', '.join(names) or 'none'}")
    return speaker


def main() -> None:
    speaker = find(sys.argv[1] if len(sys.argv) > 1 else "Port")
    info = speaker.get_speaker_info()
    print(f"{speaker.player_name} ({info.get('model_name')}, {speaker.ip_address}, {speaker.uid})")
    print(f"  volume={speaker.volume} mute={speaker.mute}")
    print(f"  supports_fixed_volume={speaker.supports_fixed_volume}")
    print(f"  fixed_volume={speaker.fixed_volume}")
    group = speaker.group
    members = [m.player_name for m in group.members]
    print(f"  group coordinator={group.coordinator.player_name} members={members}")

    sub = speaker.renderingControl.subscribe(auto_renew=True)
    print(f"\nSubscribed (listener on {event_listener.address}).")
    print("Move the slider and toggle mute; Ctrl-C to stop.\n")
    first = True
    try:
        while True:
            try:
                event = sub.events.get(timeout=1)
            except queue.Empty:
                continue
            stamp = time.strftime("%H:%M:%S")
            if first:
                print(f"[{stamp}] initial state:")
                for key, value in sorted(event.variables.items()):
                    print(f"    {key} = {value!r}")
                first = False
            else:
                changed = {k: v for k, v in event.variables.items() if k != "last_change"}
                print(f"[{stamp}] {changed}")
    except KeyboardInterrupt:
        pass
    finally:
        sub.unsubscribe()
        event_listener.stop()


if __name__ == "__main__":
    main()
