import base64
import io
import json
import statistics
import sys
import time
from pathlib import Path

import httpx
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from iphone_cua.config import agent_headers

A = "http://127.0.0.1:8765/act"
c = httpx.Client(timeout=240, headers=agent_headers())


def act(op, **a):
    t0 = time.time()
    r = c.post(A, json={"op": op, "args": a}).json()
    if "error" in r:
        raise RuntimeError(f"{op}: {r['error']}")
    return r["result"], (time.time() - t0) * 1000


def wda():
    st = json.loads(json.dumps(act("status")[0]))
    base = st["wda"]
    sid = httpx.get(f"{base}/status").json()["sessionId"]
    return base, sid


def timed_get(url):
    t0 = time.time()
    r = c.get(url)
    return r.content, (time.time() - t0) * 1000


def repr_row(name, base, sid):
    row = {"screen": name}
    for key, q in [("json", "format=json"), ("xml_full", "format=xml"),
                   ("xml_slim", "format=xml&excluded_attributes=visible,accessible")]:
        b, ms = timed_get(f"{base}/session/{sid}/source?{q}")
        row[key] = {"bytes": len(b), "tok": round(len(b) / 4), "ms": round(ms)}
    text, ms = act("snapshot")
    row["compact"] = {"bytes": len(text.encode()), "tok": round(len(text.encode()) / 4), "ms": round(ms)}
    b, ms = timed_get(f"{base}/session/{sid}/screenshot")
    png = base64.b64decode(json.loads(b)["value"])
    im = Image.open(io.BytesIO(png))
    row["png_full"] = {"bytes": len(png), "px": list(im.size), "tok": round(min(im.width * im.height, 1568 * 1568) / 750), "ms": round(ms)}
    for s in (0.4,):
        small = im.resize((int(im.width * s), int(im.height * s))).convert("RGB")
        buf = io.BytesIO()
        small.save(buf, "JPEG", quality=60)
        row[f"jpeg_{s}"] = {"bytes": len(buf.getvalue()), "px": list(small.size), "tok": round(small.width * small.height / 750)}
    return row


def reps():
    base, sid = wda()
    rows = []
    for name, target in [("Settings root", "Settings"), ("Settings > General", "Settings > General"),
                         ("Settings > General > About", "Settings > General > About"),
                         ("Clock", "Clock"), ("Weather", "Weather"), ("Calculator", "Calculator"),
                         ("Home screen", None)]:
        if target:
            act("open", app=target)
        else:
            act("home")
        time.sleep(1)
        rows.append(repr_row(name, base, sid))
        print(json.dumps(rows[-1]), flush=True)
    return rows


def ops(n=5):
    res = {}

    def rec(k, ms):
        res.setdefault(k, []).append(ms)

    for _ in range(n):
        _, ms = act("open", app="Settings > General > About")
        rec("open Settings > General > About (cold, 3 screens)", ms)
        _, ms = act("open", app="Calculator")
        rec("open app (activate + snapshot)", ms)
        _, ms = act("snapshot")
        rec("snapshot (compact)", ms)
        _, ms = act("tap", label="7")
        rec("tap + fresh snapshot", ms)
        _, ms = act("tap", label="Clear", observe=False) if False else act("tap", label="7", observe=False)
        rec("tap, no snapshot", ms)
        _, ms = act("swipe", dir="up", observe=False)
        rec("swipe, no snapshot", ms)
        _, ms = act("screenshot", scale=0.4)
        rec("screenshot jpeg 0.4", ms)
    out = {k: {"n": len(v), "median_ms": round(statistics.median(v)), "min_ms": round(min(v)), "max_ms": round(max(v))} for k, v in res.items()}
    print(json.dumps(out, indent=1))
    return out


if __name__ == "__main__":
    which = sys.argv[1]
    out = reps() if which == "reps" else ops(int(sys.argv[2]) if len(sys.argv) > 2 else 5)
    json.dump(out, open(f"state/bench-{which}.json", "w"), indent=1)
