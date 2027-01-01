import json
import re

from .config import ROOT, STATE

DIR = ROOT / "directory"
DIR.mkdir(exist_ok=True)


_NORM_RE = re.compile(r"[^a-z0-9]+")


def _norm(s):
    return _NORM_RE.sub("", (s or "").lower())


class Directory:
    def __init__(self):
        self.reload()

    def reload(self):
        self.apps = {}
        self.names = {}
        self.by_bundle = {}
        self._norm_routes = {}
        self._norm_shortcuts = {}
        for f in ("apps-system.json", "apps-user.json"):
            p = STATE / f
            if p.exists():
                for bid, v in json.loads(p.read_text()).items():
                    name = v.get("CFBundleDisplayName") or v.get("CFBundleName")
                    if name and (bid.startswith("com.apple.") is False or v.get("ApplicationType") != "Hidden"):
                        self.names.setdefault(_norm(name), bid)
        for p in sorted(DIR.glob("*.json")):
            if p.name == "_shortcuts.json":
                continue
            d = json.loads(p.read_text())
            bundle = d["bundle"]
            self.apps[bundle] = d
            self.by_bundle[bundle] = d["name"]
            for n in [d["name"], *d.get("aliases", [])]:
                self.names[_norm(n)] = bundle
            nr = {}
            for k, v in d.get("routes", {}).items():
                nr.setdefault(_norm(k), v)
            self._norm_routes[bundle] = nr
        for n, b in self.names.items():
            self.by_bundle.setdefault(b, n)
        sp = DIR / "_shortcuts.json"
        self._shortcuts = json.loads(sp.read_text()) if sp.exists() else {}
        for k, v in self._shortcuts.items():
            self._norm_shortcuts.setdefault(_norm(k), v)
            for a in v.get("aliases", []):
                self._norm_shortcuts.setdefault(_norm(a), v)

    def save_user_apps(self, apps):
        p = STATE / "apps-user.json"
        tmp = p.with_suffix(".new")
        tmp.touch(mode=0o600)
        tmp.write_text(json.dumps(apps, default=str))
        tmp.replace(p)
        self.reload()

    def bundle_for(self, name):
        if not name:
            return None
        if "." in name and " " not in name:
            return name
        return self.names.get(_norm(name))

    def name_for(self, bundle):
        return self.by_bundle.get(bundle)

    def route(self, bundle, path):
        d = self.apps.get(bundle, {})
        routes = d.get("routes", {})
        parts = [s.strip() for s in path.split(">")]
        key = " > ".join(parts)
        if key in routes:
            return routes[key]
        nr = self._norm_routes.get(bundle)
        if nr:
            hit = nr.get(_norm(key))
            if hit is not None:
                return hit
        steps = []
        for part in parts:
            hit = nr.get(_norm(part)) if nr else None
            steps.extend(hit if hit and len(hit) == 1 else [{"label": part, "scroll": True}])
        return steps

    def shortcut(self, name):
        return self._norm_shortcuts.get(_norm(name))

    def shortcuts(self):
        return list(self._shortcuts)

    def summary(self, bundle=None):
        if bundle:
            d = self.apps.get(bundle)
            return d if d else {"error": "not mapped"}
        return {b: {"name": d["name"], "routes": list(d.get("routes", {}))[:40]} for b, d in self.apps.items()}
