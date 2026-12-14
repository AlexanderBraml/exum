"""Extract ATT writes/notifications from an Android btsnoop_hci.log.

Usage:
  uv run tools/btsnoop.py logs/btsnoop_hci.log [--all]

By default only traffic that looks like the bike's [ ... ] frames (0x5b ... 0x5d)
is shown; --all shows every ATT write/notify/indicate.
"""
import struct
import sys

# Attribute value handles on the TC174 console (BlueZ char handle + 1).
HANDLES = {
    54: "ISSC-notify",  # 49535343-1e4d
    57: "ISSC-write",   # 49535343-8841
    60: "fff3",
    63: "fff4",
    66: "fff5",
}
ATT_OPS = {
    0x12: "write-req",
    0x52: "write-cmd",
    0x1B: "notify",
    0x1D: "indicate",
}
EPOCH_DELTA_US = 0x00DCDDB30F2F8000  # btsnoop epoch (year 0) -> unix epoch


def records(path: str):
    with open(path, "rb") as f:
        magic = f.read(8)
        if magic != b"btsnoop\0":
            sys.exit(f"{path}: not a btsnoop file")
        _version, datalink = struct.unpack(">II", f.read(8))
        if datalink not in (1001, 1002):
            sys.exit(f"unsupported datalink {datalink}")
        while hdr := f.read(24):
            _orig, incl, flags, _drops, ts = struct.unpack(">IIIIq", hdr)
            data = f.read(incl)
            if datalink == 1001:  # unencapsulated: type from flags
                data = bytes([0x01 if flags & 2 else 0x02]) + data
            yield ts, flags & 1, data


def att_packets(path: str):
    """Yield (timestamp_s, direction, opcode, handle, value) with ACL reassembly."""
    pending: dict[int, tuple[int, bytearray]] = {}
    for ts, received, pkt in records(path):
        if not pkt or pkt[0] != 0x02 or len(pkt) < 5:
            continue  # only ACL data
        hf, _acl_len = struct.unpack("<HH", pkt[1:5])
        conn, pb = hf & 0x0FFF, (hf >> 12) & 0x3
        payload = pkt[5:]
        key = conn * 2 + received
        if pb == 0x1:  # continuation fragment
            if key not in pending:
                continue
            need, buf = pending[key]
            buf += payload
        else:
            if len(payload) < 4:
                continue
            need = struct.unpack("<H", payload[:2])[0] + 4
            buf = bytearray(payload)
        if len(buf) < need:
            pending[key] = (need, buf)
            continue
        pending.pop(key, None)
        _l2len, cid = struct.unpack("<HH", buf[:4])
        att = bytes(buf[4:need])
        if cid != 0x0004 or len(att) < 3 or att[0] not in ATT_OPS:
            continue
        handle = struct.unpack("<H", att[1:3])[0]
        yield (ts - EPOCH_DELTA_US) / 1e6, "<-" if received else "->", att[0], handle, att[3:]


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    show_all = "--all" in sys.argv
    if not args:
        sys.exit(__doc__)
    t0 = None
    for ts, direction, op, handle, value in att_packets(args[0]):
        if not show_all and not (value[:1] == b"\x5b" and value[-1:] == b"\x5d"):
            continue
        t0 = t0 if t0 is not None else ts
        name = HANDLES.get(handle, f"h{handle}")
        print(f"{ts - t0:9.3f} {direction} {ATT_OPS[op]:9} {name:12} {value.hex(' ')}")


if __name__ == "__main__":
    main()
