"""Subscribe to every notify/indicate characteristic of the bike and log raw bytes.

Usage:
  uv run tools/sniff.py [--secs N] [--write CHAR_UUID HEX ...] [--every S]

--write sends HEX to CHAR_UUID after subscribing (repeat --write for several);
with --every the writes are repeated every S seconds (for poll-based protocols).
"""
import argparse
import asyncio
import time

from bleak import BleakClient

ADDRESS = "18:7A:93:C5:9F:A7"  # TC174 (Finnlo Exum XTR BT console)
T0 = time.monotonic()


def ts() -> str:
    return f"{time.monotonic() - T0:8.3f}"


def short(uuid: str) -> str:
    return uuid[4:8] if uuid.endswith("-0000-1000-8000-00805f9b34fb") else uuid[:13]


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--secs", type=float, default=20)
    ap.add_argument("--write", nargs=2, action="append", metavar=("CHAR", "HEX"), default=[])
    ap.add_argument("--every", type=float, default=0)
    args = ap.parse_args()

    async with BleakClient(ADDRESS, timeout=20) as client:
        for svc in client.services:
            for ch in svc.characteristics:
                if {"notify", "indicate"} & set(ch.properties):
                    name = short(ch.uuid)
                    try:
                        await client.start_notify(
                            ch, lambda _c, data, n=name: print(f"{ts()} <- {n:13} {data.hex(' ')}", flush=True)
                        )
                        print(f"{ts()}    subscribed {ch.uuid}", flush=True)
                    except Exception as e:  # noqa: BLE001
                        print(f"{ts()}    skip {ch.uuid}: {e}", flush=True)

        async def send_all() -> None:
            for char, hexstr in args.write:
                data = bytes.fromhex(hexstr)
                await client.write_gatt_char(char, data, response=False)
                print(f"{ts()} -> {short(char):13} {data.hex(' ')}", flush=True)

        end = time.monotonic() + args.secs
        while time.monotonic() < end:
            if args.write:
                await send_all()
                if not args.every:
                    args.write = []
            await asyncio.sleep(args.every or 0.5)


if __name__ == "__main__":
    asyncio.run(main())
