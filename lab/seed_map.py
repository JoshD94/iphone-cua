import json
import shutil

from iphone_cua.config import ROOT, STATE
from iphone_cua.phonemap import MAP, PhoneMap, structural

DIRECTORY = ROOT / "directory"


def versions():
    out = {}
    for f in ("apps-system.json", "apps-user.json"):
        p = STATE / f
        if p.exists():
            for b, v in json.loads(p.read_text()).items():
                out[b] = f"{v.get('CFBundleShortVersionString', '?')} ({v.get('CFBundleVersion', '?')})"
    return out


def anchors_from(elements, private):
    a = [e["label"] for e in elements if e.get("t") == "Title" and structural(e.get("label"))]
    bars = [e["label"] for e in elements if e.get("in") in ("NavigationBar", "TabBar", "Toolbar") and structural(e.get("label"), private)]
    body = [e["label"] for e in elements if e.get("t") == "Button" and not e.get("in") and structural(e.get("label"), private)]
    out = []
    for x in a + bars + body:
        if x not in out:
            out.append(x)
    return out[:3]


def main():
    if MAP.exists():
        shutil.rmtree(MAP)
    pm = PhoneMap()
    vers = versions()
    n_apps = n_screens = n_routes = 0
    for p in sorted(DIRECTORY.glob("*.json")):
        if p.name.startswith("_"):
            continue
        d = json.loads(p.read_text())
        bundle, private = d["bundle"], d.get("private", False)
        app = {"name": d["name"], "bundle": bundle, "aliases": d.get("aliases", []), "private": private,
               "version": vers.get(bundle), "entry": "root", "seeded_from": f"directory/{p.name}", "mapped_at": d.get("mapped_at")}
        pm.save_app(app)
        for name, els in d.get("screens", {}).items():
            keep = [{k: v for k, v in e.items() if k in ("t", "label", "ident", "in")} for e in els
                    if structural(e.get("label"), private, None if not e.get("in") else "Button", 0 if e.get("in") else None)]
            pm.save_screen(bundle, {"name": name, "anchors": anchors_from(els, private), "elements": keep, "verified": True,
                                    "learned_from": "directory"})
            n_screens += 1
        routes = {}
        for path, steps in d.get("routes", {}).items():
            parts = [s.strip() for s in path.split(">")]
            out = []
            for i, st in enumerate(steps):
                if st.get("url"):
                    out = None
                    break
                tap = {k: v for k, v in st.items() if k in ("label", "ident", "in")}
                to = " > ".join(parts[: i + 1]) if len(steps) == len(parts) else (path if i == len(steps) - 1 else f"{path} #{i + 1}")
                out.append({"tap": tap, "to": to})
            if out:
                routes[path] = out
        pm.save_routes(bundle, routes)
        n_routes += len(routes)
        n_apps += 1
    print(f"seeded {n_apps} apps, {n_screens} screens, {n_routes} routes into {MAP}")


main()
