"""Web server + FTMS bridge: keeps the bike connected, advertises it as a smart trainer
for MyWhoosh/Zwift, and serves a control page for phone/browser.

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

from . import ftms
from .bike import Bike
from .control import Controller
from .dircon import DirconServer
from .ftms import MAX_LEVEL, MIN_LEVEL
from .peripheral import FtmsPeripheral
from .protocol import Data
from .sim import SimBike

log = logging.getLogger("exum")
STATIC = Path(__file__).parent / "static"


class Session:
    """Bike connection plus ride totals, shared by all browser clients."""

    def __init__(self, transports: tuple[str, ...] = ("ble", "dircon"), dircon_name: str | None = None,
                 simulate: bool = False) -> None:
        self.bike = SimBike(on_data=self.on_data) if simulate else Bike(on_data=self.on_data)
        self.clients: set[web.WebSocketResponse] = set()
        self.status = "connecting"
        self.level = MIN_LEVEL
        self.data = Data(0, 0, 0)
        self.distance_km = 0.0
        self.energy_kj = 0.0
        self.moving_s = 0.0
        self._last = time.monotonic()
        self.control = Controller()
        self.app_connected = False
        self._apps: set[str] = set()  # transports with a subscribed training app
        # Every transport offers the same FTMS table: start/stop, notify_bike_data, notify_status.
        self.transports = {}
        if "ble" in transports:
            self.transports["ble"] = FtmsPeripheral(on_command=self.on_command,
                                                    on_app=lambda c: self.on_app("ble", c))
        if "dircon" in transports:
            kw = {"name": dircon_name} if dircon_name else {}
            self.transports["dircon"] = DirconServer(on_command=self.on_command,
                                                     on_app=lambda c: self.on_app("dircon", c), **kw)

    def notify_status(self, value: bytes) -> None:
        for t in self.transports.values():
            t.notify_status(value)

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
            "mode": self.control.mode,
            "target_power": self.control.target_power,
            "grade": self.control.grade,
            "base_level": self.control.base_level,
            "grade_gain": self.control.grade_gain,
            "app_connected": self.app_connected,
        }

    def on_data(self, d: Data) -> None:
        log.debug("bike: %.1f km/h %d W (level %d)", d.speed_kmh, d.power_w, self.level)
        now = time.monotonic()
        dt = min(now - self._last, 5)
        self._last = now
        if d.speed_kmh > 0:
            self.moving_s += dt
            self.distance_km += d.speed_kmh * dt / 3600
            self.energy_kj += d.power_w * dt / 1000
        self.data = d
        for t in self.transports.values():
            t.notify_bike_data(d.speed_kmh, d.power_w)
        new = self.control.on_data(d.speed_kmh, self.level)
        if new is not None:
            asyncio.ensure_future(self.set_level(new))
        self.broadcast()

    def on_app(self, transport: str, connected: bool) -> None:
        log.info("training app %s (%s)", "subscribed" if connected else "unsubscribed", transport)
        (self._apps.add if connected else self._apps.discard)(transport)
        self.app_connected = bool(self._apps)
        if not self.app_connected:
            self.control.manual()
        self.broadcast()

    def on_command(self, cmd: ftms.Command) -> int:
        """FTMS control point write from the training app; returns the result code."""
        c = self.control
        if cmd.opcode in (ftms.OP_REQUEST_CONTROL, ftms.OP_START):
            if cmd.opcode == ftms.OP_START:
                self.notify_status(ftms.status_started())
        elif cmd.opcode == ftms.OP_RESET:
            c.manual()
            self.notify_status(ftms.status_reset())
        elif cmd.opcode == ftms.OP_STOP:
            self.notify_status(ftms.status_stopped())
        elif cmd.opcode == ftms.OP_TARGET_POWER:
            c.set_power(cmd.params["power"])
            self.notify_status(ftms.status_target_power(c.target_power))
        elif cmd.opcode == ftms.OP_TARGET_RESISTANCE:
            asyncio.ensure_future(self.set_level(c.set_resistance(cmd.params["resistance"])))
            self.notify_status(ftms.status_target_resistance(cmd.params["resistance"]))
        elif cmd.opcode == ftms.OP_SIMULATION:
            p = cmd.params
            level = c.set_grade(p["grade"])
            if level != self.level:
                asyncio.ensure_future(self.set_level(level))
            self.notify_status(ftms.status_simulation(p["wind"], p["grade"], p["crr"], p["cw"]))
        else:
            return ftms.RESULT_NOT_SUPPORTED
        self.broadcast()
        return ftms.RESULT_SUCCESS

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
                session.control.manual()
                await session.set_level(int(cmd["level"]))
            elif "delta" in cmd:
                level = session.control.shift(int(cmd["delta"]))
                if level is None:
                    session.control.manual()
                    level = session.level + int(cmd["delta"])
                await session.set_level(level)
            elif "base_level" in cmd or "grade_gain" in cmd:
                c = session.control
                c.base_level = max(MIN_LEVEL, min(MAX_LEVEL, int(cmd.get("base_level", c.base_level))))
                c.grade_gain = max(0.0, min(5.0, float(cmd.get("grade_gain", c.grade_gain))))
                if c.mode == "sim":
                    await session.set_level(c.sim_level())
                session.broadcast()
            elif cmd.get("reset"):
                session.reset()
    finally:
        session.clients.discard(ws)
    return ws


async def index(_request: web.Request) -> web.FileResponse:
    return web.FileResponse(STATIC / "index.html")


async def start_bike(app: web.Application) -> None:
    session: Session = app["session"]
    app["bike_task"] = asyncio.create_task(session.run())
    for name, t in session.transports.items():
        try:
            await t.start()
        except Exception as e:  # noqa: BLE001
            log.error("FTMS bridge (%s) not started: %s", name, e)


async def stop_bike(app: web.Application) -> None:
    app["bike_task"].cancel()
    for t in app["session"].transports.values():
        await t.stop()
    await app["session"].bike.disconnect()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--ftms", default="ble,dircon",
                    help="comma-separated FTMS transports: ble (BlueZ peripheral on hci0), "
                         "dircon (Wahoo Direct Connect over LAN/mDNS). Default: both")
    ap.add_argument("--simulate", action="store_true",
                    help="no real bike: a simulated rider whose power follows the resistance level")
    ap.add_argument("--debug", action="store_true", help="log every DirCon packet")
    ap.add_argument("--dircon-name", help="mDNS instance name for DirCon (default: Exum FTMS)")
    args = ap.parse_args()
    transports = tuple(t.strip() for t in args.ftms.split(",") if t.strip())
    if not transports or set(transports) - {"ble", "dircon"}:
        ap.error("--ftms takes ble, dircon or ble,dircon")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    if args.debug:
        logging.getLogger("exum.dircon").setLevel(logging.DEBUG)
        log.setLevel(logging.DEBUG)
    app = web.Application()
    app["session"] = Session(transports, args.dircon_name, simulate=args.simulate)
    app.router.add_get("/", index)
    app.router.add_get("/ws", ws_handler)
    app.on_startup.append(start_bike)
    app.on_cleanup.append(stop_bike)
    web.run_app(app, port=args.port)


if __name__ == "__main__":
    main()
