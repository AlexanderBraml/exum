"""Bluetooth Fitness Machine Service (FTMS, 0x1826) encoding for an indoor bike.

Pure byte encoding/decoding, no I/O. Field layouts follow the FTMS 1.0 spec.
"""
import struct
from dataclasses import dataclass, field


def uuid16(short: int) -> str:
    return f"0000{short:04x}-0000-1000-8000-00805f9b34fb"


SERVICE = uuid16(0x1826)
FEATURE = uuid16(0x2ACC)
INDOOR_BIKE_DATA = uuid16(0x2AD2)
TRAINING_STATUS = uuid16(0x2AD3)
RESISTANCE_RANGE = uuid16(0x2AD6)
POWER_RANGE = uuid16(0x2AD8)
CONTROL_POINT = uuid16(0x2AD9)
STATUS = uuid16(0x2ADA)

# Fitness Machine Feature: 32-bit machine features + 32-bit target setting features.
MACHINE_POWER_MEASUREMENT = 1 << 14
TARGET_RESISTANCE = 1 << 2
TARGET_POWER = 1 << 3
TARGET_INDOOR_BIKE_SIMULATION = 1 << 13
FEATURES = struct.pack(
    "<II", MACHINE_POWER_MEASUREMENT, TARGET_RESISTANCE | TARGET_POWER | TARGET_INDOOR_BIKE_SIMULATION
)

MIN_LEVEL, MAX_LEVEL = 1, 20
# Supported Resistance Level Range: min, max, increment (sint16, uint16 per spec; unit 0.1).
RESISTANCE_RANGE_VALUE = struct.pack("<hhH", MIN_LEVEL * 10, MAX_LEVEL * 10, 10)
# Supported Power Range: min, max (sint16 W), increment (uint16 W).
POWER_RANGE_VALUE = struct.pack("<hhH", 0, 500, 1)

# Service Data in the advertisement: flags=available, machine type bit 5 = indoor bike.
ADV_SERVICE_DATA = bytes([0x01, 0x20, 0x00])

# Indoor Bike Data flags: bit 0 "More Data" = 0 means instantaneous speed is present.
IBD_INSTANT_POWER = 1 << 6


def indoor_bike_data(speed_kmh: float, power_w: int) -> bytes:
    speed = max(0, min(0xFFFF, round(speed_kmh * 100)))
    power = max(-0x8000, min(0x7FFF, int(power_w)))
    return struct.pack("<HHh", IBD_INSTANT_POWER, speed, power)


# Control point opcodes.
OP_REQUEST_CONTROL = 0x00
OP_RESET = 0x01
OP_TARGET_RESISTANCE = 0x04
OP_TARGET_POWER = 0x05
OP_START = 0x07
OP_STOP = 0x08
OP_SIMULATION = 0x11
OP_RESPONSE = 0x80

RESULT_SUCCESS = 0x01
RESULT_NOT_SUPPORTED = 0x02
RESULT_INVALID_PARAMETER = 0x03
RESULT_FAILED = 0x04
RESULT_NOT_PERMITTED = 0x05


@dataclass
class Command:
    opcode: int
    params: dict = field(default_factory=dict)


class ParseError(ValueError):
    pass


def parse_control_point(data: bytes) -> Command:
    if not data:
        raise ParseError("empty")
    op, rest = data[0], data[1:]
    try:
        if op in (OP_REQUEST_CONTROL, OP_RESET, OP_START):
            return Command(op)
        if op == OP_STOP:
            return Command(op, {"control": rest[0] if rest else 1})
        if op == OP_TARGET_RESISTANCE:
            # Spec: uint8 with resolution 0.1. Some apps send sint16; accept both.
            raw = rest[0] if len(rest) == 1 else struct.unpack("<h", rest[:2])[0]
            return Command(op, {"resistance": raw / 10})
        if op == OP_TARGET_POWER:
            return Command(op, {"power": struct.unpack("<h", rest[:2])[0]})
        if op == OP_SIMULATION:
            wind, grade, crr, cw = struct.unpack("<hhBB", rest[:6])
            return Command(op, {"wind": wind / 1000, "grade": grade / 100, "crr": crr / 10000, "cw": cw / 100})
    except (struct.error, IndexError) as e:
        raise ParseError(f"opcode 0x{op:02x}: {e}") from e
    return Command(op)


def control_response(opcode: int, result: int) -> bytes:
    return bytes([OP_RESPONSE, opcode, result])


# Fitness Machine Status opcodes.
def status_reset() -> bytes:
    return b"\x01"


def status_stopped() -> bytes:
    return b"\x02\x01"


def status_started() -> bytes:
    return b"\x04"


def status_target_resistance(level: float) -> bytes:
    return b"\x07" + bytes([max(0, min(255, round(level * 10)))])


def status_target_power(watts: int) -> bytes:
    return b"\x08" + struct.pack("<h", int(watts))


def status_simulation(wind: float, grade: float, crr: float, cw: float) -> bytes:
    return b"\x12" + struct.pack("<hhBB", round(wind * 1000), round(grade * 100), round(crr * 10000), round(cw * 100))


# The FTMS GATT table shared by every transport (BLE peripheral, DirCon):
# (uuid, flags, initial value). Flags use BlueZ names.
CHARACTERISTICS = [
    (FEATURE, ("read",), FEATURES),
    (INDOOR_BIKE_DATA, ("notify",), indoor_bike_data(0, 0)),
    (RESISTANCE_RANGE, ("read",), RESISTANCE_RANGE_VALUE),
    (POWER_RANGE, ("read",), POWER_RANGE_VALUE),
    (CONTROL_POINT, ("write", "indicate"), b""),
    (STATUS, ("notify",), b""),
]


def handle_control(data: bytes, on_command) -> tuple[Command | None, bytes]:
    """Parse a control point write, run `on_command(Command) -> result`, return (cmd, indication)."""
    try:
        cmd = parse_control_point(data)
    except ParseError:
        return None, control_response(data[0] if data else 0, RESULT_INVALID_PARAMETER)
    return cmd, control_response(cmd.opcode, on_command(cmd))
