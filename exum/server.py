"""Web server: keeps the bike connected and serves a control page for phone/browser.

Run:  uv run python -m exum.server [--port 8080]
Open: http://<laptop-ip>:8080 on the phone (same Wi-Fi).
"""
import argparse
import asyncio
import json
import logging
import time
from pathlib import Path

from aiohttp import WSMsgType, web

from .bike import Bike
from .protocol import Data

log = logging.getLogger("exum")
STATIC = Path(__file__).parent / "static"
MIN_LEVEL, MAX_LEVEL = 1, 20


class Session:
    """Bike connection plus ride totals, shared by all browser clients."""

    def __init__(self) -> None:
        self.bike = Bike(on_data=self.on_data)
        self.clients: set[web.WebSocketResponse] = set()
        self.status = "connecting"
        self.level = MIN_LEVEL
        self.data = Data(0, 0, 0)
        self.distance_km = 0.0
        self.energy_kj = 0.0
        self.moving_s = 0.0
        self._last = time.monotonic()

    def state(self) -> dict:
        return {
            "status": self.status,
            "speed": self.data.speed_kmh,
            "power": self.data.power_w,
            "level": self.level,
            "min_level": MIN_LEVEL,
            "max_level": MAX_LEVEL,
            "distance": round(self.distance_km, 3),
            "energy": round(self.energy_kj, 1),
            "time": int(self.moving_s),
        }

    def on_data(self, d: Data) -> None:
        now = time.monotonic()
        dt = min(now - self._last, 5)
        self._last = now
        if d.speed_kmh > 0:
            self.moving_s += dt
            self.distance_km += d.speed_kmh * dt / 3600
            self.energy_kj += d.power_w * dt / 1000
        self.data = d
        self.broadcast()

    def broadcast(self) -> None:
        msg = json.dumps(self.state())
        for ws in list(self.clients):
            if not ws.closed:
                asyncio.ensure_future(ws.send_str(msg))

    async def set_level(self, level: int) -> None:
        self.level = max(MIN_LEVEL, min(MAX_LEVEL, level))
        if self.bike.connected:
            await self.bike.set_level(self.level)
        self.broadcast()

    def reset(self) -> None:
        self.distance_km = self.energy_kj = self.moving_s = 0.0
        self.broadcast()

    async def run(self) -> None:
        """Connect, re-apply the chosen level, and reconnect whenever the link drops."""
        while True:
            self.status = "connecting"
            self.broadcast()
            try:
                await self.bike.connect()
                await self.bike.set_level(self.level)
                self.status = "connected"
                self._last = time.monotonic()
                log.info("bike connected")
                self.broadcast()
                await self.bike.disconnected.wait()
                log.info("bike disconnected")
            except Exception as e:  # noqa: BLE001
                log.warning("connect failed: %s", e)
                await self.bike.disconnect()
            self.status = "disconnected"
            self.data = Data(0, 0, 0)
            self.broadcast()
            await asyncio.sleep(3)


async def ws_handler(request: web.Request) -> web.WebSocketResponse:
    session: Session = request.app["session"]
    ws = web.WebSocketResponse(heartbeat=15)
    await ws.prepare(request)
    session.clients.add(ws)
    await ws.send_str(json.dumps(session.state()))
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            cmd = json.loads(msg.data)
            if "level" in cmd:
                await session.set_level(int(cmd["level"]))
            elif "delta" in cmd:
                await session.set_level(session.level + int(cmd["delta"]))
            elif cmd.get("reset"):
                session.reset()
    finally:
        session.clients.discard(ws)
    return ws


async def index(_request: web.Request) -> web.FileResponse:
    return web.FileResponse(STATIC / "index.html")


async def start_bike(app: web.Application) -> None:
    app["bike_task"] = asyncio.create_task(app["session"].run())


async def stop_bike(app: web.Application) -> None:
    app["bike_task"].cancel()
    await app["session"].bike.disconnect()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8080)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    app = web.Application()
    app["session"] = Session()
    app.router.add_get("/", index)
    app.router.add_get("/ws", ws_handler)
    app.on_startup.append(start_bike)
    app.on_cleanup.append(stop_bike)
    web.run_app(app, port=args.port)


if __name__ == "__main__":
    main()
