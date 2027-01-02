import asyncio
import json
import os
import pathlib
import tempfile
import time

from iphone_cua import daemon as d
from iphone_cua import gate as gmod
from iphone_cua import wda as wmod
from iphone_cua.config import Config

ROOT = pathlib.Path(__file__).resolve().parent.parent
results = []


def check(name, cond):
    cond = bool(cond)
    results.append(cond)
    print(("PASS " if cond else "FAIL ") + name)


def row(t, y, label, ident="", x=16, w=370, h=52):
    return [t, x, y, w, h, 0, label, "", ident, -1]


ROOT_ROWS = [row("NavigationBar", 62, "Settings"), row("Button", 200, "General"), row("Button", 252, "Privacy & Security")]
GENERAL = [row("NavigationBar", 62, "General"), row("Button", 62, "Settings", ident="BackButton", w=44, h=44), row("Button", 200, "About")]
GENERAL_MOVED = GENERAL[:2] + [row("Button", 400, "About")]


def look(rows, why="stable", bundle="com.apple.Preferences"):
    title = next((r[6] for r in rows if r[0] == "NavigationBar"), "")
    return {"rows": rows, "bundle": bundle, "size": [402, 874], "sig": str(hash(str(rows))), "head": f"{bundle}|{title}",
            "why": why, "tl": "0+30c", "t": {"ax": 30, "total": 40}}


class Fake:
    def __init__(self):
        self.log = []
        self.screens = []

    async def cua(self, body, timeout=30):
        self.log.append(("cua", dict(body), time.monotonic()))
        await asyncio.sleep(0.01)
        return self.screens.pop(0)

    async def tap(self, x, y):
        self.log.append(("tap", (round(x), round(y)), time.monotonic()))
        await asyncio.sleep(0.02)
        return "hid"

    async def drag(self, *a, **k):
        self.log.append(("drag", a, time.monotonic(), k))
        await asyncio.sleep(0.02)


async def main():
    f = Fake()
    d.phone.allowed = lambda: True
    d.phone.wda.cua = f.cua
    d.phone.wda.has_cua = True
    d.phone.smart_tap = f.tap
    d.phone.drag_pt = f.drag

    async def ready(need_runner=True):
        return None
    d.ensure_ready = ready
    d.cfg.fast, d.cfg.tap_via = True, "hid"
    d.cfg.nav_settle_s, d.cfg.switch_settle_s, d.cfg.tap_first_s = 0.15, 0.15, 0.1

    f.screens = [look(ROOT_ROWS)]
    await d.snapshot()
    f.log.clear()
    f.screens = [look(GENERAL, why="nav")]
    out = await d.act("tap", {"label": "General"})
    kinds = [k for k, *_ in f.log]
    body = next(x[1] for x in f.log if x[0] == "cua")
    check("tap: the screen watch is sent while the HID tap is still pressing, not after it",
          sorted(kinds) == ["cua", "tap"] and abs(f.log[1][2] - f.log[0][2]) < 0.015)
    check("tap: the watch waits for a new title or a held change, after touch-up",
          body.get("until") == "change" and body.get("first") == 0.1 and body.get("head") == "com.apple.Preferences|Settings" and body.get("prev"))
    check("tap: the reply is the new screen", out.startswith("app=Settings title=General"))
    check("a reply taken mid-transition marks the screen unsettled", d.last["calm_at"] > time.monotonic())

    f.log.clear()
    t0 = time.monotonic()
    f.screens = [look(GENERAL_MOVED), look(ROOT_ROWS, why="nav")]
    await d.act("tap", {"label": "About"})
    first = f.log[0]
    tap = next(x for x in f.log if x[0] == "tap")
    check("a tap right after a transition waits it out and reads the screen once more first",
          first[0] == "cua" and first[1].get("wait") == 0 and first[2] - t0 >= 0.12)
    check("that tap uses the fresh position, not the mid-transition one", tap[1] == (201, 426))

    await asyncio.sleep(0.01)
    f.log.clear()
    f.screens = [look(ROOT_ROWS)]
    await asyncio.sleep(0.2)
    check("with think time the background read refreshes the screen, so the next step pays nothing",
          [k for k, *_ in f.log] == ["cua"] and f.log[0][1].get("wait") == 0 and not d.last["calm_at"])

    f.log.clear()
    f.screens = [look(ROOT_ROWS, why="timeout")]
    await d.drag_fast(200, 700, 200, 320, 0.3)
    cua_ev = next(x for x in f.log if x[0] == "cua")
    drag_ev = next(x for x in f.log if x[0] == "drag")
    check("scroll: one read scheduled alongside the drag for right after lift (no 2 s settle watch)",
          sorted(k for k, *_ in f.log) == ["cua", "drag"] and cua_ev[1].get("wait") == 0
          and cua_ev[1].get("first") == round(0.3 + d.cfg.drag_hold_s + d.cfg.scroll_read_s, 3))
    check("scroll: cubic ease-out drag uses short hold (zero fling on phone)",
          drag_ev[1][4] == 0.3 and drag_ev[3].get("hold") == d.cfg.drag_hold_s)

    class Dig:
        def __init__(self):
            self.ev = []

        async def send_digitizer(self, x, y, kind):
            self.ev.append(kind)

    dig = Dig()

    async def hid():
        return dig
    d.phone.hid = hid
    await d.phone._drag(0.5, 0.8, 0.5, 0.3, 0.02, 0.15, steps=2)
    check("HID drag rests the whole hold (0.15 s = 3 rests, not 2)", len(dig.ev) - 4 == 3)

    d.last["calm_at"] = time.monotonic() + 5
    f.log.clear()
    f.screens = [look(ROOT_ROWS, why="timeout")]
    await d.act("swipe", {"dir": "up"})
    check("a swipe (fixed points, no targets) does not wait out a transition first, like main",
          sorted(k for k, *_ in f.log) == ["cua", "drag"] and not d.last["calm_at"])

    for why, settles in (("stable", False), ("timeout", True)):
        d.last["calm_at"] = 0.0
        f.screens = [look(ROOT_ROWS, why=why)]
        await d.cua({"do": "open", "bundle": "com.apple.Preferences"})
        check(f"open replying '{why}' {'waits out' if settles else 'skips'} the settle read before the next tap", bool(d.last["calm_at"]) == settles)
    t = d.confirm["task"]
    if t:
        t.cancel()

    top = [row("NavigationBar", 62, "Settings"), row("Button", 200, "General")]
    low = [row("NavigationBar", 62, "Settings"), row("Button", 300, "General"), row("Button", 500, "Privacy & Security")]
    privacy = [row("NavigationBar", 62, "Privacy & Security"), row("Button", 62, "Settings", ident="BackButton", w=44, h=44)]
    switched = low[:2] + [[*low[2][:7], "1", *low[2][8:]]]
    for name, after, taps in (("a tap that changed nothing right after a find-scroll is sent once more", low, 2),
                              ("a tap that changed something (a switch) is never repeated", switched, 1)):
        d.last["calm_at"] = 0.0
        f.screens = [look(top)]
        await d.snapshot()
        f.log.clear()
        f.screens = [look(low, why="settled"), look(after, why="stable"), look(privacy, why="nav")]
        await d.act("tap", {"label": "Privacy & Security"})
        scroll = next(x[1] for x in f.log if x[0] == "cua" and x[1].get("until") == "settle")
        tapped = [x[1] for x in f.log if x[0] == "tap"]
        check(name, len(tapped) == taps and tapped == [(201, 526)] * taps)
        f.screens.clear()
        d.last["calm_at"] = 0.0
        t = d.confirm["task"]
        if t:
            t.cancel()
    check("find: its scrolls wait until the list holds still before the tap (a tap on a moving list only stops it)",
          scroll.get("until") == "settle" and scroll.get("same_reads") == 2
          and scroll.get("first") == round(d.cfg.drag_dur_s + d.cfg.drag_hold_s + d.cfg.scroll_read_s, 3))
    f.screens = [look(low)]
    await d.snapshot()
    f.log.clear()
    f.screens = [look(low, why="stable")]
    await d.act("tap", {"label": "Privacy & Security"})
    check("a tap on a target already on screen is never repeated", sorted(k for k, *_ in f.log) == ["cua", "tap"])

    src = (ROOT / "lab/proof_daemon.py").read_text()
    check("proof daemon hand-back never stops, kills or launches the live daemon's runner",
          "D.phone.stop_runner = no_stop" in src and "D.phone.start_runner = no_launch" in src and "disconnect()" not in src
          and "runner_idle_s = 0" in src)
    check("installing over the tunnel leaves the runner running", "phone.disconnect()" not in (ROOT / "lab/install_app.py").read_text())
    runner = (ROOT / "runner/CUACommands.m").read_text()
    check("runner reads are spaced (no 15 ms busy polling)", "CUASpin(0.015" not in runner and "steadyGap" in runner)

    tab_rows = [row("NavigationBar", 62, "Home"), row("Tab", 796, "Me", x=300, w=80, h=52)]
    f.screens = [look(tab_rows)]
    await d.snapshot()
    f.log.clear()
    pt = await d.reveal("Me")
    check("reveal: on-screen Tab in bottom bar returns immediately with 0 scrolls", pt == (340.0, 822.0) and not f.log)

    fixed_btn = [row("NavigationBar", 62, "Home"), row("Button", 796, "Next", x=300, w=80, h=52)]
    f.screens = [look(fixed_btn)]
    await d.snapshot()
    f.log.clear()
    f.screens = [look(fixed_btn, why="settled")] * 12
    pt = await d.reveal("Next")
    drags_used = sum(1 for k, *_ in f.log if k == "drag")
    check("reveal: fixed bottom-bar button stops after 1 scroll instead of looping 12x", pt == (340.0, 822.0) and drags_used == 1)
    f.screens.clear()

    login_a = [row("NavigationBar", 62, "Sign In"), row("StaticText", 120, "6:25"), row("TextField", 260, "Username"),
               row("SecureTextField", 330, "Password"), row("Button", 420, "Sign in")]
    login_b = [row("NavigationBar", 62, "Sign In"), row("StaticText", 120, "6:26"), row("TextField", 260, "Username"),
               row("SecureTextField", 330, "Password"), row("Button", 420, "Sign in")]
    f.screens = [look(login_a)]
    await d.snapshot()
    f.log.clear()
    f.screens = [look(login_b, why="settled"), look(login_a, why="settled"), look(login_b, why="settled"), look(login_a, why="settled")] * 3
    pt = await d.reveal("Face ID")
    drags_used = sum(1 for k, *_ in f.log if k == "drag")
    check("reveal: missing target on non-scrollable screen with ticking clock stops early", pt is None and drags_used <= 3)
    f.screens.clear()

    msg_field = [row("NavigationBar", 62, "Chat"), [row("TextField", 780, "Message")[0], 16, 780, 300, 44, 2, "Message", "hello", "", -1], row("Button", 780, "Send", x=340, w=50, h=44)]
    msg_kb = [row("NavigationBar", 62, "Chat"), [row("TextField", 510, "Message")[0], 16, 510, 300, 44, 2, "Message", "hello", "", -1], row("Button", 510, "Send", x=340, w=50, h=44)]
    d.last["calm_at"] = 0.0
    d.last["snap"] = {"keyboard": True, "items": []}
    f.screens = [{**look(msg_field, why="stable", bundle="com.apple.MobileSMS"), "kb": False, "t": {"before": ""}}]
    await d.op_type_fast({"text": "hello"})
    check("type: keyboard state flip marks screen unsettled so next tap refreshes coordinates", d.last["calm_at"] > time.monotonic())
    f.log.clear()
    f.screens = [{**look(msg_kb, why="stable", bundle="com.apple.MobileSMS"), "kb": True}, {**look(msg_kb, why="stable", bundle="com.apple.MobileSMS"), "kb": True}]
    await d.act("tap", {"label": "Send"})
    tap_pt = next(x[1] for x in f.log if x[0] == "tap")
    check("type->tap: refreshed coordinates hit moved Send button", tap_pt == (365, 532))
    d.last["calm_at"] = 0.0
    t = d.confirm["task"]
    if t:
        t.cancel()

    d.metrics.clear()
    d.metrics.append({"op": "test", "ms": 1})
    req_fake = type("Req", (), {"client": type("Cli", (), {"host": "127.0.0.1"})()})()
    mresp = await d.api_metrics(req_fake)
    check("api_metrics serializes deque cleanly without TypeError", mresp.status_code == 200 and json.loads(mresp.body) == [{"op": "test", "ms": 1}])

    ping_calls = [0]

    async def count_ping():
        ping_calls[0] += 1
        return False

    orig_alive, orig_req_c = d.phone.runner_alive, d.cfg.require_consent
    d.phone.runner_alive = count_ping
    d.cfg.require_consent = True
    d.gate.session = None
    d.phone.wda.base = None
    d.phone.runner_task = None
    st_idle = await d.status_payload()
    d.phone.runner_alive, d.cfg.require_consent = orig_alive, orig_req_c
    check("status_payload skips live WDA probe when idle with no consent or runner", st_idle["runner"] is False and ping_calls[0] == 0)

    ping_calls[0] = 0
    d.phone.runner_alive = count_ping
    d.phone.wda.base = "http://192.0.2.10:8100"
    d.phone.wda.ok_at = time.time()
    st_warm = await d.status_payload()
    d.phone.runner_alive = orig_alive
    d.phone.wda.base = None
    d.phone.wda.ok_at = 0.0
    check("status_payload uses cached runner state when wda.ok_at is fresh", st_warm["runner"] is True and ping_calls[0] == 0)

    d.last["calm_at"] = 0.0
    f.screens = [{**look(GENERAL, why="nav"), "t": {"ax": 300, "total": 400}}]
    await d.cua({"do": "look", "wait": 0})
    check("already-settled nav reply (>=340ms, not moving) does not trigger redundant calm wait", d.last["calm_at"] == 0.0)

    f.screens = [look(GENERAL, why="nav")]
    await d.cua({"do": "look", "wait": 0})
    f.log.clear()
    f.screens = [look(ROOT_ROWS, why="nav")]
    await d.act("back", {})
    cua_calls = [x for x in f.log if x[0] == "cua"]
    check("back with visible BackButton taps immediately without redundant calm look", len(cua_calls) == 1)
    d.last["calm_at"] = 0.0
    if d.confirm["task"]:
        d.confirm["task"].cancel()

    hidden_row = [
        ["NavigationBar", 0, 50, 402, 44, 0, "Settings", "", "", -1],
        ["Button", 16, 20, 370, 44, 0, "General", "", "", -1],
    ]
    safe_row = [
        ["NavigationBar", 0, 50, 402, 44, 0, "Settings", "", "", -1],
        ["Button", 16, 260, 370, 44, 0, "General", "", "", -1],
    ]
    f.screens = [look(hidden_row, why="stable"), look(safe_row, why="settled"), look(GENERAL, why="nav")]
    await d.cua({"do": "look", "wait": 0})
    f.log.clear()
    await d.act("tap", {"label": "General"})
    taps = [x for x in f.log if x[0] == "tap"]
    drags = [x for x in f.log if x[0] == "drag"]
    check("tap on cell under Dynamic Island / NavBar scrolls into safe band before tapping", len(drags) >= 1 and bool(taps) and taps[-1][2] > 104)
    d.last["calm_at"] = 0.0
    if d.confirm["task"]:
        d.confirm["task"].cancel()

    wcfg = Config()
    wcfg.transport = "rp"
    wcfg.wda_bind_ip = "192.0.2.10"
    wcfg.wda_hosts = ["192.0.2.10", "192.0.2.20"]
    w = wmod.Wda(wcfg)
    probed = []

    async def fake_probe(h, timeout=0.8):
        probed.append(h)
        return h if "192.0.2.10" in h else None

    w._probe = fake_probe
    ok_ping = await w._ping()
    await w.client.aclose()
    check("wda._ping under rp transport probes only wda_bind_ip (skips dead LAN IP)", ok_ping and probed == ["http://192.0.2.10:8100"])

    w2cfg = Config()
    w2cfg.transport = "lan"
    w2cfg.wda_bind_ip = "192.0.2.10"
    w2cfg.wda_hosts = ["192.0.2.10", "192.0.2.20"]
    w2 = wmod.Wda(w2cfg)
    slow_done = [False]

    async def fake_probe_race(h, timeout=0.8):
        if "192.0.2.10" in h:
            return h
        try:
            await asyncio.sleep(5)
        finally:
            slow_done[0] = True
        return None

    w2._probe = fake_probe_race
    ok_race = await w2._ping()
    await w2.client.aclose()
    check("wda._ping FIRST_COMPLETED cancels and awaits losing probe tasks", ok_race and slow_done[0])

    f.log.clear()
    d.phone.rsd = object()
    d.cfg.transport = "rp"

    async def fail_launch(b):
        raise RuntimeError("CoreDeviceError code 10002")

    orig_launch = d.phone.launch_app
    d.phone.launch_app = fail_launch
    f.screens = [look(ROOT_ROWS, why="stable"), look(ROOT_ROWS, why="stable")]
    try:
        await d.activate("com.apple.Preferences")
    finally:
        d.phone.launch_app = orig_launch
        d.phone.rsd = None
        if d.confirm["task"]:
            d.confirm["task"].cancel()
    check("activate falls back to runner open when CoreDevice launch fails", any(k == "cua" and b.get("do") == "open" for k, b, *_ in f.log))

    tmp = pathlib.Path(tempfile.mkdtemp())
    orig_gate, orig_start, orig_awake = d.gate, d.phone.start_runner, d.awake
    orig_env = os.environ.pop("IPHONE_CUA_TEST", None)
    prewarm_ran = [0]

    async def fake_start():
        prewarm_ran[0] += 1
        await asyncio.sleep(0.03)
        d.phone.wda.base = "http://192.0.2.10:8100"
        d.phone.wda.ok_at = time.time()
        return {"runner": "up"}

    try:
        d.phone.start_runner = fake_start
        d.awake = lambda on: None
        d.phone.wda.base = None
        d.phone.wda.ok_at = 0.0
        d.gate = gmod.Gate(on_start=d._spawn_start)
        d.gate.path = tmp / "gate.json"
        d.gate.apns.cfg = None
        await d.gate.activate({"id": "pw1", "agent": "t", "reason": "t"}, time.time() + 60)
        await asyncio.sleep(0.06)
        check("consent approval pre-warms runner in background before first action", prewarm_ran[0] == 1 and d.phone.wda.base is not None)

        prewarm_entered = asyncio.Event()
        prewarm_release = asyncio.Event()
        act_ran = [0]

        async def slow_start():
            prewarm_entered.set()
            await prewarm_release.wait()
            return {"runner": "up"}

        orig_act_fn, orig_req_flag = d.act, d.cfg.require_consent
        d.phone.start_runner = slow_start
        d.phone.wda.base = None
        d.phone.wda.ok_at = 0.0
        d.cfg.require_consent = True

        async def count_act(op, args):
            act_ran[0] += 1
            return "ran"

        d.act = count_act
        d.gate = gmod.Gate(on_start=d._spawn_start, on_end=d._spawn_end)
        d.gate.path = tmp / "gate2.json"
        d.gate.apns.cfg = None
        await d.gate.activate({"id": "pw2", "agent": "t", "reason": "t"}, time.time() + 60)
        await asyncio.wait_for(prewarm_entered.wait(), 1.0)
        check("prewarm holds act_lock while starting runner", d.act_lock.locked())

        class ActReq:
            client = type("Cli", (), {"host": "127.0.0.1"})()

            async def body(self):
                return json.dumps({"op": "snapshot", "args": {}}).encode()

        act_task = asyncio.create_task(d.api_act(ActReq()))
        await asyncio.sleep(0.02)
        await d.gate.stop("revoked mid-prewarm", via="app")
        resp = await asyncio.wait_for(act_task, 1.0)
        await asyncio.sleep(0.02)
        d.act, d.cfg.require_consent = orig_act_fn, orig_req_flag
        check("consent revoke mid-prewarm rejects queued /act with 403 and never runs act",
              resp.status_code == 403 and act_ran[0] == 0)
    finally:
        if d.prewarm["task"] and not d.prewarm["task"].done():
            d.prewarm["task"].cancel()
        d.prewarm["task"] = None
        if d.keepalive["task"] and not d.keepalive["task"].done():
            d.keepalive["task"].cancel()
        d.keepalive["task"] = None
        d.gate, d.phone.start_runner, d.awake = orig_gate, orig_start, orig_awake
        if orig_env is not None:
            os.environ["IPHONE_CUA_TEST"] = orig_env

    d.ax_ms_by_app["com.atebits.Tweetie2"] = 1200.0
    d.last["app"] = "com.atebits.Tweetie2"
    orig_ocr = d.quiet.ocr
    orig_sc = d.phone.screenshot
    orig_grab = d.phone.wda.grab_mjpeg
    ocr_calls = []
    pages_ocr = [
        {"w": 402, "h": 874, "items": [{"t": "Elon Musk", "c": 0.99, "x": 0.1, "y": 0.3, "w": 0.5, "h": 0.04}]},
        {"w": 402, "h": 874, "items": [{"t": "Sam Altman talks AGI", "c": 0.99, "x": 0.1, "y": 0.4, "w": 0.7, "h": 0.04}]},
    ]

    async def fake_ocr(img, fast=False):
        ocr_calls.append(fast)
        return pages_ocr[min(len(ocr_calls) - 1, len(pages_ocr) - 1)]

    async def fake_sc():
        return b"\xff\xd8\xff\xd9"

    async def fake_grab():
        return b"\xff\xd8\xff\xd9"

    d.quiet.ocr = fake_ocr
    d.phone.screenshot = fake_sc
    d.phone.wda.grab_mjpeg = fake_grab
    d.phone.wda.base = None
    f.log.clear()
    try:
        out_read = await d.op_read({"until": "sam altman|altman", "max_pages": 5})
        check("op_read auto-switches to Vision --fast on slow-AX apps and stops on match",
              "(matched until)" in out_read and len(ocr_calls) == 2 and all(ocr_calls) and not any(x[0] == "cua" for x in f.log))
        f.log.clear()
        ocr_calls.clear()
        sw_out = await d.act("swipe", {"dir": "up"})
        check("swipe on slow-AX app uses Vision --fast without blocking on AX",
              "(vision-fast)" in sw_out and ocr_calls == [True] and not any(x[0] == "cua" for x in f.log))
    finally:
        d.quiet.ocr = orig_ocr
        d.phone.screenshot = orig_sc
        d.phone.wda.grab_mjpeg = orig_grab
        d.ax_ms_by_app.pop("com.atebits.Tweetie2", None)

    print(f"fast path tests: {sum(results)}/{len(results)} passed")
    if not all(results):
        raise SystemExit(1)


asyncio.run(main())
