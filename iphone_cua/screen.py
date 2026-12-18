import re

from .compact import ABBR, CONTAINERS_SHOWN, INTERACTIVE

TYPED = ("TextField", "SearchField", "SecureTextField", "TextView", "Switch")
BARS = ("NavigationBar", "TabBar", "Toolbar")
DOTTED = re.compile(r"[\w-]+(\.[\w-]+)+")
LOWER_DOTTED = re.compile(r"[a-z][a-z0-9]*(\.[a-z0-9]+)+")


def _cut(s, n):
    s = (s or "").strip().replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


class Ids:
    def __init__(self):
        self.map = {}
        self.n = 0

    def get(self, key):
        if key not in self.map:
            self.n += 1
            self.map[key] = f"e{self.n}"
        return self.map[key]


def from_rows(rows, size, bundle=None, kb=False, ids=None, max_items=120, onscreen=True):
    W, H = (size or [402, 874])[:2]
    ids = ids or Ids()
    items, targets, seen, count = [], {}, set(), {}
    title = None
    anc_cache = {}

    def anc(i):
        if i in anc_cache:
            return anc_cache[i]
        out, in_bar = (), False
        p = rows[i][9]
        if p >= 0:
            pt, pl = rows[p][0], rows[p][6] or rows[p][8]
            pa, pb = anc(p)
            out = pa + ((pl,) if pl and pt in INTERACTIVE else ())
            in_bar = pb or pt in BARS
        anc_cache[i] = (out, in_bar)
        return out, in_bar

    for i, r in enumerate(rows):
        t, x, y, w, h, flags, label_full, value_full, ident = r[:9]
        if not label_full and ident and not DOTTED.fullmatch(ident):
            label_full = ident
        if t == "NavigationBar" and label_full and not title and not label_full.startswith("_Tt"):
            title = _cut(label_full, 60)
        vis = (w > 1 and h > 1 and x + w > 0 and y + h > 0 and x < W and y < H) if onscreen else (w > 1 and h > 1)
        if not vis:
            continue
        enabled = not flags & 1
        a, in_bar = anc(i)
        keep = False
        if t in INTERACTIVE:
            keep = bool(label_full or value_full or t in TYPED) if enabled else bool(label_full)
        elif t == "StaticText" and label_full and not any(label_full in s for s in a):
            keep = True
        elif t in CONTAINERS_SHOWN and t != "NavigationBar":
            keep = True
        if keep and label_full and (label_full in a or (LOWER_DOTTED.fullmatch(label_full) and t != "StaticText")):
            keep = False
        if not keep:
            continue
        label = _cut(label_full, 60) or None
        sig = (t, label, int(x), int(y))
        if sig in seen:
            continue
        seen.add(sig)
        k = (bundle, t, label_full, r[8])
        count[k] = count.get(k, 0) + 1
        eid = ids.get(k + (count[k],))
        it = {"id": eid, "t": ABBR.get(t, t.lower()), "l": label}
        if value_full and value_full != label_full:
            it["v"] = _cut(value_full, 40)
        if not enabled:
            it["off"] = 1
        if flags & 2:
            it["focus"] = 1
        items.append(it)
        targets[eid] = {"x": x + w / 2, "y": y + h / 2, "type": t, "label": label, "rect": [x, y, w, h],
                        "ident": r[8] or None, "value": it.get("v"), "full": label_full, "fv": value_full,
                        "focus": bool(flags & 2), "bar": in_bar or t in BARS}
    return {"title": title, "items": items[:max_items], "keyboard": kb, "truncated": len(items) > max_items,
            "size": [W, H]}, targets


def line(it):
    s = f"{it['id']} {it['t']}"
    if it.get("l"):
        s += f' "{it["l"]}"'
    if "v" in it:
        s += f" ={it['v']}"
    if it.get("off"):
        s += " (disabled)"
    if it.get("focus"):
        s += " (focused)"
    return s


def head(snap, app):
    return f"app={app or '?'} title={snap['title'] or '-'}" + (" keyboard=up" if snap["keyboard"] else "")


def render(snap, app=None):
    lines = [head(snap, app)] + [line(it) for it in snap["items"]]
    if snap["truncated"]:
        lines.append("… more items; use find or scroll")
    return "\n".join(lines)


def render_diff(prev, snap, app=None, prev_app=None):
    if prev is None or prev_app != app or prev.get("title") != snap.get("title"):
        return render(snap, app)
    old = {it["id"]: it for it in prev["items"]}
    new = {it["id"]: it for it in snap["items"]}
    added = [it for it in snap["items"] if it["id"] not in old]
    changed = [it for it in snap["items"] if it["id"] in old and old[it["id"]] != it]
    gone = [it for it in prev["items"] if it["id"] not in new]
    n = len(added) + len(changed) + len(gone)
    if n == 0 and prev.get("keyboard") == snap.get("keyboard"):
        return head(snap, app) + " (no change)"
    if n > max(3, len(snap["items"]) // 2):
        return render(snap, app)
    lines = [head(snap, app) + f" (changed: +{len(added)} ~{len(changed)} -{len(gone)}; rest as before)"]
    lines += ["+ " + line(it) for it in added] + ["~ " + line(it) for it in changed]
    lines += [f"- {it['id']}" + (f' "{_cut(it["l"], 30)}"' if it.get("l") else "") for it in gone]
    return "\n".join(lines)
