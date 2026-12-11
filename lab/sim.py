import asyncio
import json
import os
import sys

import httpx

sys.path.insert(0, os.getcwd())

from iphone_cua import config as C

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8766
WDA_PORT = int(os.environ.get("SIM_WDA_PORT", "8101"))
_load = C.Config.load


def load():
    c = _load()
    c.wda_hosts, c.wda_port, c.wda_bind_ip = ["127.0.0.1"], WDA_PORT, ""
    c.daemon_host, c.daemon_port, c.require_consent, c.auto_unlock = "127.0.0.1", PORT, False, False
    c.transport, c.udid = "sim", "simulator"
    if hasattr(c, "tap_via"):
        c.tap_via = os.environ.get("SIM_TAP_VIA", "hid")
    for k, v in json.loads(os.environ.get("SIM_CONFIG") or "{}").items():
        setattr(c, k, v)
    return c


C.Config.load = classmethod(lambda cls, **_: load())

from iphone_cua import daemon as D
from iphone_cua import phone as P


class NoDevice(RuntimeError):
    pass


async def connect(self):
    raise NoDevice("simulator: no CoreDevice tunnel")


FIRE = httpx.AsyncClient(timeout=10)


async def fire(body):
    await FIRE.post(f"http://127.0.0.1:{WDA_PORT}/cua", json={"do": "fire", **body})


async def tap(self, x, y):
    W, H = self.size
    await fire({"x": x * W, "y": y * H})
    await asyncio.sleep(0.05)


async def drag(self, a, b, e, f, duration, hold, steps=16):
    W, H = self.size
    await fire({"x": a * W, "y": b * H, "x2": e * W, "y2": f * H, "dur": duration, "hold": hold})


async def button(self, name):
    if name.lower() == "home":
        await self.wda.home()


async def hid_keys(self, text, hold=0.03, gap=0.02):
    await self.wda.keys(text)


async def launch_app(self, bundle):
    await self.wda.activate(bundle)


async def screenshot(self):
    return await self.wda.screenshot_png()


async def false(self, *a, **k):
    return False


async def nothing(self, *a, **k):
    return None


async def active_on(self):
    return "activeOn"


async def hold_awake(self, secs=60):
    await asyncio.sleep(secs)


async def start_runner(self):
    if await self.runner_alive():
        return {"runner": "already-up"}
    raise NoDevice("simulator runner is not up; start it with xcodebuild test-without-building")


PATCH = {"connect": connect, "tap": tap, "_drag": drag, "button": button, "hid_keys": hid_keys, "launch_app": launch_app,
         "screenshot": screenshot, "is_locked": false, "_is_locked": false, "charging": false, "backlight": active_on,
         "hold_awake": hold_awake, "start_runner": start_runner, "close": nothing, "close_hid": nothing,
         "disconnect": nothing, "kill_runner_procs": nothing, "unlock": nothing}
for name, fn in PATCH.items():
    if hasattr(P.Phone, name):
        setattr(P.Phone, name, fn)
P.Phone.hid_idle = lambda self: False


async def tap_then_watch(body, move):
    await move
    return await D.cua(body)


if hasattr(D, "alongside"):
    D.alongside = tap_then_watch

if __name__ == "__main__":
    import logging
    import uvicorn
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    uvicorn.run(D.app, host="127.0.0.1", port=PORT, log_level="warning")
