import json
import os
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from iphone_cua.config import agent_headers

c = httpx.Client(timeout=200, headers=agent_headers())
THINK = float(os.environ.get("THINK", "0"))


def act(url, op, **a):
    t0 = time.perf_counter()
    try:
        r = c.post(f"{url}/act", json={"op": op, "args": a}).json()
    except Exception as e:
        r = {"ok": False, "error": repr(e)}
    r["wall_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    res = r.get("result")
    r["text"] = res if isinstance(res, str) else (json.dumps(res, ensure_ascii=False) if res is not None else "")
    return r


PLAN = [
    ("home", "home", {}, "@com.apple.springboard"),
    ("open Settings", "open", {"app": "Settings"}, "Accessibility"),
    ("tap General", "tap", {"label": "General"}, "#General"),
    ("tap About", "tap", {"label": "About"}, "#About"),
    ("back", "back", {}, "#General"),
    ("back to root", "back", {}, "#Settings"),
    ("scroll down", "swipe", {"dir": "up"}, "@com.apple.Preferences"),
    ("scroll up", "swipe", {"dir": "down"}, "Accessibility"),
    ("snapshot", "snapshot", {}, "Accessibility"),
    ("find+tap Privacy & Security", "tap", {"label": "Privacy & Security"}, "#Privacy & Security"),
    ("back from Privacy", "back", {}, "#Settings"),
    ("scroll to top", "swipe", {"dir": "down"}, "Accessibility"),
    ("home again", "home", {}, "@com.apple.springboard"),
    ("open Settings > General > About", "open", {"app": "Settings > General > About"}, "#About"),
    ("read 3 screens", "read", {"max_pages": 3}, "@com.apple.Preferences"),
    ("back to General", "back", {}, "#General"),
    ("back to root again", "back", {}, "#Settings"),
    ("type General", "type", {"label": "Search", "text": "General", "clear": True}, "General"),
    ("close search", "tap", {"label": "close"}, "@com.apple.Preferences!kb"),
    ("home last", "home", {}, "@com.apple.springboard"),
]


def title_of(rows):
    for r in rows:
        if r[0] == "NavigationBar":
            return r[6] or r[8] or ""
    return ""


def look(runner):
    try:
        return c.post(f"{runner}/cua", json={"do": "look"}).json()["value"]
    except Exception:
        return None


def on_screen(v, want):
    if v is None:
        return False
    if want.startswith("@"):
        bundle, _, kb = want[1:].partition("!")
        return v.get("bundle") == bundle and not (kb and v.get("kb"))
    if want.startswith("#"):
        return title_of(v.get("rows") or []) == want[1:]
    return any(want in (r[6] or "") or want in (r[7] or "") or want in (r[8] or "") for r in v.get("rows") or [])


def fresh(v, text):
    head = next((ln for ln in text.splitlines()[:2] if ln.startswith("app=")), None)
    if v is None or head is None:
        return None
    m = re.match(r"app=(.*?) title=(.*?)( keyboard=up)?( \(|$)", head)
    if not m:
        return None
    title = m.group(2)
    real = title_of(v.get("rows") or [])
    if v.get("bundle") == "com.apple.springboard":
        return m.group(1) in ("com.apple.springboard", "SpringBoard", "Home Screen")
    return title == (real or "-") or (len(title) > 50 and real.startswith(title[:-1]))


PRIME = [("home", {}), ("open", {"app": "Settings > General"}), ("back", {}), ("home", {})]


def daemon_reset(url):
    act(url, "terminate", app="Settings")


def sim_reset(url):
    subprocess.run(["xcrun", "simctl", "terminate", "booted", "com.apple.Preferences"], capture_output=True)


def run(url, label, reps, out, plan, runner=None, keep_text=False, reset=daemon_reset):
    rows = {}
    reset(url)
    for op, a in PRIME:
        act(url, op, **a)
    for rep in range(reps):
        for name, op, a, want in plan:
            if THINK:
                time.sleep(THINK)
            r = act(url, op, **a)
            text = r["text"]
            v = look(runner) if runner else None
            seen = on_screen(v, want) if (want and runner) else None
            matches = fresh(v, text)
            ok = bool(r.get("ok")) and (want is None or (seen if seen is not None else want in text)) and matches is not False
            row = {"state": label, "rep": rep, "step": name, "wall_ms": r["wall_ms"], "server_ms": r.get("ms"), "ok": ok, "fresh": matches,
                   "bytes": len(text.encode()), "err": (r.get("error") or "")[:200] or None, "prof": r.get("prof"),
                   "head": text.splitlines()[0][:80] if text and text.startswith(("app=", "typed", "read")) else ""}
            if rep == 0 and keep_text:
                row["text"] = text[:4000]
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
            out.flush()
            rows.setdefault(name, []).append(row)
        reset(url)
    summ = {}
    for name, rs in rows.items():
        good = sorted(x["wall_ms"] for x in rs if x["ok"])
        summ[name] = {"n": len(rs), "ok": len(good), "stale": sum(1 for x in rs if x.get("fresh") is False), "median_ms": round(statistics.median(good)) if good else None,
                      "p90_ms": round(good[min(len(good) - 1, int(round(0.9 * (len(good) - 1))))]) if good else None,
                      "bytes_median": round(statistics.median(x["bytes"] for x in rs))}
    out.write(json.dumps({"state": label, "kind": "summary", "steps": summ}) + "\n")
    return summ


if __name__ == "__main__":
    url, label, path = sys.argv[1], sys.argv[2], sys.argv[3]
    reps = int(sys.argv[4]) if len(sys.argv) > 4 else 5
    runner = sys.argv[5] if len(sys.argv) > 5 else None
    keep = len(sys.argv) > 6 and sys.argv[6] == "sim"
    with open(path, "a") as f:
        s = run(url, label, reps, f, PLAN, runner=runner, keep_text=keep, reset=sim_reset if keep else daemon_reset)
    w = max(len(k) for k in s)
    for k, v in s.items():
        print(f"{k:<{w}}  ok {v['ok']}/{v['n']}  stale {v['stale']}  median {v['median_ms']} ms  p90 {v['p90_ms']} ms  bytes {v['bytes_median']}")
