"""Turn app targets (ERG power, simulation grade, resistance) into Exum levels.

Power model, fitted to a Kinomap session (logs/kinomap1.txt):
    power_W ≈ k(level) * speed_kmh,   k(level) = K0 + K1 * level
"""
import time
from collections.abc import Iterable

from .ftms import MAX_LEVEL, MIN_LEVEL

K0 = 0.41
K1 = 0.48

ERG_MIN_SPEED = 3.0  # km/h; below this the bike isn't really moving
ERG_HOLD_S = 2.0  # minimum time between level changes in ERG


def clamp_level(level: float) -> int:
    return max(MIN_LEVEL, min(MAX_LEVEL, round(level)))


def power_at(level: int, speed_kmh: float) -> float:
    return (K0 + K1 * level) * speed_kmh


def erg_level(target_w: float, speed_kmh: float) -> int:
    return clamp_level((target_w / speed_kmh - K0) / K1)


def fit(samples: Iterable[tuple[int, float, int]]) -> tuple[float, float]:
    """Least-squares K0, K1 from (level, speed_kmh, power_w) samples."""
    pts = [(lvl, p / v) for lvl, v, p in samples if v > 5]
    n = len(pts)
    sx = sum(x for x, _ in pts)
    sy = sum(y for _, y in pts)
    sxx = sum(x * x for x, _ in pts)
    sxy = sum(x * y for x, y in pts)
    k1 = (n * sxy - sx * sy) / (n * sxx - sx * sx)
    return (sy - k1 * sx) / n, k1


class Controller:
    """Holds the current mode and decides which level the bike should be on."""

    def __init__(self, base_level: int = 5, grade_gain: float = 1.0):
        self.mode = "manual"  # manual | erg | sim | resistance
        self.target_power = 0
        self.grade = 0.0
        self.base_level = base_level
        self.grade_gain = grade_gain
        self._last_change = 0.0

    def manual(self) -> None:
        self.mode = "manual"

    def set_power(self, watts: int) -> None:
        self.mode, self.target_power = "erg", watts
        self._last_change = 0.0

    def set_grade(self, grade_pct: float) -> int:
        self.mode, self.grade = "sim", grade_pct
        return self.sim_level()

    def set_resistance(self, level: float) -> int:
        self.mode = "resistance"
        return clamp_level(level)

    def shift(self, delta: int) -> int | None:
        """Gear change from the rider. In simulation mode the app re-sends the grade every
        second, so a plain level change would be undone at once: shift the base level instead
        and return the new level. Outside simulation mode return None (caller sets the level)."""
        if self.mode != "sim":
            return None
        self.base_level = clamp_level(self.base_level + delta)
        return self.sim_level()

    def sim_level(self) -> int:
        return clamp_level(self.base_level + self.grade * self.grade_gain)

    def on_data(self, speed_kmh: float, current_level: int, now: float | None = None) -> int | None:
        """Called once per data frame. Returns a new level to apply, or None."""
        if self.mode != "erg" or speed_kmh < ERG_MIN_SPEED:
            return None
        now = time.monotonic() if now is None else now
        if now - self._last_change < ERG_HOLD_S:
            return None
        level = erg_level(self.target_power, speed_kmh)
        if level == current_level:
            return None
        self._last_change = now
        return level
