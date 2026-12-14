"""Scan for BLE devices, then dump the GATT table of one of them.

Usage:
  uv run tools/scan.py               # list nearby devices
  uv run tools/scan.py <ADDRESS>     # connect and dump services/characteristics
"""
import asyncio
import sys

from bleak import BleakClient, BleakScanner


async def scan() -> None:
    found = await BleakScanner.discover(timeout=8, return_adv=True)
    for dev, adv in sorted(found.values(), key=lambda x: -x[1].rssi):
        print(f"{dev.address}  rssi={adv.rssi:4}  name={adv.local_name or dev.name!r}")
        for uuid in adv.service_uuids:
            print(f"    adv service {uuid}")
        for cid, data in adv.manufacturer_data.items():
            print(f"    manufacturer 0x{cid:04x}: {data.hex()}")


async def dump(address: str) -> None:
    async with BleakClient(address, timeout=20) as client:
        for svc in client.services:
            print(f"[service] {svc.uuid}  {svc.description}")
            for ch in svc.characteristics:
                props = ",".join(ch.properties)
                line = f"   [char] {ch.uuid}  handle={ch.handle}  ({props})  {ch.description}"
                if "read" in ch.properties:
                    try:
                        val = await client.read_gatt_char(ch)
                        line += f"\n          value={val.hex()}  {val!r}"
                    except Exception as e:  # noqa: BLE001
                        line += f"\n          read failed: {e}"
                print(line)


if __name__ == "__main__":
    asyncio.run(dump(sys.argv[1]) if len(sys.argv) > 1 else scan())
