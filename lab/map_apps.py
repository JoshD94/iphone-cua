import json
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from iphone_cua.config import agent_headers

URL = "http://127.0.0.1:8765/act"
DIR = "directory"
PRIVATE_SCREENS = {"Wi-Fi", "Bluetooth", "Apple Account", "Passwords"}
SKIP_IDENTS = {"chevron"}
NOISY = ("ModemIMEI", "ICCID", "SerialNumber", "EID", "MACAddress", "BTMACAddress", "SEID")


def act(op, **a):
    r = httpx.post(URL, json={"op": op, "args": a}, timeout=240, headers=agent_headers()).json()
    if "error" in r:
        raise RuntimeError(f"{op}: {r['error']}")
    return r["result"]


def head(label):
    return (label or "").split(",")[0].strip()


def elements(src, private):
    out, seen = [], set()

    def walk(e, ctx):
        t = e.get("type")
        if t in ("NavigationBar", "TabBar", "Toolbar"):
            ctx = t
        r = e.get("rect") or {}
        name, label = e.get("name"), e.get("label")
        if t in ("Cell", "Button", "Switch", "SearchField", "SegmentedControl", "TextField") and name not in SKIP_IDENTS:
            if (r.get("width") or 0) > 0 or t == "Cell":
                keep = (not private) or ctx in ("TabBar", "Toolbar", "NavigationBar") or t == "SearchField"
                ident = name if name and name != label else None
                key = ident or head(label)
                personal = "@" in (label or "") or "@" in (ident or "")
                if keep and key and key not in seen and not personal and not (ident or "").startswith(NOISY):
                    seen.add(key)
                    item = {"t": t, "label": "Apple Account" if ident and "AppleAccount" in ident else head(label)}
                    if ident:
                        item["ident"] = ident
                    if ctx:
                        item["in"] = ctx
                    out.append(item)
        if t == "NavigationBar" and name and not private:
            out.append({"t": "Title", "label": name})
        for c in e.get("children", []):
            walk(c, ctx)

    walk(src, None)
    return out


def scan(private, scrolls=6):
    found, keys = [], set()
    for i in range(scrolls):
        src = json.loads(act("tree"))
        new = 0
        for it in elements(src, private):
            k = it.get("ident") or it["label"] + it["t"]
            if k not in keys:
                keys.add(k)
                found.append(it)
                new += 1
        if private or i and new == 0:
            break
        act("swipe", dir="up", observe=False)
        time.sleep(0.6)
    return found


def is_row(x):
    return x["t"] in ("Cell", "Button") and not x.get("in")


def save(fname, upd):
    p = f"{DIR}/{fname}"
    d = json.load(open(p))
    d.update(upd)
    d["mapped_at"] = time.strftime("%Y-%m-%d")
    json.dump(d, open(p, "w"), indent=1, ensure_ascii=False)


def map_settings(depth_rows):
    act("terminate", app="Settings")
    act("open", app="Settings")
    root = scan(False, 8)
    screens = {"root": [x for x in root if is_row(x) or x["t"] in ("SearchField", "Title")]}
    routes = {}
    for x in screens["root"]:
        if is_row(x) and x["label"]:
            routes[x["label"]] = [{"label": x["label"], **({"ident": x["ident"]} if x.get("ident") else {})}]
    for name in depth_rows:
        if name not in routes:
            print("skip", name, file=sys.stderr)
            continue
        t0 = time.time()
        try:
            act("open", app=f"Settings > {name}")
        except RuntimeError as e:
            print("fail", name, e, file=sys.stderr)
            continue
        rows = scan(name in PRIVATE_SCREENS, 5)
        if name in PRIVATE_SCREENS:
            rows = [r for r in rows if r["t"] in ("Switch", "SearchField")]
        rows = [r for r in rows if is_row(r) or r["t"] in ("Switch", "SegmentedControl", "Title", "SearchField")]
        screens[name] = rows
        for r in rows:
            if is_row(r) and r["label"]:
                routes[f"{name} > {r['label']}"] = routes[name] + [{"label": r["label"], **({"ident": r["ident"]} if r.get("ident") else {})}]
        print(f"{name}: {len(rows)} rows {time.time() - t0:.1f}s", file=sys.stderr)
    save("settings.json", {"screens": screens, "routes": routes})
    return screens


def map_app(fname, name, private):
    t0 = time.time()
    act("terminate", app=name)
    act("open", app=name)
    time.sleep(1.0)
    els = scan(private, 1)
    tabs = [e["label"] for e in els if e.get("in") == "TabBar" and e["label"]]
    routes = {t: [{"label": t, "in": "TabBar"}] for t in tabs}
    save(fname, {"screens": {"root": els}, "tabs": tabs, "routes": routes})
    print(f"{name}: {len(els)} elements, tabs={tabs} {time.time() - t0:.1f}s", file=sys.stderr)


if __name__ == "__main__":
    what = sys.argv[1]
    if what == "settings":
        map_settings(sys.argv[2].split("|") if len(sys.argv) > 2 else [])
    else:
        for spec in sys.argv[2:]:
            fname, name, priv = spec.split(":")
            map_app(fname, name, priv == "p")
