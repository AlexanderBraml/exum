"""A simulated Exum console for testing without the bike: same interface as bike.Bike.

Rides at a steady cadence-like speed and reports the power the fitted model gives for the
current level (control.power_at), so ERG and simulation targets visibly change the power.
"""
import asyncio
import logging
import math
import time
from collections.abc import Callable

from .control import power_at
from .protocol import Data

log = logging.getLogger("exum.sim")


class SimBike:
    def __init__(self, on_data: Callable[[Data], None], speed_kmh: float = 28.0):
        self.on_data = on_data
        self.speed_kmh = speed_kmh
        self.level: int | None = None
        self.disconnected = asyncio.Event()
        self._task: asyncio.Task | None = None

    @property
    def connected(self) -> bool:
        return self._task is not None and not self._task.done()

    async def connect(self, address: str | None = None) -> None:
        self.disconnected.clear()
        self._task = asyncio.create_task(self._stream())
        log.info("simulated bike riding at ~%.0f km/h", self.speed_kmh)

    async def set_level(self, level: int) -> None:
        if level != self.level:
            log.info("simulated bike: level %s -> %d", self.level, level)
        self.level = level

    async def disconnect(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None
        self.disconnected.set()

    async def _stream(self) -> None:
        t0 = time.monotonic()
        while True:
            await asyncio.sleep(1)
            # a gentle +-1.5 km/h wobble so the numbers move
            speed = self.speed_kmh + 1.5 * math.sin((time.monotonic() - t0) / 8)
            level = self.level or 1
            self.on_data(Data(round(speed, 1), round(power_at(level, speed)), 0))
