"""Wahoo Direct Connect (DirCon): the FTMS GATT table over TCP, announced over mDNS.

Apps that support "Direct Connect" / network trainers (MyWhoosh, Zwift, ...)
browse `_wahoo-fitness-tnp._tcp`, connect to the TCP port and run a tiny
GATT-like request/response protocol. Wire format, as implemented by
qdomyos-zwift (src/devices/dircon/dirconpacket.*):

    header  version(1)=1  message id(1)  sequence(1)  response code(1)  length(2, big-endian)
    body    `length` bytes; UUIDs are 16 bytes in canonical (big-endian) order

    0x01 discover services        req: -                 resp: uuid*
    0x02 discover characteristics req: service uuid      resp: service uuid + (char uuid + props)*
    0x03 read characteristic      req: char uuid         resp: char uuid + value
    0x04 write characteristic     req: char uuid + value resp: char uuid
    0x05 enable notifications     req: char uuid + 0|1   resp: char uuid
    0x06 notification (unsolicited, sequence 0)          char uuid + value

Responses echo the request's sequence number. Error responses carry no body.
"""
import asyncio
import logging
import struct
import time
import uuid as uuidlib
from collections.abc import Callable
from dataclasses import dataclass

from dbus_fast import BusType
from dbus_fast.aio import MessageBus

from . import ftms

log = logging.getLogger("exum.dircon")

VERSION = 1
HEADER = struct.Struct(">BBBBH")

MSG_DISCOVER_SERVICES = 0x01
MSG_DISCOVER_CHARACTERISTICS = 0x02
MSG_READ = 0x03
MSG_WRITE = 0x04
MSG_ENABLE_NOTIFICATIONS = 0x05
MSG_NOTIFICATION = 0x06
MSG_UNKNOWN_07 = 0x07  # sent by some clients; answered with an empty success

RESP_SUCCESS = 0x00
RESP_UNKNOWN_MESSAGE = 0x01
RESP_UNEXPECTED_ERROR = 0x02
RESP_SERVICE_NOT_FOUND = 0x03
RESP_CHAR_NOT_FOUND = 0x04
RESP_NOT_SUPPORTED = 0x05
RESP_WRITE_FAILED = 0x06

PROP_READ, PROP_WRITE, PROP_NOTIFY, PROP_INDICATE = 0x01, 0x02, 0x04, 0x08
PROPS = {"read": PROP_READ, "write": PROP_WRITE, "notify": PROP_NOTIFY, "indicate": PROP_INDICATE}

SERVICE_TYPE = "_wahoo-fitness-tnp._tcp"
DEFAULT_PORT = 36866
DEFAULT_NAME = "Exum FTMS"
DEFAULT_MAC = "02:45:58:55:4D:01"  # locally administered; the app only uses it as an id
# MyWhoosh's shim turns serial-number into the sensor identifier (UInt64), and the game
# ignores a sensor whose identifier is 0 (WahooProgram.IsSensorValid): it then never lists
# it as connected and never sends it grade or ERG targets. So: a non-zero number.
DEFAULT_SERIAL = str(0x554D01)  # the last three bytes of DEFAULT_MAC
# MyWhoosh's DirCon client sets a 5 s receive timeout and, when it fires, gives up on the
# trainer without closing the socket (WindowsConnectivity.dll, DirconSensor.HandleIOException).
# A real trainer streams continuously, so Indoor Bike Data is repeated at least this often.
KEEPALIVE_S = 1.0
# Repeating stale numbers would keep a stopped rider moving in the game: once the bike has
# been silent this long, the keepalive reports zero speed and power instead.
STALE_S = 2.5


def uuid_bytes(u: str) -> bytes:
    return uuidlib.UUID(u).bytes


def uuid_str(b: bytes) -> str:
    return str(uuidlib.UUID(bytes=bytes(b)))


@dataclass
class Packet:
    msg_id: int
    seq: int
    code: int
    body: bytes = b""


def encode(p: Packet) -> bytes:
    return HEADER.pack(VERSION, p.msg_id, p.seq, p.code, len(p.body)) + p.body


class Decoder:
    """Reassembles packets from a TCP byte stream."""

    def __init__(self) -> None:
        self.buf = bytearray()

    def feed(self, data: bytes) -> list[Packet]:
        self.buf += data
        out = []
        while len(self.buf) >= HEADER.size:
            _ver, msg_id, seq, code, length = HEADER.unpack_from(self.buf)
            end = HEADER.size + length
            if len(self.buf) < end:
                break
            out.append(Packet(msg_id, seq, code, bytes(self.buf[HEADER.size:end])))
            del self.buf[:end]
        return out


def fmt(p: Packet) -> str:
    """One packet for the log: id, seq, code, and the body with the UUID shortened."""
    body = p.body.hex(" ")
    if len(p.body) >= 16:
        body = uuid_str(p.body[:16])[4:8] + " | " + p.body[16:].hex(" ")
    return f"msg 0x{p.msg_id:02x} seq {p.seq} code {p.code} [{body}]"


def txt_records(mac: str, serial: str, services: list[str]) -> dict[str, str]:
    return {
        "mac-address": mac,
        "serial-number": serial,
        "ble-service-uuids": ",".join(services),
    }


class Gatt:
    """The FTMS table as DirCon sees it, plus request handling (pure, no I/O)."""

    def __init__(self, on_write: Callable[[str, bytes], None]):
        self.service = ftms.SERVICE
        self.chars = {u: [flags, value] for u, flags, value in ftms.CHARACTERISTICS}
        self.on_write = on_write

    def handle(self, p: Packet, subscribe: Callable[[str, bool], None]) -> Packet:
        """Answer one request. Never raises for client mistakes."""

        def reply(code: int = RESP_SUCCESS, body: bytes = b"") -> Packet:
            return Packet(p.msg_id, p.seq, code, body if code == RESP_SUCCESS else b"")

        body = p.body
        if p.msg_id == MSG_DISCOVER_SERVICES:
            return reply(body=uuid_bytes(self.service))
        if p.msg_id == MSG_UNKNOWN_07:
            return reply()
        if p.msg_id not in (MSG_DISCOVER_CHARACTERISTICS, MSG_READ, MSG_WRITE, MSG_ENABLE_NOTIFICATIONS):
            return reply(RESP_UNKNOWN_MESSAGE)
        if len(body) < 16:
            return reply(RESP_UNEXPECTED_ERROR)
        u = uuid_str(body[:16])

        if p.msg_id == MSG_DISCOVER_CHARACTERISTICS:
            if u != self.service:
                return reply(RESP_SERVICE_NOT_FOUND)
            out = bytearray(body[:16])
            for cu, (flags, _v) in self.chars.items():
                out += uuid_bytes(cu) + bytes([sum(PROPS[f] for f in flags)])
            return reply(body=bytes(out))

        ch = self.chars.get(u)
        if ch is None:
            return reply(RESP_CHAR_NOT_FOUND)
        flags, value = ch
        if p.msg_id == MSG_READ:
            if "read" not in flags:
                return reply(RESP_NOT_SUPPORTED)
            return reply(body=body[:16] + value)
        if p.msg_id == MSG_WRITE:
            if "write" not in flags:
                return reply(RESP_NOT_SUPPORTED)
            try:
                self.on_write(u, body[16:])
            except Exception:  # noqa: BLE001
                log.exception("write to %s failed", u)
                return reply(RESP_WRITE_FAILED)
            return reply(body=body[:16])
        # MSG_ENABLE_NOTIFICATIONS
        if not ({"notify", "indicate"} & set(flags)):
            return reply(RESP_NOT_SUPPORTED)
        subscribe(u, bool(body[16]) if len(body) > 16 else True)
        return reply(body=body[:16])


class Client:
    def __init__(self, writer: asyncio.StreamWriter):
        self.writer = writer
        self.subs: set[str] = set()
        self.peer = writer.get_extra_info("peername")

    def send(self, p: Packet) -> None:
        if not self.writer.is_closing():
            self.writer.write(encode(p))


class AvahiPublisher:
    """Publish one service through avahi-daemon over D-Bus."""

    AVAHI = "org.freedesktop.Avahi"

    def __init__(self) -> None:
        self.bus: MessageBus | None = None
        self.group = None

    async def publish(self, name: str, stype: str, port: int, txt: dict[str, str]) -> None:
        self.bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        intro = await self.bus.introspect(self.AVAHI, "/")
        server = self.bus.get_proxy_object(self.AVAHI, "/", intro).get_interface("org.freedesktop.Avahi.Server")
        path = await server.call_entry_group_new()
        intro = await self.bus.introspect(self.AVAHI, path)
        self.group = self.bus.get_proxy_object(self.AVAHI, path, intro).get_interface(
            "org.freedesktop.Avahi.EntryGroup")
        records = [f"{k}={v}".encode() for k, v in txt.items()]
        # interface -1 = all, protocol 0 = IPv4 (what the MyWhoosh helper resolves), flags 0
        await self.group.call_add_service(-1, 0, 0, name, stype, "", "", port, records)
        await self.group.call_commit()

    async def close(self) -> None:
        if self.group is not None:
            try:
                await self.group.call_free()
            except Exception:  # noqa: BLE001
                pass
            self.group = None
        if self.bus:
            self.bus.disconnect()
            self.bus = None


class DirconServer:
    """Same interface as peripheral.FtmsPeripheral: on_command/on_app in, notify_* out."""

    def __init__(self, on_command: Callable[[ftms.Command], int], on_app: Callable[[bool], None],
                 port: int = DEFAULT_PORT, name: str = DEFAULT_NAME,
                 mac: str = DEFAULT_MAC, serial: str = DEFAULT_SERIAL, publish: bool = True):
        self.on_command, self.on_app = on_command, on_app
        self.port, self.name, self.mac, self.serial = port, name, mac, serial
        self.gatt = Gatt(self._on_write)
        self.clients: set[Client] = set()
        self.server: asyncio.base_events.Server | None = None
        self.avahi = AvahiPublisher() if publish else None
        self._held: list[tuple[str, bytes]] | None = None  # notifications held back during a request
        self._writer: Client | None = None  # client whose request is being handled
        self._app = False
        self._last_bike_data = 0.0  # monotonic time Indoor Bike Data last went out
        self._last_fresh = 0.0  # monotonic time the bike last reported
        self._keepalive: asyncio.Task | None = None

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._serve, "0.0.0.0", self.port)
        self.port = self.server.sockets[0].getsockname()[1]
        log.info("DirCon listening on port %d", self.port)
        self._keepalive = asyncio.create_task(self._keep_streaming())
        if self.avahi:
            txt = txt_records(self.mac, self.serial, [self.gatt.service])
            await self.avahi.publish(self.name, SERVICE_TYPE, self.port, txt)
            log.info("published %r as %s (%s)", self.name, SERVICE_TYPE, txt)

    async def stop(self) -> None:
        if self._keepalive:
            self._keepalive.cancel()
            self._keepalive = None
        if self.avahi:
            await self.avahi.close()
        for c in list(self.clients):
            c.writer.close()
        if self.server:
            self.server.close()
            self.server = None

    def notify_bike_data(self, speed_kmh: float, power_w: int) -> None:
        self._last_fresh = time.monotonic()
        self._notify(ftms.INDOOR_BIKE_DATA, ftms.indoor_bike_data(speed_kmh, power_w))

    def notify_status(self, value: bytes) -> None:
        self._notify(ftms.STATUS, value)

    async def _keep_streaming(self) -> None:
        while True:
            await asyncio.sleep(KEEPALIVE_S / 4)
            now = time.monotonic()
            if now - self._last_bike_data >= KEEPALIVE_S:
                value = self.gatt.chars[ftms.INDOOR_BIKE_DATA][1]
                if now - self._last_fresh >= STALE_S:
                    value = ftms.indoor_bike_data(0, 0)
                self._notify(ftms.INDOOR_BIKE_DATA, value)

    def _notify(self, u: str, value: bytes) -> None:
        self.gatt.chars[u][1] = value
        if u == ftms.INDOOR_BIKE_DATA and self._held is None:
            self._last_bike_data = time.monotonic()
        if self._held is not None:
            self._held.append((u, value))
            return
        p = Packet(MSG_NOTIFICATION, 0, RESP_SUCCESS, uuid_bytes(u) + value)
        for c in self.clients:
            # The control point reply also goes to its writer: MyWhoosh writes the
            # control point without ever enabling its indications.
            if u in c.subs or (u == ftms.CONTROL_POINT and c is self._writer):
                c.send(p)

    def _on_write(self, u: str, data: bytes) -> None:
        if u != ftms.CONTROL_POINT:
            return
        cmd, response = ftms.handle_control(data, self.on_command)
        if cmd is None:
            log.warning("bad control point write %s", data.hex(" "))
        else:
            log.info("control point %s -> %s", data.hex(" "), cmd)
        self._notify(ftms.CONTROL_POINT, response)

    def _update_app(self) -> None:
        app = any(ftms.INDOOR_BIKE_DATA in c.subs for c in self.clients)
        if app != self._app:
            self._app = app
            self.on_app(app)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        client = Client(writer)
        self.clients.add(client)
        log.info("DirCon client %s connected", client.peer)
        decoder = Decoder()

        def subscribe(u: str, on: bool) -> None:
            (client.subs.add if on else client.subs.discard)(u)
            if on and u == ftms.INDOOR_BIKE_DATA:
                # Current value right after the answer, as qdomyos-zwift does; this also
                # starts the stream before the first frame from the bike.
                self._held.append((u, self.gatt.chars[u][1]))
            log.info("DirCon %s %s notifications for %s", client.peer, "enabled" if on else "disabled", u)

        try:
            while data := await reader.read(4096):
                for p in decoder.feed(data):
                    if p.msg_id == MSG_NOTIFICATION or p.code != RESP_SUCCESS:
                        continue  # not a request
                    # The answer goes out before any notification the request caused
                    # (control point indication, status), as a BLE client would see it.
                    log.debug("DirCon <- %s", fmt(p))
                    self._held, self._writer = [], client
                    try:
                        resp = self.gatt.handle(p, subscribe)
                        held, self._held = self._held, None
                        log.debug("DirCon -> %s", fmt(resp))
                        client.send(resp)
                        for u, v in held:
                            self._notify(u, v)
                    finally:
                        self._held = self._writer = None
                    self._update_app()
                await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            self.clients.discard(client)
            log.info("DirCon client %s disconnected", client.peer)
            self._update_app()
            writer.close()
