from iphone_cua.screen import Ids, from_rows, render, render_diff

results = []


def check(name, cond):
    results.append(cond)
    print(("PASS " if cond else "FAIL ") + name)


def row(t, y, label, value="", ident="", flags=0, parent=-1, x=16, w=370, h=52):
    return [t, x, y, w, h, flags, label, value, ident, parent]


root = [row("NavigationBar", 62, "Settings"), row("Button", 200, "General", ident="com.apple.settings.general"),
        row("Button", 252, "Accessibility"), row("Button", 304, "close", w=38, h=38), row("Button", 356, "chevron.right"),
        row("SearchField", 808, "Search", flags=2, value="Search")]
ids = Ids()
snap, targets = from_rows(root, [402, 874], "com.apple.Preferences", False, ids)
labels = [t["label"] for t in targets.values()]
check("plain lowercase labels stay (close)", "close" in labels)
check("dotted symbol names are dropped", "chevron.right" not in labels)
again, t2 = from_rows(root, [402, 874], "com.apple.Preferences", False, ids)
check("ids are stable across reads", list(t2) == list(targets))
check("same screen diffs to (no change)", render_diff(snap, again, "Settings", "Settings").endswith("(no change)"))
moved = root[:2] + [row("Switch", 252, "Accessibility", value="1")] + root[3:]
snap3, _ = from_rows(moved, [402, 874], "com.apple.Preferences", False, ids)
d = render_diff(snap, snap3, "Settings", "Settings")
check("a small change is sent as a diff", d.startswith("app=Settings") and "rest as before" in d and len(d) < len(render(snap3, "Settings")))
other = [row("NavigationBar", 62, "General"), row("Button", 200, "About")]
snap4, _ = from_rows(other, [402, 874], "com.apple.Preferences", False, ids)
check("a new screen is sent in full", "(changed" not in render_diff(snap, snap4, "Settings", "Settings"))
print(f"screen tests: {sum(results)}/{len(results)} passed")
if not all(results):
    raise SystemExit(1)
