"""BLE peripheral on BlueZ: advertise the bike as an FTMS indoor bike.

Implements a GATT application (org.bluez.GattManager1) and an LE advertisement
(org.bluez.LEAdvertisingManager1) over D-Bus with dbus-fast.
"""
import logging
from collections.abc import Callable

from dbus_fast import BusType, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.service import PropertyAccess, ServiceInterface, dbus_property, method

from . import ftms

log = logging.getLogger("exum.ftms")

BLUEZ = "org.bluez"
ADAPTER = "/org/bluez/hci0"
APP_PATH = "/org/exum/ftms"
ADV_PATH = "/org/exum/ftms/adv0"
LOCAL_NAME = "Exum FTMS"

GATT_SERVICE = "org.bluez.GattService1"
GATT_CHAR = "org.bluez.GattCharacteristic1"


class Service(ServiceInterface):
    def __init__(self, path: str, uuid: str):
        super().__init__(GATT_SERVICE)
        self.path, self.uuid, self.chars = path, uuid, []

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> "s":  # noqa: N802, F821
        return self.uuid

    @dbus_property(access=PropertyAccess.READ)
    def Primary(self) -> "b":  # noqa: N802, F821
        return True

    def props(self) -> dict:
        return {"UUID": Variant("s", self.uuid), "Primary": Variant("b", True)}


class Characteristic(ServiceInterface):
    def __init__(self, service: Service, index: int, uuid: str, flags: list[str], value: bytes = b"",
                 on_write: Callable[[bytes], None] | None = None,
                 on_subscribe: Callable[[bool], None] | None = None):
        super().__init__(GATT_CHAR)
        self.service = service
        self.path = f"{service.path}/char{index}"
        self.uuid, self.flags, self.value = uuid, flags, value
        self.on_write, self.on_subscribe = on_write, on_subscribe
        self.notifying = False
        service.chars.append(self)

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> "s":  # noqa: N802, F821
        return self.uuid

    @dbus_property(access=PropertyAccess.READ)
    def Service(self) -> "o":  # noqa: N802, F821
        return self.service.path

    @dbus_property(access=PropertyAccess.READ)
    def Flags(self) -> "as":  # noqa: N802, F821
        return self.flags

    @dbus_property(access=PropertyAccess.READ)
    def Value(self) -> "ay":  # noqa: N802, F821
        return self.value

    @method()
    def ReadValue(self, options: "a{sv}") -> "ay":  # noqa: N802, F821
        return self.value

    @method()
    def WriteValue(self, value: "ay", options: "a{sv}"):  # noqa: N802, F821
        if self.on_write:
            self.on_write(bytes(value))

    @method()
    def StartNotify(self):  # noqa: N802
        self.notifying = True
        if self.on_subscribe:
            self.on_subscribe(True)

    @method()
    def StopNotify(self):  # noqa: N802
        self.notifying = False
        if self.on_subscribe:
            self.on_subscribe(False)

    def send(self, value: bytes) -> None:
        """Update the value; BlueZ turns this into a notification/indication."""
        self.value = value
        if self.notifying:
            self.emit_properties_changed({"Value": value})

    def props(self) -> dict:
        return {
            "UUID": Variant("s", self.uuid),
            "Service": Variant("o", self.service.path),
            "Flags": Variant("as", self.flags),
        }


class Application(ServiceInterface):
    def __init__(self, services: list[Service]):
        super().__init__("org.freedesktop.DBus.ObjectManager")
        self.services = services

    @method()
    def GetManagedObjects(self) -> "a{oa{sa{sv}}}":  # noqa: N802, F821
        objs = {}
        for svc in self.services:
            objs[svc.path] = {GATT_SERVICE: svc.props()}
            for ch in svc.chars:
                objs[ch.path] = {GATT_CHAR: ch.props()}
        return objs


class Advertisement(ServiceInterface):
    def __init__(self):
        super().__init__("org.bluez.LEAdvertisement1")

    @dbus_property(access=PropertyAccess.READ)
    def Type(self) -> "s":  # noqa: N802, F821
        return "peripheral"

    @dbus_property(access=PropertyAccess.READ)
    def ServiceUUIDs(self) -> "as":  # noqa: N802, F821
        return [ftms.SERVICE]

    @dbus_property(access=PropertyAccess.READ)
    def ServiceData(self) -> "a{sv}":  # noqa: N802, F821
        return {ftms.SERVICE: Variant("ay", ftms.ADV_SERVICE_DATA)}

    @dbus_property(access=PropertyAccess.READ)
    def LocalName(self) -> "s":  # noqa: N802, F821
        return LOCAL_NAME

    @dbus_property(access=PropertyAccess.READ)
    def Discoverable(self) -> "b":  # noqa: N802, F821
        return True

    @method()
    def Release(self):  # noqa: N802
        log.info("advertisement released by BlueZ")


class FtmsPeripheral:
    """FTMS indoor bike. `on_command(Command) -> result code` handles control point writes."""

    def __init__(self, on_command: Callable[[ftms.Command], int], on_app: Callable[[bool], None]):
        self.on_command = on_command
        self.on_app = on_app
        self.bus: MessageBus | None = None
        svc = Service(f"{APP_PATH}/service0", ftms.SERVICE)
        chars = {}
        for i, (uuid, flags, value) in enumerate(ftms.CHARACTERISTICS):
            chars[uuid] = Characteristic(svc, i, uuid, list(flags), value)
        self.bike_data = chars[ftms.INDOOR_BIKE_DATA]
        self.bike_data.on_subscribe = on_app
        self.control_point = chars[ftms.CONTROL_POINT]
        self.control_point.on_write = self._on_control
        self.status = chars[ftms.STATUS]
        self.service = svc
        self.app = Application([svc])
        self.adv = Advertisement()

    async def start(self) -> None:
        self.bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        self.bus.export(APP_PATH, self.app)
        self.bus.export(self.service.path, self.service)
        for ch in self.service.chars:
            self.bus.export(ch.path, ch)
        self.bus.export(ADV_PATH, self.adv)

        intro = await self.bus.introspect(BLUEZ, ADAPTER)
        adapter = self.bus.get_proxy_object(BLUEZ, ADAPTER, intro)
        await adapter.get_interface("org.bluez.GattManager1").call_register_application(APP_PATH, {})
        await adapter.get_interface("org.bluez.LEAdvertisingManager1").call_register_advertisement(ADV_PATH, {})
        log.info("advertising as %r", LOCAL_NAME)

    async def stop(self) -> None:
        if self.bus:
            self.bus.disconnect()
            self.bus = None

    def notify_bike_data(self, speed_kmh: float, power_w: int) -> None:
        self.bike_data.send(ftms.indoor_bike_data(speed_kmh, power_w))

    def notify_status(self, value: bytes) -> None:
        self.status.send(value)

    def _on_control(self, data: bytes) -> None:
        cmd, response = ftms.handle_control(data, self.on_command)
        if cmd is None:
            log.warning("bad control point write %s", data.hex(" "))
        else:
            log.info("control point %s -> %s", data.hex(" "), cmd)
        self.control_point.send(response)
