# exum

A Linux bridge that turns a **Finnlo Exum XTR BT** exercise bike into a smart trainer.

The bike's console (it advertises as `TC174`) speaks its own Bluetooth protocol.
Training apps don't understand it. The bridge connects to the console and offers it
to apps as a standard **FTMS indoor bike** (Bluetooth Fitness Machine Service), in
two ways:

- **Bluetooth**: a BlueZ GATT peripheral named `Exum FTMS`, for an app on a phone or
  another computer.
- **Wahoo Direct Connect (DirCon)**: the same FTMS table over TCP, announced over mDNS.
  This is for MyWhoosh running on the same Linux PC. See [MyWhoosh on Linux](#mywhoosh-on-linux).

Apps get speed and power, and can control resistance with ERG power targets,
simulation grade or a direct resistance level. A web page lets you watch the bike
and change resistance from a phone.

## Run

Needs Python 3.15+, [uv](https://docs.astral.sh/uv/), BlueZ, and avahi-daemon for DirCon.

```bash
uv run python -m exum.server --port 8080
```

Wake the console, then open `http://<pc-ip>:8080` on your phone (same network).
The bridge reconnects to the bike whenever the link drops.

| Option | Effect |
| --- | --- |
| `--ftms ble,dircon` | Which FTMS transports to offer: `ble`, `dircon`, or both (default). |
| `--dircon-name NAME` | mDNS name for DirCon (default `Exum FTMS`). |
| `--simulate` | No bike needed: a simulated rider at about 28 km/h whose power follows the resistance level. |
| `--debug` | Log every DirCon packet and every bike frame. |

## Phone page

Shows speed, power, level, distance, energy and time, plus what the app is doing
(manual, ERG, simulation).

- **−/+** change the resistance level. While an app is controlling resistance with
  grades (simulation mode), they act as gears instead. They move the base level, and
  the grade is added on top, so the app's next grade update doesn't undo your shift.
  The console's own buttons are disabled while an app is connected.
- **Base level** and **grade gain** set how grade becomes resistance in simulation
  mode: `level = base + grade% × gain`, kept within 1–20.

## How control works

`exum/control.py` turns app targets into the bike's 20 resistance levels:

- **ERG**: power ≈ (0.41 + 0.48 × level) × speed (km/h). This model was fitted to a
  recorded session. Every 2 s at most, the bridge picks the level that gives the
  target power at your current speed.
- **Simulation**: base level plus grade × gain (see above). The app's wind and
  rolling-resistance values are ignored.
- **Resistance**: the app's level, rounded to the nearest whole level.

The console reports speed and power about once a second and no cadence, so apps
show 0 rpm.

## MyWhoosh on Linux

MyWhoosh runs under Wine (Lutris and GE-Proton), with the
mywhoosh-linux shim (by Dj0ulo). The shim's Bluetooth
helper scans on the same adapter the bridge advertises from, and an adapter
doesn't see its own advertisements, so the game never finds `Exum FTMS` over Bluetooth.
Use DirCon instead:

1. Make sure avahi-daemon is running, and start the bridge (DirCon is on by default).
2. In MyWhoosh, open the pairing screen. `Exum FTMS` appears as a network trainer.
3. Pair it once. It fills both the Power Source and Controllable slots.

The bridge does the following, which MyWhoosh's DirCon client needs (worked out from
its `WindowsConnectivity.dll`; details are in `exum/dircon.py`):

- **Indoor Bike Data at least once a second**, even before the bike is connected. The
  game drops a trainer after 5 s without data and never reconnects. It also marks the
  trainer as connected only after the first data frame.
- **A non-zero `serial-number` in the mDNS record**. The game uses it as the device
  ID and ignores devices whose ID is 0. They then never show as connected and never
  receive grade or ERG targets.
- **Control point replies to the client that sent the command**. The game never
  subscribes to them.

If the game's saved pairing is from an older bridge version (a different serial
number), remove `Exum FTMS` from its slots and pair it again.

## Layout

| Path | What |
| --- | --- |
| `exum/protocol.py` | The console's frame format (`5b … 5d`, sum checksum), decoded from a Kinomap session. |
| `exum/bike.py` | Bluetooth link to the console: handshake, data stream, set level. |
| `exum/ftms.py` | FTMS encoding: Indoor Bike Data, control point, status, the shared GATT table. |
| `exum/control.py` | ERG/simulation/resistance → level. |
| `exum/peripheral.py` | BlueZ FTMS peripheral (advertisement and GATT over D-Bus). |
| `exum/dircon.py` | Wahoo Direct Connect server and avahi publishing. |
| `exum/sim.py` | Simulated bike for `--simulate`. |
| `exum/server.py` | Web server, session and wiring; entry point. |
| `tools/` | Reverse-engineering helpers: `scan.py`, `sniff.py`, `btsnoop.py`, `live.py` (terminal client). |
| `tests/` | Unit tests for FTMS encoding, the controller and DirCon framing and sessions. |

## Tests

```bash
uv run pytest
```
