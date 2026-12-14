"""Show live data from the bike and control resistance from the keyboard.

Usage:  uv run tools/live.py [--raw] [--level N] [--secs N]
While running, type a level number, '+' or '-' and press Enter. Ctrl+C quits.
"""
import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from exum.bike import Bike  # noqa: E402


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", action="store_true", help="also print raw frames")
    ap.add_argument("--level", type=int, help="set this level after connecting")
    ap.add_argument("--secs", type=float, help="quit after N seconds")
    args = ap.parse_args()

    bike = Bike(
        on_data=lambda d: print(f"speed {d.speed_kmh:5.1f} km/h   power {d.power_w:4} W   level {bike.level or '?'}"
                                + (f"   unknown {d.unknown}" if d.unknown else ""), flush=True),
        on_frame=(lambda f: print("   raw", f.hex(" "), flush=True)) if args.raw else None,
    )
    print("connecting ...", flush=True)
    await bike.connect()
    print("connected. type a level, + or -, then Enter", flush=True)
    if args.level:
        await bike.set_level(args.level)

    loop = asyncio.get_running_loop()
    lines: asyncio.Queue[str] = asyncio.Queue()
    if sys.stdin.isatty():
        loop.add_reader(sys.stdin, lambda: lines.put_nowait(sys.stdin.readline().strip()))

    async def commands() -> None:
        while True:
            cmd = await lines.get()
            cur = bike.level or 1
            new = cur + 1 if cmd == "+" else cur - 1 if cmd == "-" else int(cmd) if cmd.isdigit() else None
            if new is None:
                print("?  type a number, + or -", flush=True)
                continue
            new = max(1, new)
            await bike.set_level(new)
            print(f">>> level {new}", flush=True)

    try:
        if args.secs:
            await asyncio.wait_for(commands(), args.secs)
        else:
            await commands()
    except (asyncio.TimeoutError, asyncio.CancelledError):
        pass
    finally:
        await bike.disconnect()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
