import json
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from iphone_cua.config import agent_headers

A = "http://127.0.0.1:8765"
c = httpx.Client(timeout=200, headers=agent_headers())
OUT = open(sys.argv[1] if len(sys.argv) > 1 else "state/session-tests.jsonl", "a")
only = set(sys.argv[2].split(",")) if len(sys.argv) > 2 else None


def log(step, **kw):
    row = {"step": step, "at": time.strftime("%H:%M:%S"), **kw}
    OUT.write(json.dumps(row) + "\n")
    OUT.flush()
    print(json.dumps(row)[:600], flush=True)
    return row


def act(op, **a):
    t0 = time.time()
    try:
        r = c.post(f"{A}/act", json={"op": op, "args": a}).json()
    except Exception as e:
        r = {"ok": False, "error": repr(e)}
    r["wall_ms"] = round((time.time() - t0) * 1000)
    return r


def res(r):
    v = r.get("result")
    return v if isinstance(v, str) else json.dumps(v)


def lines(r):
    return res(r).splitlines() if r.get("ok") else []


def automation_ui():
    r = act("automation_ui")
    v = r.get("result") or {}
    return bool(v.get("automation_ui")), bool(v.get("runner")), r


def poll_indicator(want, secs, step):
    t0 = time.time()
    seen = []
    while time.time() - t0 < secs:
        ui, run, _ = automation_ui()
        seen.append([round(time.time() - t0, 1), ui, run])
        if ui == want:
            break
        time.sleep(0.5)
    return log(step, until=want, after_s=round(time.time() - t0, 1), samples=seen[-4:], reached=seen[-1][1] == want)


def find_line(r, *words):
    for ln in lines(r):
        if all(w.lower() in ln.lower() for w in words):
            return ln.split()[0]
    return None


def screen_has(text):
    r = act("snapshot", via="quiet")
    return text.lower() in res(r).lower(), r


def phase_quiet():
    act("config", driver="runner", runner_idle_s=0)
    log("A0 stop runner", r=act("runner_stop").get("result"))
    poll_indicator(False, 40, "A0 indicator gone after kill")
    r = act("open", app="Settings", via="quiet")
    log("A2 quiet open Settings", ms=r["wall_ms"], ok=r.get("ok"), prof=r.get("prof"), err=r.get("error"), head=lines(r)[:12])
    r = act("snapshot", via="quiet")
    log("A2 quiet snapshot", ms=r["wall_ms"], prof=r.get("prof"), n=len(lines(r)) - 1, text=lines(r)[:40])
    ui, run, _ = automation_ui()
    log("A3 indicator after quiet ops", automation_ui=ui, runner=run)
    r = act("ax", limit=60)
    log("A4 ax captions Settings", ms=r["wall_ms"], prof=r.get("prof"), text=lines(r)[:60], err=r.get("error"))
    r = act("tap", label="General", via="quiet")
    log("A5 quiet tap General", ms=r["wall_ms"], prof=r.get("prof"), head=lines(r)[:8], err=r.get("error"))
    r = act("back", via="quiet")
    log("A5 quiet back", ms=r["wall_ms"], prof=r.get("prof"), head=lines(r)[:8], err=r.get("error"))
    snap = act("snapshot", via="quiet")
    sid = find_line(snap, "search")
    r = act("type", id=sid, text="Bluetooth", via="quiet") if sid else {"ok": False, "error": "no search text"}
    log("A6 quiet type Bluetooth", ms=r.get("wall_ms"), ok=r.get("ok"), prof=r.get("prof"), head=lines(r)[:10], err=r.get("error"))
    has, _ = screen_has("Cancel")
    if has:
        act("tap", label="Cancel", via="quiet")
    ui, run, _ = automation_ui()
    log("A6 indicator after quiet typing", automation_ui=ui, runner=run)
    r = act("read", via="quiet", max_pages=6)
    log("A9 quiet read Settings", ms=r["wall_ms"], prof=r.get("prof"), head=lines(r)[:1], n=len(lines(r)) - 1, err=r.get("error"))
    t0 = time.time()
    states = []
    while time.time() - t0 < 40:
        p = act("probe").get("result") or {}
        states.append([round(time.time() - t0), p.get("locked"), p.get("backlight")])
        time.sleep(5)
    ui, run, _ = automation_ui()
    log("A7 awake without runner (power assertion)", states=states, automation_ui=ui, runner=run)


def phase_runner():
    t0 = time.time()
    r = act("runner_start", via="runner")
    log("B1 runner start", ms=r["wall_ms"], r=r.get("result"), err=r.get("error"))
    poll_indicator(True, 10, "B1 indicator after runner start")
    has, sr = screen_has("Automation")
    log("B1 indicator visible in screenshot text", found=has, top=lines(sr)[:6])
    r = act("open", app="Settings", via="runner")
    act("back", via="runner")
    act("back", via="runner")
    r = act("snapshot", via="runner")
    log("B2 runner snapshot Settings", ms=r["wall_ms"], prof=r.get("prof"), n=len(lines(r)) - 1, text=lines(r)[:40])
    r2 = act("snapshot", via="quiet")
    log("B2 ocr snapshot same screen", ms=r2["wall_ms"], prof=r2.get("prof"), n=len(lines(r2)) - 1, text=lines(r2)[:40])
    for mode in ("legacy", "new", "legacy", "new", "legacy", "new", "new", "new"):
        snap = act("snapshot", via="runner")
        sid = find_line(snap, " search ") or find_line(snap, "search")
        r = act("type", id=sid, text="Bluetooth", legacy=(mode == "legacy"), clear=(mode == "new"), via="runner", observe=False)
        snap = act("snapshot", via="runner")
        field = next((ln for ln in lines(snap) if ln.split()[1:2] in (["search"], ["field"])), "")
        log("B3 type", mode=mode, ms=r["wall_ms"], ok=r.get("ok"), err=r.get("error"), prof=r.get("prof"), field=field)
        act("tap", label="Cancel", via="runner")
    log("B0 runner warm, start", s=round(time.time() - t0))


def phase_speed():
    for i in range(2):
        r = act("open", app="Settings", via="runner")
        log("C1 open Settings", ms=r["wall_ms"], prof=r.get("prof"), head=lines(r)[:20], err=r.get("error"))
    for i in range(3):
        r = act("snapshot", via="runner")
        log("C2 snapshot", ms=r["wall_ms"], prof=r.get("prof"))
    snap = act("snapshot", via="runner")
    sid = find_line(snap, "search") or find_line(snap, "field")
    r = act("type", id=sid, text="General", via="runner")
    log("C3 type General (Settings search)", ms=r["wall_ms"], ok=r.get("ok"), prof=r.get("prof"), head=lines(r)[:14], err=r.get("error"))
    hit = next((ln.split()[0] for ln in lines(r)[1:] if "general" in ln.lower() and (" cell " in ln or " btn " in ln)), None)
    if not hit:
        hit = next((ln.split()[0] for ln in lines(r)[1:] if "general" in ln.lower() and " field " not in ln and " search " not in ln), None)
    r = act("tap", id=hit, via="runner") if hit else {"ok": False, "error": "no General result", "wall_ms": 0}
    log("C4 tap result", ms=r["wall_ms"], prof=r.get("prof"), head=lines(r)[:14], err=r.get("error"))
    for i in range(3):
        r = act("swipe", dir="up", via="runner")
        log("C5 swipe+snapshot", ms=r["wall_ms"], prof=r.get("prof"))
    for i in range(3):
        r = act("swipe", dir="down", via="runner")
    r = act("read", via="runner", max_pages=25)
    log("C6 read menu", ms=r["wall_ms"], prof=r.get("prof"), n=len(lines(r)) - 1, text=lines(r)[:80], err=r.get("error"))
    r = act("snapshot", via="quiet")
    log("C7 ocr on menu", ms=r["wall_ms"], n=len(lines(r)) - 1, text=lines(r)[:40])
    r = act("ax", limit=60)
    log("C7 ax on menu", ms=r["wall_ms"], text=lines(r)[:60])
    r = act("snapshot", via="runner")
    log("C7 runner on menu", ms=r["wall_ms"], n=len(lines(r)) - 1, text=lines(r)[:40])


def phase_stop():
    act("runner_start", via="runner")
    poll_indicator(True, 10, "D1 indicator on")
    t0 = time.time()
    r = act("runner_stop", kill=False)
    log("D1 old stop (cancel only)", r=r.get("result"))
    poll_indicator(False, 60, "D1 indicator gone after old stop")
    log("D1 old stop total", s=round(time.time() - t0, 1))
    act("runner_start", via="runner")
    poll_indicator(True, 10, "D2 indicator on")
    t0 = time.time()
    r = act("runner_stop")
    log("D2 new stop (kill)", r=r.get("result"))
    poll_indicator(False, 30, "D2 indicator gone after kill")
    log("D2 new stop total", s=round(time.time() - t0, 1))
    act("config", runner_idle_s=8)
    act("runner_start", via="runner")
    poll_indicator(True, 10, "D3 indicator on (lazy)")
    t0 = time.time()
    poll_indicator(False, 40, "D3 indicator gone after idle")
    log("D3 idle stop total", s=round(time.time() - t0, 1))
    act("config", runner_idle_s=0)


if __name__ == "__main__":
    log("start", status=c.get(f"{A}/status").json())
    for name, fn in [("quiet", phase_quiet), ("runner", phase_runner), ("speed", phase_speed), ("stop", phase_stop)]:
        if only and name not in only:
            continue
        try:
            fn()
        except Exception as e:
            log(f"{name} crashed", err=repr(e))
    log("end", status=c.get(f"{A}/status").json())
