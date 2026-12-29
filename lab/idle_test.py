import asyncio
import ctypes
import os
import signal
import socket
import subprocess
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


class _RUsageV4(ctypes.Structure):
    _fields_ = [
        ("ri_uuid", ctypes.c_uint8 * 16),
        ("ri_user_time", ctypes.c_uint64),
        ("ri_system_time", ctypes.c_uint64),
        ("ri_pkg_idle_wkups", ctypes.c_uint64),
        ("ri_interrupt_wkups", ctypes.c_uint64),
        ("ri_pageins", ctypes.c_uint64),
        ("ri_wired_size", ctypes.c_uint64),
        ("ri_resident_size", ctypes.c_uint64),
        ("ri_phys_footprint", ctypes.c_uint64),
        ("ri_proc_start_abstime", ctypes.c_uint64),
        ("ri_proc_exit_abstime", ctypes.c_uint64),
        ("ri_child_user_time", ctypes.c_uint64),
        ("ri_child_system_time", ctypes.c_uint64),
        ("ri_child_pkg_idle_wkups", ctypes.c_uint64),
        ("ri_child_interrupt_wkups", ctypes.c_uint64),
        ("ri_child_pageins", ctypes.c_uint64),
        ("ri_child_elapsed_abstime", ctypes.c_uint64),
        ("ri_diskio_bytesread", ctypes.c_uint64),
        ("ri_diskio_byteswritten", ctypes.c_uint64),
        ("ri_cpu_time_qos_default", ctypes.c_uint64),
        ("ri_cpu_time_qos_maintenance", ctypes.c_uint64),
        ("ri_cpu_time_qos_background", ctypes.c_uint64),
        ("ri_cpu_time_qos_utility", ctypes.c_uint64),
        ("ri_cpu_time_qos_legacy", ctypes.c_uint64),
        ("ri_cpu_time_qos_user_initiated", ctypes.c_uint64),
        ("ri_cpu_time_qos_user_interactive", ctypes.c_uint64),
        ("ri_billed_system_time", ctypes.c_uint64),
        ("ri_serviced_system_time", ctypes.c_uint64),
        ("ri_logical_writes", ctypes.c_uint64),
        ("ri_lifetime_max_phys_footprint", ctypes.c_uint64),
        ("ri_instructions", ctypes.c_uint64),
        ("ri_cycles", ctypes.c_uint64),
        ("ri_billed_energy", ctypes.c_uint64),
        ("ri_serviced_energy", ctypes.c_uint64),
        ("ri_interval_max_phys_footprint", ctypes.c_uint64),
        ("ri_runnable_time", ctypes.c_uint64),
    ]


class _Timebase(ctypes.Structure):
    _fields_ = [("numer", ctypes.c_uint32), ("denom", ctypes.c_uint32)]


def _sample_proc(pid):
    if sys.platform == "linux":
        sched = Path(f"/proc/{pid}/schedstat")
        if sched.exists():
            cpu_s = int(sched.read_text().split()[0]) / 1e9
        else:
            stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
            cpu_s = (int(stat[11]) + int(stat[12])) / os.sysconf(os.sysconf_names["SC_CLK_TCK"])
        vol = nonvol = 0
        for ln in Path(f"/proc/{pid}/status").read_text().splitlines():
            if ln.startswith("voluntary_ctxt_switches:"):
                vol = int(ln.split(":", 1)[1])
            elif ln.startswith("nonvoluntary_ctxt_switches:"):
                nonvol = int(ln.split(":", 1)[1])
        return cpu_s, vol, vol + nonvol
    lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    tb = _Timebase()
    lib.mach_timebase_info(ctypes.byref(tb))
    r = _RUsageV4()
    if lib.proc_pid_rusage(pid, 4, ctypes.byref(r)) != 0:
        raise OSError(f"proc_pid_rusage failed for pid {pid}")
    cpu_s = (r.ri_user_time + r.ri_system_time) * (tb.numer / tb.denom) / 1e9
    return cpu_s, r.ri_pkg_idle_wkups, r.ri_interrupt_wkups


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


BENCH_CHILD = """
import asyncio, os, sys, uvicorn
from iphone_cua import daemon

mode = sys.argv[1]
port = int(sys.argv[2])
daemon.AGENT_TOKEN = None
daemon.cfg.daemon_host = "127.0.0.1"
daemon.cfg.daemon_port = port

if mode == "baseline":
    async def old_expiry_watch():
        while True:
            try:
                await daemon.gate.tick()
            except Exception:
                pass
            await asyncio.sleep(2)
    daemon.expiry_watch = old_expiry_watch
    uvicorn.run(daemon.app, host="127.0.0.1", port=port, log_level="warning")
else:
    cfg = uvicorn.Config(daemon.app, host="127.0.0.1", port=port, log_level="warning", date_header=False)
    daemon.IdleServer(cfg).run()
"""


def _measure_child(mode, secs=2.5):
    port = free_port()
    env = os.environ.copy()
    env["IPHONE_CUA_HOME"] = str(tmp / f"bench-{mode}")
    proc = subprocess.Popen([sys.executable, "-c", BENCH_CHILD, mode, str(port)], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        ready = False
        for _ in range(80):
            try:
                r = httpx.get(f"http://127.0.0.1:{port}/status", timeout=0.2)
                if r.status_code == 200:
                    ready = True
                    break
            except Exception:
                time.sleep(0.05)
        assert ready, f"{mode} server did not start"
        time.sleep(0.2)
        t0 = time.monotonic()
        a = _sample_proc(proc.pid)
        time.sleep(secs)
        t1 = time.monotonic()
        b = _sample_proc(proc.pid)
        dt = t1 - t0
        t_sig = time.monotonic()
        proc.terminate()
        proc.wait(timeout=2.0)
        term_ms = (time.monotonic() - t_sig) * 1000
        return {
            "cpu_ms": (b[0] - a[0]) * 1000,
            "idlew_s": (b[1] - a[1]) / dt,
            "intrw_s": (b[2] - a[2]) / dt,
            "term_ms": term_ms,
        }
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_ab_idle_benchmark():
    base = _measure_child("baseline", 2.5)
    cand = _measure_child("candidate", 2.5)
    detail = (f"base(cpu={base['cpu_ms']:.2f}ms intrw={base['intrw_s']:.1f}/s) -> "
              f"cand(cpu={cand['cpu_ms']:.2f}ms intrw={cand['intrw_s']:.1f}/s term={cand['term_ms']:.0f}ms)")
    check("A/B idle wakeups drop from ~10+ Hz to ~0 Hz", base["intrw_s"] >= 8.0 and cand["intrw_s"] < 2.0, detail)
    check("A/B idle CPU drops substantially", cand["cpu_ms"] < base["cpu_ms"] * 0.5 and cand["cpu_ms"] < 2.0, detail)
    check("candidate subprocess exits cleanly on SIGTERM", cand["term_ms"] < 350.0, f"{cand['term_ms']:.0f}ms")


async def main():
    await test_idle_server()
    await test_expiry_watch()
    test_ab_idle_benchmark()
    failed = [n for n, ok in results if not ok]
    print(f"idle tests: {len(results) - len(failed)}/{len(results)} passed")
    sys.exit(1 if failed else 0)


asyncio.run(main())
