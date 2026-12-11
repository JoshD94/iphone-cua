import asyncio
import json
import logging
import sys
import time

from iphone_cua import phone as P
from iphone_cua.config import Config

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
for n in ("httpx", "pymobiledevice3"):
    logging.getLogger(n).setLevel(logging.WARNING)


async def main(hold):
    ph = P.Phone(Config.load())
    t0 = time.time()
    print(json.dumps({"locked_before": await ph.is_locked(), "backlight_before": await ph.backlight()}), flush=True)
    try:
        r = await ph.start_runner()
        print(json.dumps({"start": r, "s": round(time.time() - t0, 2), "timings": ph.timings}), flush=True)
    except Exception as e:
        print(json.dumps({"error": f"{type(e).__name__}: {e}", "s": round(time.time() - t0, 2), "timings": ph.timings,
                          "guard": ph.guard.read()}), flush=True)
        await ph.button("lock")
        return
    end = time.time() + hold
    while time.time() < end and await ph.runner_alive():
        await asyncio.sleep(5)
    print(json.dumps({"held_s": round(time.time() - t0, 1), "alive": await ph.runner_alive()}), flush=True)


asyncio.run(main(float(sys.argv[1]) if len(sys.argv) > 1 else 0))
