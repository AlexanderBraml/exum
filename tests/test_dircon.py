import asyncio

import pytest

from exum import dircon, ftms
from exum.dircon import Decoder, Gatt, Packet, encode, uuid_bytes


def test_header_layout():
    raw = encode(Packet(dircon.MSG_READ, 7, 0, b"\xaa" * 300))
    assert raw[:6] == bytes([1, 0x03, 7, 0, 0x01, 0x2C])  # length 300 big-endian
    assert len(raw) == 306


def test_uuid_bytes_canonical_order():
    b = uuid_bytes(ftms.INDOOR_BIKE_DATA)
    assert b.hex() == "00002ad200001000800000805f9b34fb"
    assert dircon.uuid_str(b) == ftms.INDOOR_BIKE_DATA


def test_decoder_reassembles_split_and_merged_frames():
    a = encode(Packet(dircon.MSG_DISCOVER_SERVICES, 1, 0))
    b = encode(Packet(dircon.MSG_READ, 2, 0, uuid_bytes(ftms.FEATURE)))
    stream = a + b
    d = Decoder()
    got = []
    for i in range(0, len(stream), 5):  # odd chunk size splits headers and bodies
        got += d.feed(stream[i:i + 5])
    assert got == [Packet(1, 1, 0, b""), Packet(3, 2, 0, uuid_bytes(ftms.FEATURE))]
    assert not d.buf


def handle(gatt, msg_id, body=b"", seq=9, subs=None):
    subs = subs if subs is not None else {}
    return gatt.handle(Packet(msg_id, seq, 0, body), lambda u, on: subs.__setitem__(u, on))


def test_discover_services_and_characteristics():
    g = Gatt(lambda u, d: None)
    r = handle(g, dircon.MSG_DISCOVER_SERVICES)
    assert (r.msg_id, r.seq, r.code, r.body) == (1, 9, 0, uuid_bytes(ftms.SERVICE))

    r = handle(g, dircon.MSG_DISCOVER_CHARACTERISTICS, uuid_bytes(ftms.SERVICE))
    assert r.body[:16] == uuid_bytes(ftms.SERVICE)
    entries = [r.body[i:i + 17] for i in range(16, len(r.body), 17)]
    props = {dircon.uuid_str(e[:16]): e[16] for e in entries}
    assert props[ftms.FEATURE] == dircon.PROP_READ
    assert props[ftms.INDOOR_BIKE_DATA] == dircon.PROP_NOTIFY
    assert props[ftms.CONTROL_POINT] == dircon.PROP_WRITE | dircon.PROP_INDICATE
    assert len(entries) == len(ftms.CHARACTERISTICS)

    r = handle(g, dircon.MSG_DISCOVER_CHARACTERISTICS, uuid_bytes(ftms.uuid16(0x180D)))
    assert (r.code, r.body) == (dircon.RESP_SERVICE_NOT_FOUND, b"")


def test_read_write_subscribe_and_errors():
    writes = []
    g = Gatt(lambda u, d: writes.append((u, d)))
    r = handle(g, dircon.MSG_READ, uuid_bytes(ftms.FEATURE))
    assert r.body == uuid_bytes(ftms.FEATURE) + ftms.FEATURES

    r = handle(g, dircon.MSG_WRITE, uuid_bytes(ftms.CONTROL_POINT) + b"\x05\x96\x00")
    assert (r.code, r.body) == (0, uuid_bytes(ftms.CONTROL_POINT))
    assert writes == [(ftms.CONTROL_POINT, b"\x05\x96\x00")]

    subs = {}
    r = handle(g, dircon.MSG_ENABLE_NOTIFICATIONS, uuid_bytes(ftms.INDOOR_BIKE_DATA) + b"\x01", subs=subs)
    assert r.body == uuid_bytes(ftms.INDOOR_BIKE_DATA) and subs == {ftms.INDOOR_BIKE_DATA: True}

    assert handle(g, dircon.MSG_READ, uuid_bytes(ftms.CONTROL_POINT)).code == dircon.RESP_NOT_SUPPORTED
    assert handle(g, dircon.MSG_WRITE, uuid_bytes(ftms.FEATURE) + b"\x00").code == dircon.RESP_NOT_SUPPORTED
    assert handle(g, dircon.MSG_READ, uuid_bytes(ftms.uuid16(0x2A63))).code == dircon.RESP_CHAR_NOT_FOUND
    assert handle(g, 0x42).code == dircon.RESP_UNKNOWN_MESSAGE
    assert handle(g, dircon.MSG_READ, b"\x00").code == dircon.RESP_UNEXPECTED_ERROR


def test_txt_records():
    txt = dircon.txt_records("02:45:58:55:4D:01", "0", [ftms.SERVICE])
    assert txt == {"mac-address": "02:45:58:55:4D:01", "serial-number": "0",
                   "ble-service-uuids": "00001826-0000-1000-8000-00805f9b34fb"}


async def roundtrip():
    """Full TCP session: subscribe, ERG command, check response order and notifications."""
    commands, apps = [], []

    def on_command(cmd):
        commands.append(cmd)
        srv.notify_status(ftms.status_target_power(cmd.params.get("power", 0)))
        return ftms.RESULT_SUCCESS

    srv = dircon.DirconServer(on_command, apps.append, port=0, publish=False)
    await srv.start()
    reader, writer = await asyncio.open_connection("127.0.0.1", srv.port)
    dec = Decoder()

    pending = []

    async def recv(skip_bike_data=True):
        while True:
            while not pending:
                pending.extend(dec.feed(await asyncio.wait_for(reader.read(4096), 2)))
            p = pending.pop(0)
            # keepalive / on-subscribe Indoor Bike Data can arrive at any time
            if skip_bike_data and p.msg_id == dircon.MSG_NOTIFICATION and p.body[:16] == uuid_bytes(ftms.INDOOR_BIKE_DATA):
                continue
            return p

    for seq, u in enumerate((ftms.INDOOR_BIKE_DATA, ftms.CONTROL_POINT, ftms.STATUS), 1):
        writer.write(encode(Packet(dircon.MSG_ENABLE_NOTIFICATIONS, seq, 0, uuid_bytes(u) + b"\x01")))
        assert (await recv()).seq == seq
    assert apps == [True]

    writer.write(encode(Packet(dircon.MSG_WRITE, 4, 0, uuid_bytes(ftms.CONTROL_POINT) + b"\x05\xc8\x00")))
    resp, n1, n2 = await recv(), await recv(), await recv()
    assert (resp.msg_id, resp.seq) == (dircon.MSG_WRITE, 4)  # answer first
    notes = {dircon.uuid_str(n.body[:16]): n.body[16:] for n in (n1, n2)}
    assert all(n.msg_id == dircon.MSG_NOTIFICATION and n.seq == 0 for n in (n1, n2))
    assert notes[ftms.CONTROL_POINT] == ftms.control_response(ftms.OP_TARGET_POWER, ftms.RESULT_SUCCESS)
    assert notes[ftms.STATUS] == ftms.status_target_power(200)
    assert commands[0].params == {"power": 200}

    srv.notify_bike_data(30.0, 250)
    n = await recv(skip_bike_data=False)
    while n.body[16:] != ftms.indoor_bike_data(30.0, 250):
        n = await recv(skip_bike_data=False)
    assert n.body == uuid_bytes(ftms.INDOOR_BIKE_DATA) + ftms.indoor_bike_data(30.0, 250)

    writer.close()
    await asyncio.sleep(0.05)
    assert apps == [True, False]
    await srv.stop()


def test_tcp_roundtrip():
    asyncio.run(roundtrip())


@pytest.mark.parametrize("data", [b"\x05\xc8", b""])
def test_handle_control_bad_write(data):
    cmd, resp = ftms.handle_control(data, lambda c: pytest.fail("must not run"))
    assert cmd is None and resp[0] == ftms.OP_RESPONSE and resp[2] == ftms.RESULT_INVALID_PARAMETER


async def control_reply_without_subscription():
    srv = dircon.DirconServer(lambda c: ftms.RESULT_SUCCESS, lambda c: None, port=0, publish=False)
    await srv.start()
    reader, writer = await asyncio.open_connection("127.0.0.1", srv.port)
    writer.write(encode(Packet(dircon.MSG_WRITE, 1, 0, uuid_bytes(ftms.CONTROL_POINT) + b"\x00")))
    dec, got = Decoder(), []
    while len(got) < 2:
        got += [p for p in dec.feed(await asyncio.wait_for(reader.read(4096), 2))
                if p.body[:16] != uuid_bytes(ftms.INDOOR_BIKE_DATA)]
    assert got[0].msg_id == dircon.MSG_WRITE
    assert got[1].body == uuid_bytes(ftms.CONTROL_POINT) + ftms.control_response(0, ftms.RESULT_SUCCESS)
    writer.close()
    await srv.stop()


def test_control_reply_reaches_writer_without_subscription():
    asyncio.run(control_reply_without_subscription())


async def keepalive_and_initial_value():
    """MyWhoosh drops a trainer after 5 s without data: data must flow without the bike."""
    srv = dircon.DirconServer(lambda c: ftms.RESULT_SUCCESS, lambda c: None, port=0, publish=False)
    await srv.start()
    reader, writer = await asyncio.open_connection("127.0.0.1", srv.port)
    writer.write(encode(Packet(dircon.MSG_ENABLE_NOTIFICATIONS, 1, 0, uuid_bytes(ftms.INDOOR_BIKE_DATA) + b"\x01")))
    dec, got = Decoder(), []
    start = asyncio.get_running_loop().time()
    while len(got) < 4:
        got += dec.feed(await asyncio.wait_for(reader.read(4096), 2))
    elapsed = asyncio.get_running_loop().time() - start
    assert got[0].msg_id == dircon.MSG_ENABLE_NOTIFICATIONS  # answer first
    assert got[1].body == uuid_bytes(ftms.INDOOR_BIKE_DATA) + ftms.indoor_bike_data(0, 0)  # then the current value
    assert all(p.msg_id == dircon.MSG_NOTIFICATION for p in got[1:])
    assert elapsed < 3 * dircon.KEEPALIVE_S
    writer.close()
    await srv.stop()


def test_keepalive_and_initial_value():
    asyncio.run(keepalive_and_initial_value())


async def sim_bike_follows_level():
    from exum.control import power_at
    from exum.sim import SimBike
    got = []
    bike = SimBike(got.append, speed_kmh=30)
    await bike.connect()
    await bike.set_level(10)
    while not got:
        await asyncio.sleep(0.1)
    await bike.disconnect()
    assert abs(got[0].power_w - power_at(10, got[0].speed_kmh)) <= 1


def test_sim_bike_follows_level():
    asyncio.run(sim_bike_follows_level())


def test_default_serial_is_a_nonzero_number():
    # MyWhoosh uses it as the sensor identifier and drops sensors with identifier 0
    assert int(dircon.DEFAULT_SERIAL) > 0


async def stale_data_falls_to_zero(monkeypatch_stale):
    srv = dircon.DirconServer(lambda c: ftms.RESULT_SUCCESS, lambda c: None, port=0, publish=False)
    await srv.start()
    reader, writer = await asyncio.open_connection("127.0.0.1", srv.port)
    writer.write(encode(Packet(dircon.MSG_ENABLE_NOTIFICATIONS, 1, 0, uuid_bytes(ftms.INDOOR_BIKE_DATA) + b"\x01")))
    srv.notify_bike_data(30.0, 200)
    dec, values = Decoder(), []
    while ftms.indoor_bike_data(0, 0) not in values[1:]:
        for p in dec.feed(await asyncio.wait_for(reader.read(4096), 3)):
            if p.msg_id == dircon.MSG_NOTIFICATION:
                values.append(p.body[16:])
    assert ftms.indoor_bike_data(30.0, 200) in values  # sent while fresh
    writer.close()
    await srv.stop()


def test_stale_bike_data_falls_to_zero(monkeypatch):
    monkeypatch.setattr(dircon, "STALE_S", 1.2)
    asyncio.run(stale_data_falls_to_zero(None))
