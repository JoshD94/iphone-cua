import asyncio
import os
import signal
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

tmp = Path(tempfile.mkdtemp())
os.environ["IPHONE_CUA_TEST"] = "1"
os.environ["IPHONE_CUA_HOME"] = str(tmp)

import httpx
import uvicorn

from iphone_cua import daemon
from iphone_cua import gate as gmod
from lab import clock

gmod.STATE = tmp
gmod.APNS_FILE = tmp / "apns.json"

results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("PASS" if cond else "FAIL"), name, detail)


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_idle_server():
    cfg = uvicorn.Config(daemon.app, host="127.0.0.1", port=free_port(), log_level="warning", date_header=False)
    srv = daemon.IdleServer(cfg)
    loop_task = asyncio.create_task(srv.main_loop())
    await asyncio.sleep(0.02)
    t0 = time.monotonic()
    srv.handle_exit(signal.SIGTERM, None)
    await asyncio.wait_for(loop_task, 0.5)
    dt_ms = (time.monotonic() - t0) * 1000
    check("IdleServer main_loop wakes on handle_exit in <100ms", dt_ms < 100.0, f"{dt_ms:.1f}ms")

    srv2 = daemon.IdleServer(cfg)
    loop_task2 = asyncio.create_task(srv2.main_loop())
    await asyncio.sleep(0.02)
    t0 = time.monotonic()

    def flip():
        srv2.should_exit = True

    th = threading.Thread(target=flip)
    th.start()
    th.join()
    await asyncio.wait_for(loop_task2, 0.5)
    dt_ms2 = (time.monotonic() - t0) * 1000
    check("IdleServer main_loop wakes on cross-thread should_exit in <100ms", dt_ms2 < 100.0, f"{dt_ms2:.1f}ms")

    port = free_port()
    daemon.AGENT_TOKEN = None
    daemon.cfg.daemon_host = "127.0.0.1"
    daemon.cfg.daemon_port = port
    srv3 = daemon.IdleServer(uvicorn.Config(daemon.app, host="127.0.0.1", port=port, log_level="warning", date_header=False))
    serve_task = asyncio.create_task(srv3.serve())
    for _ in range(50):
        if srv3.started:
            break
        await asyncio.sleep(0.01)
    async with httpx.AsyncClient() as client:
        r = await client.get(f"http://127.0.0.1:{port}/status")
    check("IdleServer serves /status without Date header", r.status_code == 200 and "date" not in r.headers, f"status={r.status_code}")
    t0 = time.monotonic()
    srv3.should_exit = True
    await asyncio.wait_for(serve_task, 1.0)
    dt_ms3 = (time.monotonic() - t0) * 1000
    check("IdleServer full serve() shuts down cleanly", dt_ms3 < 300.0, f"{dt_ms3:.1f}ms")


async def test_expiry_watch():
    ended = []
    started = []
    power_state = {"on": True}

    async def on_end():
        ended.append(time.monotonic())

    async def on_start():
        started.append(time.monotonic())

    async def power():
        return power_state["on"]

    g = gmod.Gate(on_end=on_end, power=power, on_start=on_start)
    g.path = tmp / "gate-idle.json"
    daemon.gate = g

    ticks = []
    orig_tick = g.tick

    async def counted_tick():
        ticks.append(time.monotonic())
        return await orig_tick()

    g.tick = counted_tick

    watch_task = asyncio.create_task(daemon.expiry_watch())
    try:
        await asyncio.sleep(0.25)
        check("expiry_watch does not poll when idle", len(ticks) == 1 and g.next_deadline() is None, f"ticks={len(ticks)}")

        req, _ = await g.request("test", "expire-me", 5)
        req["exp"] = time.time() + 0.12
        g._notify()
        t_set = time.monotonic()
        await asyncio.sleep(0.25)
        check("expiry_watch expires pending request on deadline",
              g.requests[req["id"]]["status"] == "expired" and g.next_deadline() is None,
              f"status={g.requests[req['id']]['status']} ticks={len(ticks)}")
        ticks_after_expire = len(ticks)
        await asyncio.sleep(0.2)
        check("expiry_watch returns to zero polling after expiry", len(ticks) == ticks_after_expire, f"ticks={len(ticks)}")

        req2, _ = await g.request("test", "session-end", 5)
        await g.activate(req2, time.time() + 0.12)
        t_act = time.monotonic()
        await asyncio.sleep(0.25)
        check("expiry_watch ends active session on deadline",
              g.session is None and len(ended) >= 1 and (ended[-1] - t_act) < 0.25,
              f"ended_dt={(ended[-1] - t_act) * 1000:.0f}ms" if ended else "not ended")

        req3, _ = await g.request("test", "sched", 5)
        now = time.time()
        await g.decide(req3["id"], "later", start=now + 0.12)
        g.requests[req3["id"]]["end"] = now + 0.28
        g._notify()
        await asyncio.sleep(0.20)
        started_ok = g.active() and g.session is not None and g.session["rid"] == req3["id"]
        await asyncio.sleep(0.20)
        ended_ok = g.session is None
        check("expiry_watch starts and stops scheduled session on deadline", started_ok and ended_ok,
              f"started={started_ok} ended={ended_ok}")

        req4, _ = await g.request("test", "active-vs-sched", 5)
        await g.activate(req4, time.time() + 60)
        req5, _ = await g.request("test", "later-overlap", 5)
        now = time.time()
        g.requests[req5["id"]].update(status="scheduled", start=now - 5, end=now + 120)
        dl = g.next_deadline()
        check("next_deadline ignores past scheduled start while session active",
              dl is not None and dl > now + 50, f"delta={dl - now if dl else None}")
        await g.stop("done")
        dl2 = g.next_deadline()
        check("next_deadline picks up scheduled start once session stops",
              dl2 is not None and dl2 <= now, f"delta={dl2 - now if dl2 else None}")
        g.requests[req5["id"]]["status"] = "cancelled"
        g._notify()
        await asyncio.sleep(0.05)

        g.set_rule("chg", {"days": "every day", "charging": True})
        req6, _ = await g.request("chg", "plugged", 5)
        power_state["on"] = False
        g.power_checked = time.time() - 29.88
        g._notify()
        await asyncio.sleep(0.25)
        check("expiry_watch triggers charging-rule unplug check on deadline",
              g.session is None and time.monotonic() - t_set > 0, f"session={g.session}")
    finally:
        watch_task.cancel()
        try:
            await watch_task
        except asyncio.CancelledError:
            pass


async def test_idle_wakeups():
    srv = daemon.IdleServer(daemon.server_config("127.0.0.1", free_port()))
    task = asyncio.create_task(srv.serve())
    while not srv.started:
        await asyncio.sleep(0.01)
    with clock.idle():
        before = clock.wakeups
        await asyncio.sleep(60)
        woke = clock.wakeups - before
    srv.should_exit = True
    await asyncio.wait_for(task, 2)
    check("the whole idle daemon wakes at most 3 times a minute", woke <= 3, f"{woke} wakeups in 60 s")


def test_sigterm():
    port = free_port()
    caught, sent, done = [], [], threading.Event()

    def stop_it():
        while not sent:
            try:
                assert httpx.get(f"http://127.0.0.1:{port}/status", timeout=1).status_code == 200
                sent.append(time.monotonic())
            except httpx.TransportError:
                time.sleep(0.01)
        os.kill(os.getpid(), signal.SIGTERM)
        if not done.wait(5):
            print("FAIL the daemon still runs 5 s after SIGTERM", flush=True)
            os._exit(1)

    daemon.gate = gmod.Gate()
    signal.signal(signal.SIGTERM, lambda *_: caught.append("SIGTERM"))
    th = threading.Thread(target=stop_it, daemon=True)
    th.start()
    daemon.IdleServer(daemon.server_config("127.0.0.1", port)).run()
    done.set()
    th.join()
    ms = (time.monotonic() - sent[0]) * 1000
    check("a real SIGTERM ends the daemon at once", caught == ["SIGTERM"] and ms < 1000, f"{ms:.0f}ms")


async def loop_tests():
    await test_idle_server()
    await test_expiry_watch()
    await test_idle_wakeups()


def main():
    clock.run(loop_tests())
    test_sigterm()
    failed = [n for n, ok in results if not ok]
    print(f"idle tests: {len(results) - len(failed)}/{len(results)} passed")
    sys.exit(1 if failed else 0)


main()
