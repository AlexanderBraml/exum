"""BLE connection to the console: handshake, data stream, resistance control."""
import asyncio
from collections.abc import Callable

from bleak import BleakClient, BleakScanner

from . import protocol as p

NOTIFY = "49535343-1e4d-4bd9-ba61-23c647249616"
WRITE = "49535343-8841-43f4-a8d4-ecbe34729bb3"
NAME = "TC174"


class Bike:
    def __init__(self, on_data: Callable[[p.Data], None], on_frame: Callable[[bytes], None] | None = None):
        self.on_data = on_data
        self.on_frame = on_frame
        self.client: BleakClient | None = None
        self.level: int | None = None
        self.disconnected = asyncio.Event()

    @property
    def connected(self) -> bool:
        return bool(self.client and self.client.is_connected)

    async def connect(self, address: str | None = None) -> None:
        if address is None:
            dev = await BleakScanner.find_device_by_name(NAME, timeout=15)
            if dev is None:
                raise RuntimeError(f"{NAME} not found - is the console awake and free?")
            address = dev.address
        self.disconnected.clear()
        self.client = BleakClient(address, timeout=20, disconnected_callback=lambda _c: self.disconnected.set())
        await self.client.connect()
        await self.client.start_notify(NOTIFY, self._notify)
        for cmd, payload in (p.HELLO, p.INIT, p.START_STREAM):
            await self._send(p.build(cmd, payload))
            await asyncio.sleep(0.3)

    async def set_level(self, level: int) -> None:
        await self._send(p.set_level(level))
        self.level = level

    async def disconnect(self) -> None:
        if self.client:
            await self.client.disconnect()

    async def _send(self, frame: bytes) -> None:
        assert self.client
        await self.client.write_gatt_char(WRITE, frame, response=True)

    def _notify(self, _char, data: bytearray) -> None:
        frame = bytes(data)
        if self.on_frame:
            self.on_frame(frame)
        parsed = p.parse(frame)
        if parsed and parsed[0] == p.DATA:
            self.on_data(p.parse_data(parsed[1]))
