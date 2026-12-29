import re

from .compact import ABBR, CONTAINERS_SHOWN, INTERACTIVE

TYPED = frozenset(("TextField", "SearchField", "SecureTextField", "TextView", "Switch"))
BARS = frozenset(("NavigationBar", "TabBar", "Toolbar"))
DOTTED = re.compile(r"[\w-]+(\.[\w-]+)+")
LOWER_DOTTED = re.compile(r"[a-z][a-z0-9]*(\.[a-z0-9]+)+")


def _cut(s, n):
    if not s:
        return ""
    s = s.strip()
    if "\n" in s:
        s = s.replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


class Ids:
    def __init__(self):
        self.map = {}
        self.n = 0

    def get(self, key):
        eid = self.map.get(key)
        if eid is None:
            self.n += 1
            eid = f"e{self.n}"
            self.map[key] = eid
        return eid


def from_rows(rows, size, bundle=None, kb=False, ids=None, max_items=120, onscreen=True):
    W, H = (size or [402, 874])[:2]
    ids = ids or Ids()
    items, targets, seen, count = [], {}, set(), {}
    title = None
    n_rows = len(rows)
    anc_list = [None] * n_rows
    _interactive = INTERACTIVE
    _typed = TYPED
    _bars = BARS
    _containers = CONTAINERS_SHOWN
    _abbr = ABBR
    _dotted = DOTTED.fullmatch
    _lower_dotted = LOWER_DOTTED.fullmatch
    _cut_fn = _cut
    _id_get = ids.get

    def anc(i):
        cached = anc_list[i]
        if cached is not None:
            return cached
        p = rows[i][9]
        if p < 0:
            res = ((), False)
        else:
            pr = rows[p]
            pa, pb = anc_list[p] if p < i and anc_list[p] is not None else anc(p)
            pt = pr[0]
            pl = pr[6] or pr[8]
            out = pa + (pl,) if pl and pt in _interactive else pa
            res = (out, pb or pt in _bars)
        anc_list[i] = res
        return res

    for i, r in enumerate(rows):
        t, x, y, w, h, flags, label_full, value_full, ident, p = r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8], r[9]
        if not label_full and ident and ("." not in ident or not _dotted(ident)):
            label_full = ident
        if t == "NavigationBar" and label_full and not title and not label_full.startswith("_Tt"):
            title = _cut_fn(label_full, 60)
        if onscreen:
            if not (w > 1 and h > 1 and x + w > 0 and y + h > 0 and x < W and y < H):
                continue
        elif not (w > 1 and h > 1):
            continue
        enabled = not (flags & 1)
        if p < 0:
            a, in_bar = (), False
        else:
            pa_pb = anc_list[p] if p < i else None
            if pa_pb is not None:
                pa, pb = pa_pb
                pr = rows[p]
                pt = pr[0]
                pl = pr[6] or pr[8]
                a = pa + (pl,) if pl and pt in _interactive else pa
                in_bar = pb or pt in _bars
                anc_list[i] = (a, in_bar)
            else:
                a, in_bar = anc(i)
        keep = False
        if t in _interactive:
            keep = bool(label_full or value_full or t in _typed) if enabled else bool(label_full)
        elif t == "StaticText" and label_full and (not a or not any(label_full in s for s in a)):
            keep = True
        elif t in _containers and t != "NavigationBar":
            keep = True
        if keep and label_full and (label_full in a or (t != "StaticText" and "." in label_full and _lower_dotted(label_full))):
            keep = False
        if not keep:
            continue
        label = _cut_fn(label_full, 60) or None
        sig = (t, label, int(x), int(y))
        if sig in seen:
            continue
        seen.add(sig)
        k = (bundle, t, label_full, ident)
        c = count.get(k, 0) + 1
        count[k] = c
        eid = _id_get((bundle, t, label_full, ident, c))
        it = {"id": eid, "t": _abbr.get(t, t.lower()), "l": label}
        val = None
        if value_full and value_full != label_full:
            val = _cut_fn(value_full, 40)
            it["v"] = val
        if not enabled:
            it["off"] = 1
        focused = bool(flags & 2)
        if focused:
            it["focus"] = 1
        items.append(it)
        targets[eid] = {"x": x + w / 2, "y": y + h / 2, "type": t, "label": label, "rect": [x, y, w, h],
                        "ident": ident or None, "value": val, "full": label_full, "fv": value_full,
                        "focus": focused, "bar": in_bar or t in _bars}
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
