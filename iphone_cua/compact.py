import re
import xml.etree.ElementTree as ET

ABBR = {
    "Button": "btn", "Cell": "cell", "Switch": "switch", "TextField": "field", "SecureTextField": "secure",
    "SearchField": "search", "Link": "link", "Tab": "tab", "Slider": "slider", "SegmentedControl": "seg",
    "MenuItem": "menu", "PickerWheel": "picker", "Stepper": "stepper", "TextView": "textview", "Icon": "icon",
    "StaticText": "text", "Image": "img", "NavigationBar": "nav", "Alert": "alert", "Sheet": "sheet",
    "Toggle": "toggle", "Key": "key", "PageIndicator": "pages", "TabBar": "tabbar", "Keyboard": "keyboard",
}
INTERACTIVE = frozenset(("Button", "Cell", "Switch", "TextField", "SecureTextField", "SearchField", "Link", "Tab", "Slider",
                         "SegmentedControl", "MenuItem", "PickerWheel", "Stepper", "TextView", "Icon", "Toggle", "PageIndicator", "Key"))
CONTAINERS_SHOWN = frozenset(("NavigationBar", "Alert", "Sheet"))
_TYPED = frozenset(("TextField", "SearchField", "SecureTextField", "TextView", "Switch"))
_FALSE_VIS = frozenset(("0", "False", "false", False, 0))
_LOWER_DOTTED = re.compile(r"[a-z][a-z0-9]*(\.[a-z0-9]+)+")
_RECT_NUM = re.compile(r"-?[\d.]+")


def from_xml(xml):
    _float = float

    def conv(n):
        a = n.attrib
        t = a.get("type", n.tag)
        if t.startswith("XCUIElementType"):
            t = t[15:]
        d = {"type": t, "label": a.get("label"), "name": a.get("name"),
             "value": a.get("value"), "isEnabled": "0" if a.get("enabled") == "false" else "1",
             "rect": {"x": _float(a.get("x", 0)), "y": _float(a.get("y", 0)),
                      "width": _float(a.get("width", 0)), "height": _float(a.get("height", 0))},
             "children": [conv(c) for c in n]}
        bid = a.get("bundleId")
        if bid is not None:
            d["bundleId"] = bid
        return d
    return conv(ET.fromstring(xml.encode() if isinstance(xml, str) else xml))


def _rect(e):
    r = e.get("rect")
    if isinstance(r, dict):
        return r["x"], r["y"], r["width"], r["height"]
    f = e.get("frame") or ""
    m = _RECT_NUM.findall(f)
    return tuple(float(x) for x in m[:4]) if len(m) >= 4 else (0, 0, 0, 0)


def _txt(v, n=60):
    if v is None:
        return None
    s = v if isinstance(v, str) else str(v)
    s = s.strip()
    if "\n" in s:
        s = s.replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


def _vis(e, W, H):
    if e.get("isVisible", "1") in _FALSE_VIS:
        return False
    x, y, w, h = _rect(e)
    return w > 1 and h > 1 and x + w > 0 and y + h > 0 and x < W and y < H


def compact(src, max_items=120, text=True, onscreen=True):
    root = src
    W, H = _rect(root)[2] or 402, _rect(root)[3] or 874
    items, targets, seen = [], {}, set()
    keyboard = [False]
    title = [None]
    _interactive = INTERACTIVE
    _typed = _TYPED
    _containers = CONTAINERS_SHOWN
    _abbr = ABBR
    _false_vis = _FALSE_VIS
    _lower_dotted = _LOWER_DOTTED.fullmatch
    _txt_fn = _txt
    _rect_fn = _rect

    def walk(e, anc=()):
        t = e.get("type") or ""
        if t == "Keyboard":
            keyboard[0] = True
            return
        raw_label = e.get("label")
        raw_name = e.get("name")
        label = _txt_fn(raw_label or raw_name)
        if t == "NavigationBar" and label and not title[0] and not label.startswith("_Tt"):
            title[0] = label
        x, y, w, h = _rect_fn(e)
        if onscreen:
            vis = (e.get("isVisible", "1") not in _false_vis and w > 1 and h > 1 and x + w > 0 and y + h > 0 and x < W and y < H)
        else:
            vis = w > 1 and h > 1
        keep = False
        value = None
        en = e.get("isEnabled", "1")
        disabled = en == "0" or en == 0
        if vis:
            value = _txt_fn(e.get("value"), 40)
            if t in _interactive:
                if not disabled:
                    keep = bool(label or value or t in _typed)
                else:
                    keep = bool(label)
            elif text and t == "StaticText" and label and (not anc or not any(label in a for a in anc)):
                keep = True
            elif t == "Image" and label and str(e.get("isAccessible", "0")) == "1":
                keep = True
            elif t in _containers and t != "NavigationBar":
                keep = True
        if keep and label and (label in anc or (t != "StaticText" and "." in label and _lower_dotted(label))):
            keep = False
        if keep:
            sig = (t, label, int(x), int(y))
            if sig not in seen:
                seen.add(sig)
                eid = f"e{len(items) + 1}"
                it = {"id": eid, "t": _abbr.get(t, t.lower()), "l": label}
                if value is not None and value != label:
                    it["v"] = value
                if disabled:
                    it["off"] = 1
                items.append(it)
                ident = raw_name if raw_name and raw_name != raw_label else None
                targets[eid] = {"x": x + w / 2, "y": y + h / 2, "type": t, "label": label, "rect": [x, y, w, h],
                                "ident": ident, "value": value}
        if t == "Icon":
            return
        children = e.get("children")
        if children:
            sub = anc + (label,) if label and t in _interactive else anc
            for c in children:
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
