import asyncio
import json
import os
import sys

import httpx

sys.path.insert(0, os.getcwd())

from iphone_cua import config as C

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8775
LIVE = os.environ.get("LIVE_URL", "http://127.0.0.1:8765")
MAIN_CONFIG = os.path.expanduser(os.environ.get("MAIN_CONFIG", str(C.ROOT / "state" / "config.json")))
_load = C.Config.load


def load():
    c = _load()
    if os.path.exists(MAIN_CONFIG):
        for k, v in json.load(open(MAIN_CONFIG)).items():
            if hasattr(c, k):
                setattr(c, k, v)
    c.daemon_host, c.daemon_port, c.require_consent, c.auto_unlock = "127.0.0.1", PORT, True, False
    c.runner_idle_s = 0
    return c


C.Config.load = classmethod(lambda cls, **_: load())

from iphone_cua import daemon as D

live = {"ok": False, "done": False}


async def end_once(via=None):
    live["done"] = True
    D.awake(False)
    async with D.act_lock:
        await D.phone.close()


async def no_launch():
    if await D.phone.runner_alive():
        return {"runner": "already-up"}
    raise RuntimeError("runner is not up; the live daemon owns its launch")


async def no_stop(kill=True):
    return None


def consent_active():
    return live["ok"] and not live["done"]


D._end_session = end_once
D.consent_active = consent_active
D.phone.start_runner = no_launch
D.phone.stop_runner = no_stop


async def follow_live():
    async with httpx.AsyncClient(timeout=5, headers=C.agent_headers()) as c:
        while True:
            try:
                s = (await c.get(f"{LIVE}/status")).json()
                ok = bool(s.get("consent_active"))
                via = ((s.get("consent_log") or [{}])[-1] or {}).get("via")
            except Exception:
                ok, via = False, None
            if live["ok"] and not ok and not live["done"]:
                D.gate.log.append({"event": "live consent ended", "via": via})
                await end_once()
            live["ok"] = ok
            await asyncio.sleep(1)


@D.contextlib.asynccontextmanager
async def lifespan(app):
    task = asyncio.create_task(follow_live())
    yield
    task.cancel()
    if not live["done"]:
        await end_once()


D.app.router.lifespan_context = lifespan

if __name__ == "__main__":
    import logging
    import uvicorn
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("pymobiledevice3").setLevel(logging.WARNING)
    uvicorn.run(D.app, host="127.0.0.1", port=PORT, log_level="warning")
