import struct

import pytest

from exum import ftms
from exum.control import Controller, erg_level, power_at


def test_indoor_bike_data_layout():
    data = ftms.indoor_bike_data(25.37, 180)
    flags, speed, power = struct.unpack("<HHh", data)
    assert flags == 0x0040  # speed present (bit 0 clear), power present
    assert speed == 2537
    assert power == 180


def test_feature_bits():
    machine, target = struct.unpack("<II", ftms.FEATURES)
    assert machine & (1 << 14)
    assert target & (1 << 2) and target & (1 << 3) and target & (1 << 13)


@pytest.mark.parametrize(
    "raw, opcode, params",
    [
        ("00", 0x00, {}),
        ("07", 0x07, {}),
        ("08 02", 0x08, {"control": 2}),
        ("05 96 00", 0x05, {"power": 150}),
        ("04 32", 0x04, {"resistance": 5.0}),
        ("11 00 00 2c 01 28 33", 0x11, {"wind": 0.0, "grade": 3.0, "crr": 0.004, "cw": 0.51}),
        ("11 00 00 9c ff 28 33", 0x11, {"wind": 0.0, "grade": -1.0, "crr": 0.004, "cw": 0.51}),
    ],
)
def test_parse_control_point(raw, opcode, params):
    cmd = ftms.parse_control_point(bytes.fromhex(raw))
    assert cmd.opcode == opcode
    assert cmd.params == params


def test_parse_control_point_truncated():
    with pytest.raises(ftms.ParseError):
        ftms.parse_control_point(bytes.fromhex("05 96"))


def test_control_response():
    assert ftms.control_response(0x05, ftms.RESULT_SUCCESS) == bytes.fromhex("80 05 01")


# (level, speed km/h, power W) measured in the Kinomap session
MEASURED = [(1, 29.5, 32), (5, 18.6, 48), (8, 26.5, 110), (14, 22.7, 154), (20, 40.7, 443)]


@pytest.mark.parametrize("level, speed, power", MEASURED)
def test_power_model_close_to_measurements(level, speed, power):
    assert power_at(level, speed) == pytest.approx(power, rel=0.2)


@pytest.mark.parametrize("level, speed, power", MEASURED)
def test_erg_level_recovers_level(level, speed, power):
    assert abs(erg_level(power, speed) - level) <= 1


def test_erg_holds_between_changes():
    c = Controller()
    c.set_power(200)
    first = c.on_data(25.0, current_level=1, now=100.0)
    assert first is not None and first > 1
    assert c.on_data(20.0, current_level=first, now=101.0) is None  # within hold time
    assert c.on_data(20.0, current_level=first, now=103.0) not in (None, first)


def test_erg_ignores_standstill_and_manual():
    c = Controller()
    assert c.on_data(25.0, current_level=1, now=0) is None  # manual
    c.set_power(200)
    assert c.on_data(1.0, current_level=1, now=10) is None  # not moving


def test_sim_level_follows_grade():
    c = Controller(base_level=5, grade_gain=1.0)
    assert c.set_grade(0) == 5
    assert c.set_grade(4.0) == 9
    assert c.set_grade(-10) == 1
    assert c.set_grade(30) == 20


def test_shift_moves_base_level_in_sim_mode():
    c = Controller(base_level=5, grade_gain=1.0)
    assert c.shift(1) is None  # manual mode: caller changes the level itself
    c.set_grade(2.0)
    assert c.shift(1) == 8 and c.base_level == 6
    assert c.set_grade(2.0) == 8  # the next grade update keeps the new gear
    assert c.shift(-10) == 3 and c.base_level == 1
