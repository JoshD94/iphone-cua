import json
import shutil
import sys
import tempfile
from pathlib import Path

from iphone_cua import phonemap
from iphone_cua.script import Runner
from lab import clock

results = []


def check(name, cond, detail=""):
    results.append(bool(cond))
    print(("PASS" if cond else "FAIL"), name, detail)


SCREENS = {
    "home": ["Settings", "Wi-Fi", "General", "Bluetooth"],
    "General": ["General", "About", "Software Update"],
    "About": ["About", "Name", "iOS Version"],
    "Wi-Fi": ["Wi-Fi", "Networks"],
    "Odd": ["Something", "Else"],
}
ROUTES = {"Wi-Fi": "Wi-Fi", "General": "General", "About": "About"}


class FakePhone:
    def __init__(self):
        self.screen = "home"
        self.calls = []
        self.last = {"targets": {}, "text": ""}
        self.detour = {}

    async def snapshot(self):
        self.last["targets"] = {f"e{i}": {"label": l, "type": "Button", "x": 10, "y": 300, "ident": None}
                                for i, l in enumerate(SCREENS[self.screen])}
        self.last["title"] = SCREENS[self.screen][0]
        self.last["text"] = f"title={self.screen}\n" + "\n".join(SCREENS[self.screen])
        self.calls.append("snapshot")
        return self.last["text"]

    async def act(self, op, args):
        self.calls.append(op)
        if op == "tap":
            lab = args.get("label")
            if lab not in SCREENS[self.screen]:
                raise KeyError(lab)
            self.screen = self.detour.get(lab, ROUTES.get(lab, self.screen))
        elif op == "open":
            self.screen = "home"
        elif op == "type":
            pass
        return "ok"


async def main():
    p = FakePhone()
    r = Runner(p.act, p.snapshot, p.last)
    out = await r.run([{"open": "Settings"}, {"tap": "General", "expect": "About"}, {"tap": "About"}, {"assert": "iOS Version"}])
    check("script runs 4 steps in one call", out["ok"] and len(out["steps"]) == 4, f"{out['ms']} ms")
    check("final screen returned", "iOS Version" in (out["screen"] or ""))
    p2 = FakePhone()
    r2 = Runner(p2.act, p2.snapshot, p2.last)
    out = await r2.run([{"open": "Settings"}, {"tap": "Wi-Fi"}, {"assert": "About"}, {"tap": "General"}])
    check("stops at first mismatch", not out["ok"] and out["failed_at"] == 2 and len(out["steps"]) == 3, out["steps"][-1]["error"])
    check("failure includes current screen", "Networks" in (out["screen"] or ""))
    p3 = FakePhone()
    SCREENS["home"].append("Send")
    out = await Runner(p3.act, p3.snapshot, p3.last).run([{"tap": "Send"}])
    check("risky tap refused", not out["ok"] and "refused" in out["steps"][0]["error"] and "tap" not in p3.calls)
    SCREENS["home"].remove("Send")
    p4 = FakePhone()
    out = await Runner(p4.act, p4.snapshot, p4.last).run([{"wait_for": "Nope", "timeout": 0.3}])
    check("wait_for times out cleanly", not out["ok"] and "never saw" in out["steps"][0]["error"])

    p5 = FakePhone()

    async def fast_act(op, args):
        await p5.act(op, args)
        p5.last["text"] = "app=Settings title=home\ne0 btn \"Settings\""
        p5.last["targets"] = {"e0": {"label": "Settings", "type": "Button", "x": 10, "y": 300, "ident": None}}
        p5.last["unread"] = True
        return "ok"

    out = await Runner(fast_act, p5.snapshot, p5.last).run([{"open": "Settings"}, {"snapshot": True}])
    check("trailing snapshot reuses fresh fast-mode screen without extra read", out["ok"] and p5.calls.count("snapshot") == 0)
    out2 = await Runner(fast_act, p5.snapshot, p5.last).run([{"open": "Settings"}, {"snapshot": True, "force": True}])
    check("forced snapshot still reads fresh screen", out2["ok"] and p5.calls.count("snapshot") == 1)
    p5.calls.clear()
    out3 = await Runner(fast_act, p5.snapshot, p5.last).run([
        {"open": "Settings", "expect": "Settings"},
        {"wait_for": "Settings"},
        {"wait_gone": "Nonexistent"},
    ])
    check("fast-mode expect/wait_for/wait_gone reuse fresh targets with zero extra snapshots",
          out3["ok"] and p5.calls.count("snapshot") == 0)

    tmp = Path(tempfile.mkdtemp())
    phonemap.MAP = tmp / "apps"
    pm = phonemap.PhoneMap()
    pm.save_app({"name": "Settings", "bundle": "com.apple.Preferences", "version": "1 (1)", "entry": "root"})
    pm.save_screen("com.apple.Preferences", {"name": "root", "anchors": ["Settings", "Wi-Fi", "General"], "elements": []})
    pm.save_routes("com.apple.Preferences", {
        "General > About": [{"tap": {"label": "General"}, "to": "General"}, {"tap": {"label": "About"}, "to": "General > About"}],
        "Wi-Fi": [{"tap": {"label": "Wi-Fi"}, "to": "Wi-Fi"}],
        "Bad": [{"tap": {"label": "Delete"}, "to": "x"}],
        "Search Nope": [{"type": "zzz", "into": "Search"}, {"tap": {"label": "Nope Result"}, "to": "x"}]})

    class Ctx:
        def __init__(self, ph, version="1 (1)"):
            self.ph, self.v = ph, version

        def bundle_for(self, n):
            return "com.apple.Preferences" if n.lower() == "settings" else None

        async def version(self, b):
            return self.v

        async def open(self, b):
            self.ph.screen = "home"

        async def snapshot(self):
            return await self.ph.snapshot()

        def targets(self):
            return self.ph.last["targets"]

        def title(self):
            return self.ph.last.get("title")

        def text(self):
            return self.ph.last["text"]

        async def go_root(self):
            self.ph.screen = "home"

        async def tap(self, label, ident, bars):
            if label not in SCREENS[self.ph.screen]:
                return False
            self.ph.screen = self.ph.detour.get(label, ROUTES.get(label, self.ph.screen))
            return True

        async def type(self, t, into):
            pass

    async def no_flush(force=False):
        return None
    pm.flush = no_flush
    ph = FakePhone()
    res = await phonemap.run_route(pm, Ctx(ph), "Settings", "General > About")
    check("route runs 2 hops with anchor checks", res["ok"] and len(res["steps"]) == 3 and ph.screen == "About", f"{res['ms']} ms")
    learned = json.loads((phonemap.MAP / "com.apple.Preferences/screens/general-about.json").read_text())
    check("route learns unseen screen structure", learned["anchors"] and learned.get("verified"))
    ph = FakePhone()
    ph.detour = {"General": "Odd"}
    try:
        await phonemap.run_route(pm, Ctx(ph), "Settings", "General > About")
        check("mismatch raises", False)
    except phonemap.RouteError as e:
        check("mismatch stops route and reports screen", "anchors" in str(e) and "Something" in str(e))
    gen = json.loads((phonemap.MAP / "com.apple.Preferences/screens/general.json").read_text())
    check("first mismatch stores a candidate, keeps old anchors", gen["candidate"]["anchors"] == ["Something", "Else"] and gen["anchors"][0] == "General")
    ph = FakePhone()
    ph.detour = {"General": "Odd"}
    try:
        await phonemap.run_route(pm, Ctx(ph), "Settings", "General > About")
    except phonemap.RouteError:
        pass
    gen = json.loads((phonemap.MAP / "com.apple.Preferences/screens/general.json").read_text())
    check("second identical mismatch promotes the re-learned screen", gen["anchors"] == ["Something", "Else"] and gen["mismatches"] == 2 and "candidate" not in gen)
    ph = FakePhone()
    try:
        await phonemap.run_route(pm, Ctx(ph), "Settings", "Bad")
        check("risky route refused", False)
    except phonemap.RouteError as e:
        check("risky route refused", "never automate" in str(e))
    root_before = (phonemap.MAP / "com.apple.Preferences/screens/root.json").read_text()
    ph = FakePhone()
    try:
        await phonemap.run_route(pm, Ctx(ph), "Settings", "Search Nope")
        check("missing result after typing raises", False)
    except phonemap.RouteError as e:
        check("missing result after typing leaves the entry screen's map alone",
              "after typing" in str(e) and (phonemap.MAP / "com.apple.Preferences/screens/root.json").read_text() == root_before)
    ph = FakePhone()
    res = await phonemap.run_route(pm, Ctx(ph, "2 (5)"), "Settings", "Wi-Fi")
    app = json.loads((phonemap.MAP / "com.apple.Preferences/app.json").read_text())
    check("version change invalidates map", app["version"] == "2 (5)" and app["invalidated_from"] == "1 (1)" and "invalidated" in json.dumps(res["steps"][0]))
    check("structural filter drops personal-looking labels",
          not phonemap.structural("joe@example.com") and not phonemap.structural("+1 555 123 4567") and phonemap.structural("Wi-Fi"))
    shutil.rmtree(tmp)
    print(f"{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)


clock.run(main())
