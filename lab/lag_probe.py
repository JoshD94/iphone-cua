import asyncio
import json
import re
import sys
import time

from pymobiledevice3.services.dvt.instruments.device_info import DeviceInfo
from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
from pymobiledevice3.services.dvt.instruments.graphics import Graphics
from pymobiledevice3.services.dvt.instruments.sysmontap import Sysmontap

from iphone_cua import phone as P
from iphone_cua.config import Config

WATCH = ("backboardd", "SpringBoard", "testmanagerd", "WebDriverAgentRunner-Runner", "Preferences", "AutomationModeUI",
         "accessibilityd", "axauditd", "AccessibilityUIServer", "DTServiceHub", "lockdownd", "remoted", "powerd",
         "remotepairingdeviced", "coredeviced", "kernel_task", "mediaserverd", "runningboardd", "WindowServer")


def usage():
    print("lag_probe.py load LABEL SECS OUT [tap] [poll] [assert] [light] [snap=SECS]")
    sys.exit(2)


class Probe:
    def __init__(self):
        self.ph = P.Phone(Config.load())
        self.wda = self.ph.wda
        self.stop = False
        self.events = []

    async def wda_session(self):
        if not await self.wda.ping():
            return False
        r = await self.wda.client.get(f"{self.wda.base}/status", timeout=3)
        self.wda.sid = r.json().get("sessionId") or self.wda.sid
        return True

    async def sysmon(self, secs, out, label, interval=500, light=False):
        rows = []
        async with DvtProvider(await self.ph.connect()) as dvt:
            if light:
                async with DeviceInfo(dvt) as info:
                    pa = [a for a in await info.sysmon_process_attributes() if a in ("pid", "name", "cpuUsage")]
                    sa = list(await info.sysmon_system_attributes())[:1]
                tap = Sysmontap(dvt, pa, sa, interval_ms=interval)
            else:
                tap = await Sysmontap.create(dvt, interval=interval)
            async with tap:
                t0 = time.time()
                async for procs in tap.iter_processes():
                    t = round(time.time() - t0, 2)
                    tot = 0.0
                    watch = {}
                    for p in procs:
                        name = p.get("name") or ""
                        c = p.get("cpuUsage") or 0.0
                        tot += c
                        if name in WATCH or c >= 2.0:
                            watch[name] = round(watch.get(name, 0.0) + c, 2)
                    row = {"state": label, "t": t, "kind": "cpu", "total": round(tot, 2), "procs": watch}
                    rows.append(row)
                    out.write(json.dumps(row) + "\n")
                    if time.time() - t0 > secs:
                        break
        self.stop = True
        return rows

    async def gpu(self, out, label):
        try:
            async with DvtProvider(await self.ph.connect()) as dvt, Graphics(dvt) as g:
                t0 = time.time()
                async for s in g:
                    if self.stop:
                        break
                    if isinstance(s, dict):
                        keep = {k: v for k, v in s.items() if isinstance(v, (int, float)) and re.search(
                            "FramesPerSecond|Utilization|recovery|SplitSceneCount|TiledSceneBytes|GPU", k)}
                        out.write(json.dumps({"state": label, "t": round(time.time() - t0, 2), "kind": "gpu", **keep}) + "\n")
        except Exception as e:
            out.write(json.dumps({"state": label, "kind": "gpu_error", "error": repr(e)}) + "\n")

    async def every(self, secs, fn, name):
        while not self.stop:
            t = time.time()
            try:
                await fn()
                self.events.append({"ev": name, "ms": round((time.time() - t) * 1000)})
            except Exception as e:
                self.events.append({"ev": name, "error": repr(e)[:120]})
            await asyncio.sleep(max(0.0, secs - (time.time() - t)))

    async def hold(self):
        while not self.stop:
            try:
                await asyncio.wait_for(self.ph.hold_awake(10), 12)
            except Exception as e:
                self.events.append({"ev": "assert", "error": repr(e)[:120]})
                await asyncio.sleep(1)

    async def poll(self):
        await self.ph.is_locked()
        await self.ph.backlight()

    async def load(self, label, secs, path, flags):
        bg = []
        if "tap" in flags or any(f.startswith("snap") for f in flags):
            if not await self.wda_session():
                print("runner not up", flush=True)
                return
        if "assert" in flags:
            bg.append(asyncio.create_task(self.hold()))
        if "tap" in flags:
            bg.append(asyncio.create_task(self.every(4, lambda: self.wda.tap(-5, -5), "tap")))
        if "poll" in flags:
            bg.append(asyncio.create_task(self.every(4, self.poll, "poll")))
        for f in flags:
            if f.startswith("snap="):
                bg.append(asyncio.create_task(self.every(float(f[5:]), self.wda.source_xml, "snap")))
        with open(path, "a") as out:
            light = "light" in flags
            g = None if light else asyncio.create_task(self.gpu(out, label))
            rows = await self.sysmon(secs, out, label, 1000 if light else 500, light)
            await asyncio.sleep(1.5)
            for t in bg + ([g] if g else []):
                t.cancel()
            locked = await self.ph.is_locked()
            summ = summarize(rows)
            summ.update(state=label, kind="summary", flags=flags, locked_after=locked,
                        backlight_after=await self.ph.backlight(), events=_ev_summary(self.events))
            out.write(json.dumps(summ) + "\n")
        print(json.dumps(summ), flush=True)


def pct(v, q):
    v = sorted(v)
    return round(v[min(len(v) - 1, int(round(q * (len(v) - 1))))], 2) if v else None


def summarize(rows):
    rows = rows[1:]
    out = {"n": len(rows), "total_median": pct([r["total"] for r in rows], 0.5), "total_p90": pct([r["total"] for r in rows], 0.9)}
    names = sorted({k for r in rows for k in r["procs"]})
    per = {}
    for nm in names:
        v = [r["procs"].get(nm, 0.0) for r in rows]
        if max(v) >= 1.0 or nm in WATCH[:8]:
            per[nm] = {"med": pct(v, 0.5), "p90": pct(v, 0.9), "max": round(max(v), 2), "mean": round(sum(v) / len(v), 2)}
    out["procs"] = dict(sorted(per.items(), key=lambda kv: -kv[1]["mean"]))
    return out


def _ev_summary(evs):
    out = {}
    for e in evs:
        d = out.setdefault(e["ev"], {"n": 0, "err": 0, "ms": []})
        d["n"] += 1
        if "error" in e:
            d["err"] += 1
            d["last_error"] = e["error"]
        else:
            d["ms"].append(e["ms"])
    for d in out.values():
        ms = d.pop("ms")
        d["ms_median"] = pct(ms, 0.5)
    return out


async def main():
    if len(sys.argv) < 5:
        usage()
    cmd, label, num, path = sys.argv[1:5]
    flags = sys.argv[5:]
    p = Probe()
    try:
        if cmd == "load":
            await p.load(label, float(num), path, flags)
        else:
            usage()
    finally:
        if p.ph.tunnel:
            try:
                await asyncio.wait_for(p.ph.tunnel.aclose(), 3)
            except Exception:
                pass


if __name__ == "__main__":
    asyncio.run(main())
