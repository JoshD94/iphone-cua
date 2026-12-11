import re
import xml.etree.ElementTree as ET

ABBR = {
    "Button": "btn", "Cell": "cell", "Switch": "switch", "TextField": "field", "SecureTextField": "secure",
    "SearchField": "search", "Link": "link", "Tab": "tab", "Slider": "slider", "SegmentedControl": "seg",
    "MenuItem": "menu", "PickerWheel": "picker", "Stepper": "stepper", "TextView": "textview", "Icon": "icon",
    "StaticText": "text", "Image": "img", "NavigationBar": "nav", "Alert": "alert", "Sheet": "sheet",
    "Toggle": "toggle", "Key": "key", "PageIndicator": "pages", "TabBar": "tabbar", "Keyboard": "keyboard",
}
INTERACTIVE = {"Button", "Cell", "Switch", "TextField", "SecureTextField", "SearchField", "Link", "Tab", "Slider",
               "SegmentedControl", "MenuItem", "PickerWheel", "Stepper", "TextView", "Icon", "Toggle", "PageIndicator", "Key"}
CONTAINERS_SHOWN = {"NavigationBar", "Alert", "Sheet"}


def from_xml(xml):
    def conv(n):
        a = n.attrib
        d = {"type": a.get("type", n.tag).replace("XCUIElementType", ""), "label": a.get("label"), "name": a.get("name"),
             "value": a.get("value"), "isEnabled": "0" if a.get("enabled") == "false" else "1",
             "rect": {"x": float(a.get("x", 0)), "y": float(a.get("y", 0)),
                      "width": float(a.get("width", 0)), "height": float(a.get("height", 0))},
             "children": [conv(c) for c in n]}
        if "bundleId" in a:
            d["bundleId"] = a["bundleId"]
        return d
    return conv(ET.fromstring(xml.encode() if isinstance(xml, str) else xml))


def _rect(e):
    r = e.get("rect")
    if isinstance(r, dict):
        return r["x"], r["y"], r["width"], r["height"]
    f = e.get("frame") or ""
    m = re.findall(r"-?[\d.]+", f)
    return tuple(float(x) for x in m[:4]) if len(m) >= 4 else (0, 0, 0, 0)


def _txt(v, n=60):
    if v is None:
        return None
    s = str(v).strip().replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


def _vis(e, W, H):
    if str(e.get("isVisible", "1")) in ("0", "False", "false"):
        return False
    x, y, w, h = _rect(e)
    return w > 1 and h > 1 and x + w > 0 and y + h > 0 and x < W and y < H


def compact(src, max_items=120, text=True, onscreen=True):
    root = src
    W, H = _rect(root)[2] or 402, _rect(root)[3] or 874
    items, targets, seen = [], {}, set()
    keyboard = [False]
    title = [None]

    def walk(e, anc=()):
        t = e.get("type") or ""
        label = _txt(e.get("label") or e.get("name"))
        value = _txt(e.get("value"), 40)
        if t == "Keyboard":
            keyboard[0] = True
            return
        if t == "NavigationBar" and label and not title[0] and not label.startswith("_Tt"):
            title[0] = label
        vis = _vis(e, W, H) if onscreen else _rect(e)[2] > 1 and _rect(e)[3] > 1
        keep = False
        if vis:
            if t in INTERACTIVE and str(e.get("isEnabled", "1")) not in ("0",):
                keep = bool(label or value or t in ("TextField", "SearchField", "SecureTextField", "TextView", "Switch"))
            elif t in INTERACTIVE:
                keep = bool(label)
            elif text and t == "StaticText" and label and not any(label in a for a in anc):
                keep = True
            elif t == "Image" and label and str(e.get("isAccessible", "0")) == "1":
                keep = True
            elif t in CONTAINERS_SHOWN and t != "NavigationBar":
                keep = True
        if keep and label and (label in anc or (re.fullmatch(r"[a-z][a-z0-9]*(\.[a-z0-9]+)+", label) and t != "StaticText")):
            keep = False
        if keep:
            x, y, w, h = _rect(e)
            sig = (t, label, int(x), int(y))
            if sig not in seen:
                seen.add(sig)
                eid = f"e{len(items) + 1}"
                it = {"id": eid, "t": ABBR.get(t, t.lower()), "l": label}
                if value is not None and value != label:
                    it["v"] = value
                if str(e.get("isEnabled", "1")) == "0":
                    it["off"] = 1
                items.append(it)
                ident = e.get("name") if e.get("name") and e.get("name") != e.get("label") else None
                targets[eid] = {"x": x + w / 2, "y": y + h / 2, "type": t, "label": label, "rect": [x, y, w, h],
                                "ident": ident, "value": value}
        if t == "Icon":
            return
        sub = anc + ((label,) if label and t in INTERACTIVE else ())
        for c in e.get("children") or []:
            walk(c, sub)

    walk(root)
    truncated = len(items) > max_items
    return {"title": title[0], "items": items[:max_items], "keyboard": keyboard[0], "truncated": truncated,
            "size": [W, H]}, targets


def render(snap, app=None):
    head = f"app={app or '?'} title={snap['title'] or '-'}" + (" keyboard=up" if snap["keyboard"] else "")
    lines = [head]
    for it in snap["items"]:
        s = f"{it['id']} {it['t']}"
        if it.get("l"):
            s += f' "{it["l"]}"'
        if "v" in it:
            s += f" ={it['v']}"
        if it.get("off"):
            s += " (disabled)"
        lines.append(s)
    if snap["truncated"]:
        lines.append("… more items; use find or scroll")
    return "\n".join(lines)
