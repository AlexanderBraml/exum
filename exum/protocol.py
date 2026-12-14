"""Frame format of the Finnlo Exum XTR BT console (SIGNAL SMD8107, ISSC BLE UART).

Every frame: 5b <type> <total_len> <payload...> <sum> 5d
  sum = (type + total_len + payload) & 0xff

Decoded from a Kinomap session (logs/snoop):
  host -> bike  83 30           hello      (bike answers c3 31)
  host -> bike  c1 31           ?          (part of the start sequence)
  host -> bike  82 31           start      (bike answers c2 30, then streams 85 frames at 1 Hz)
  host -> bike  c5 LL           set resistance level LL
  bike -> host  85 AA AA 00 BB BB   AA = speed in 0.1 km/h (LE), BB = power in W (LE)
  bike -> host  81 ...          idle announce, sent a few times before a host has started the stream

The console does not send cadence (Kinomap shows none either).
"""
from dataclasses import dataclass

START, END = 0x5B, 0x5D

HELLO = (0x83, b"\x30")
INIT = (0xC1, b"\x31")
START_STREAM = (0x82, b"\x31")
SET_LEVEL = 0xC5
DATA = 0x85


def build(cmd: int, payload: bytes = b"") -> bytes:
    length = len(payload) + 5
    body = bytes([cmd, length]) + payload
    return bytes([START]) + body + bytes([sum(body) & 0xFF, END])


def set_level(level: int) -> bytes:
    if not 1 <= level <= 0xFF:
        raise ValueError(level)
    return build(SET_LEVEL, bytes([level]))


def parse(frame: bytes) -> tuple[int, bytes] | None:
    """Return (type, payload) for a valid frame, else None."""
    if len(frame) < 5 or frame[0] != START or frame[-1] != END or frame[2] != len(frame):
        return None
    if sum(frame[1:-2]) & 0xFF != frame[-2]:
        return None
    return frame[1], frame[3:-2]


@dataclass
class Data:
    speed_kmh: float
    power_w: int
    unknown: int  # always 0 so far (heart rate without a chest strap?)


def parse_data(payload: bytes) -> Data:
    return Data(
        speed_kmh=int.from_bytes(payload[0:2], "little") / 10,
        unknown=payload[2],
        power_w=int.from_bytes(payload[3:5], "little"),
    )
