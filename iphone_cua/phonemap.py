import asyncio
import json
import logging
import re
import time
from pathlib import Path

from .config import STATE, Config
from .script import risky

log = logging.getLogger("iphone_cua.map")
MAP = Path(Config.load(derive=False).map_dir or STATE / "phonemap").expanduser() / "apps"
STRUCT_TYPES = {"Button", "Tab", "SearchField", "TextField", "Switch", "SegmentedControl", "Link", "StaticText", "Cell", "Toggle"}


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-") or "screen"


def _denylist():
    p = STATE / "map_denylist.txt"
    return [w.strip().lower() for w in p.read_text().splitlines() if w.strip()] if p.exists() else []


DENY = _denylist()


def structural(label, private=False, t=None, y=None):
    if not label or len(label) > 40 or label.startswith("_Tt"):
        return False
    if any(w in label.lower() for w in DENY):
        return False
    if "@" in label or len(re.findall(r"\d", label)) >= 3:
        return False
    if private and not (t in ("Button", "Tab", "SearchField") and (y is None or y < 140 or y > 740)):
        return False
    return True


def learn_screen(targets, private=False, title=None, text=False):
    els = []
    seen = set()
    for t in targets.values():
        if t.get("type") not in STRUCT_TYPES or not structural(t.get("label"), private, t.get("type"), t.get("y")):
            continue
        if t.get("type") == "StaticText" and not text:
            continue
        k = (t["type"], t["label"])
        if k in seen:
            continue
        seen.add(k)
        e = {"t": t["type"], "label": t["label"]}
        if t.get("ident") and structural(t["ident"]):
            e["ident"] = t["ident"]
        e["zone"] = "top" if t.get("y", 400) < 140 else ("bottom" if t.get("y", 400) > 740 else "body")
        els.append(e)
    anchors = [title] if title and structural(title, private) else []
    for e in els:
        if len(anchors) >= 3:
            break
        if e["t"] in ("Button", "Tab", "StaticText", "SearchField") and e["label"] not in anchors and e["zone"] != "body":
            anchors.append(e["label"])
    for e in els:
        if len(anchors) >= 3:
            break
        if e["label"] not in anchors and e["t"] in ("Button", "StaticText", "Cell"):
            anchors.append(e["label"])
    return {"anchors": anchors, "elements": els[:60]}


def anchors_ok(anchors, targets, title=None):
    if not anchors:
        return True, []
    labels = {(t.get("label") or "").lower() for t in targets.values()}
    labels |= {l.split(",")[0].strip() for l in labels}
    if title:
        labels.add(title.lower())
    hit = [a for a in anchors if a.lower() in labels]
    need = 1 if len(anchors) <= 2 else 2
    return len(hit) >= need, hit


class PhoneMap:
    def __init__(self):
        self.pending_commit = set()
        self.versions = {}

    def app_dir(self, bundle):
        return MAP / bundle

    def load_app(self, bundle):
        d = self.app_dir(bundle)
        p = d / "app.json"
        if not p.exists():
            return None
        app = json.loads(p.read_text())
        app["screens"] = {}
        for f in sorted((d / "screens").glob("*.json")):
            s = json.loads(f.read_text())
            app["screens"][s["name"]] = s
        rp = d / "routes.json"
        app["routes"] = json.loads(rp.read_text()) if rp.exists() else {}
        return app

    def apps(self):
        out = {}
        for p in sorted(MAP.glob("*/app.json")):
            a = json.loads(p.read_text())
            out[a["bundle"]] = a
        return out

    def write_json(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        new = json.dumps(data, indent=1, ensure_ascii=False) + "\n"
        if path.exists() and path.read_text() == new:
            return False
        path.write_text(new)
        self.pending_commit.add(str(path))
        return True

    def save_screen(self, bundle, screen):
        return self.write_json(self.app_dir(bundle) / "screens" / f"{slug(screen['name'])}.json", screen)

    def save_app(self, app):
        meta = {k: v for k, v in app.items() if k not in ("screens", "routes")}
        self.write_json(self.app_dir(app["bundle"]) / "app.json", meta)

    def save_routes(self, bundle, routes):
        self.write_json(self.app_dir(bundle) / "routes.json", routes)

    def check_version(self, app, version):
        if not version or app.get("version") == version:
            return False
        old = app.get("version")
        app["version"] = version
        app["invalidated_from"] = old
        app["invalidated_at"] = time.strftime("%Y-%m-%d %H:%M")
        for s in app["screens"].values():
            s["verified"] = False
            self.save_screen(app["bundle"], s)
        self.save_app(app)
        log.info("map for %s invalidated: %s -> %s", app["bundle"], old, version)
        return True

    def screen_anchors(self, app, name, step=None):
        s = app["screens"].get(name)
        if s and s.get("anchors"):
            return s["anchors"]
        if step and step.get("tap", {}).get("label"):
            return [step["tap"]["label"]]
        return []

    def relearn(self, app, name, targets, title, why):
        learned = learn_screen(targets, app.get("private", False), title, app.get("static_text", False))
        s = app["screens"].get(name) or {"name": name, "anchors": [], "elements": []}
        prev = s.get("candidate")
        if prev and prev.get("anchors") == learned["anchors"]:
            s.update(anchors=learned["anchors"], elements=learned["elements"], verified=True,
                     relearned_at=time.strftime("%Y-%m-%d %H:%M"), learned_from="phone")
            s.pop("candidate", None)
        elif not s.get("anchors"):
            s.update(anchors=learned["anchors"], elements=learned["elements"], verified=True,
                     learned_at=time.strftime("%Y-%m-%d %H:%M"), learned_from="phone")
        else:
            s["candidate"] = {**learned, "seen_at": time.strftime("%Y-%m-%d %H:%M"), "why": why}
        s["mismatches"] = s.get("mismatches", 0) + (1 if why else 0)
        app["screens"][name] = s
        self.save_screen(app["bundle"], s)
        return s

    def confirm(self, app, name, targets, title):
        s = app["screens"].get(name)
        if s is None:
            return self.relearn(app, name, targets, title, None)
        changed = False
        if not s.get("verified", True) or not s.get("elements"):
            learned = learn_screen(targets, app.get("private", False), title, app.get("static_text", False))
            s.update(elements=learned["elements"] or s.get("elements", []), verified=True,
                     verified_at=time.strftime("%Y-%m-%d"))
            if not s.get("anchors"):
                s["anchors"] = learned["anchors"]
            changed = True
        if changed:
            self.save_screen(app["bundle"], s)
        return s

    async def flush(self, force=False):
        if not self.pending_commit or (len(self.pending_commit) < 5 and not force):
            return None
        n = len(self.pending_commit)
        self.pending_commit.clear()
        log.info("map saved: %d file(s) in %s", n, MAP)
        return {"files": n}


class RouteError(Exception):
    pass


async def run_route(pmap, ctx, app_name, target):
    bundle = ctx.bundle_for(app_name) or app_name
    app = pmap.load_app(bundle)
    if app is None:
        raise RouteError(f"no map for {app_name!r}; known: {', '.join(a['name'] for a in pmap.apps().values())}")
    t0 = time.time()
    log_steps = []
    version = await ctx.version(bundle)
    if pmap.check_version(app, version):
        log_steps.append({"note": f"app version changed to {version}; map invalidated, re-verifying every screen"})
    route = app["routes"].get(target)
    if route is None:
        key = next((k for k in app["routes"] if k.lower() == target.lower()), None)
        if key is None:
            raise RouteError(f"no route {target!r} in {app['name']} map; routes: {', '.join(list(app['routes'])[:30])}")
        route = app["routes"][key]
    await ctx.open(bundle)
    snap = await ctx.snapshot()
    entry = app.get("entry", "root")
    ok, hit = anchors_ok(pmap.screen_anchors(app, entry), ctx.targets(), ctx.title())
    if not ok:
        await ctx.go_root()
        await ctx.snapshot()
        ok, hit = anchors_ok(pmap.screen_anchors(app, entry), ctx.targets(), ctx.title())
    if not ok:
        pmap.relearn(app, entry, ctx.targets(), ctx.title(), "entry anchors missing")
        await pmap.flush()
        raise RouteError(f"entry screen of {app['name']} did not match its anchors; re-learned it. Screen now:\n{snap}")
    pmap.confirm(app, entry, ctx.targets(), ctx.title())
    current = entry
    typed = False
    log_steps.append({"at": entry, "anchors": hit, "ms": round((time.time() - t0) * 1000)})
    for i, step in enumerate(route):
        st = time.time()
        if "type" in step:
            await ctx.type(step["type"], step.get("into"))
            await ctx.snapshot()
            typed = True
            log_steps.append({"i": i, "type": step.get("into"), "ms": round((time.time() - st) * 1000)})
            continue
        tap = step["tap"]
        if risky(tap.get("label")):
            raise RouteError(f"route step {i} taps {tap.get('label')!r}, a send/post/pay/delete action; maps never automate those")
        here = app["screens"].get(current)
        if here and here.get("anchors") and not typed:
            ok, _ = anchors_ok(here["anchors"], ctx.targets(), ctx.title())
            if not ok:
                await ctx.snapshot()
                ok, _ = anchors_ok(here["anchors"], ctx.targets(), ctx.title())
            if not ok:
                pmap.relearn(app, current, ctx.targets(), ctx.title(), f"before step {i}")
                await pmap.flush()
                raise RouteError(f"step {i}: not on {current!r} before tapping {tap.get('label')!r}; map updated")
        found = await ctx.tap(tap.get("label"), tap.get("ident"), tap.get("in") in ("TabBar", "Toolbar", "NavigationBar"))
        if not found and typed:
            raise RouteError(f"step {i}: {tap.get('label')!r} not in the results after typing; map unchanged. Screen now:\n{ctx.text()}")
        typed = False
        if not found:
            pmap.relearn(app, current, ctx.targets(), ctx.title(), f"{tap.get('label')!r} missing")
            await pmap.flush()
            raise RouteError(f"step {i}: {tap.get('label')!r} not found on {current!r}; map updated. Screen now:\n{ctx.text()}")
        nxt = step.get("to") or tap.get("label")
        want = pmap.screen_anchors(app, nxt, step)
        ok = False
        for _ in range(4):
            await ctx.snapshot()
            ok, hit = anchors_ok(want, ctx.targets(), ctx.title())
            if ok:
                break
            await asyncio.sleep(0.25)
        if not ok:
            pmap.relearn(app, nxt, ctx.targets(), ctx.title(), f"after tapping {tap.get('label')!r}")
            await pmap.flush()
            raise RouteError(f"step {i}: tapped {tap.get('label')!r} but {nxt!r} anchors {want} were not on screen; "
                             f"map re-learned. Screen now:\n{ctx.text()}")
        pmap.confirm(app, nxt, ctx.targets(), ctx.title())
        current = nxt
        log_steps.append({"i": i, "tap": tap.get("label"), "to": nxt, "anchors": hit, "ms": round((time.time() - st) * 1000)})
    await pmap.flush()
    return {"ok": True, "app": app["name"], "route": target, "ms": round((time.time() - t0) * 1000), "steps": log_steps,
            "screen": ctx.text()}
