import json
import re

from .config import ROOT, STATE

DIR = ROOT / "directory"
DIR.mkdir(exist_ok=True)


def _norm(s):
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


class Directory:
    def __init__(self):
        self.reload()

    def reload(self):
        self.apps = {}
        self.names = {}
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
            self.apps[d["bundle"]] = d
            for n in [d["name"], *d.get("aliases", [])]:
                self.names[_norm(n)] = d["bundle"]
        sp = DIR / "_shortcuts.json"
        self._shortcuts = json.loads(sp.read_text()) if sp.exists() else {}

    def bundle_for(self, name):
        if not name:
            return None
        if "." in name and " " not in name:
            return name
        return self.names.get(_norm(name))

    def name_for(self, bundle):
        d = self.apps.get(bundle)
        if d:
            return d["name"]
        for n, b in self.names.items():
            if b == bundle:
                return n
        return None

    def route(self, bundle, path):
        d = self.apps.get(bundle, {})
        routes = d.get("routes", {})
        key = " > ".join(s.strip() for s in path.split(">"))
        if key in routes:
            return routes[key]
        for k, v in routes.items():
            if _norm(k) == _norm(key):
                return v
        steps = []
        for part in [s.strip() for s in path.split(">")]:
            hit = next((v for k, v in routes.items() if _norm(k) == _norm(part)), None)
            steps.extend(hit if hit and len(hit) == 1 else [{"label": part, "scroll": True}])
        return steps

    def shortcut(self, name):
        n = _norm(name)
        for k, v in self._shortcuts.items():
            if _norm(k) == n or n in [_norm(a) for a in v.get("aliases", [])]:
                return v
        return None

    def shortcuts(self):
        return list(self._shortcuts)

    def summary(self, bundle=None):
        if bundle:
            d = self.apps.get(bundle)
            return d if d else {"error": "not mapped"}
        return {b: {"name": d["name"], "routes": list(d.get("routes", {}))[:40]} for b, d in self.apps.items()}
