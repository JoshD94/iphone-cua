import ast
import asyncio
import pathlib
import time

from iphone_cua import phone as pmod
from iphone_cua.config import Config
from lab import clock

ROOT = pathlib.Path(__file__).resolve().parent.parent
results = []
killed = []


def check(name, cond):
    results.append((name, cond))
    print(("PASS " if cond else "FAIL ") + name)


class FakeHid:
    def __init__(self, stall=None):
        self.events = []
        self.stall = stall

    async def send_digitizer(self, x, y, kind, **kw):
        self.events.append(("touch", kind))
        if self.stall == ("touch", kind):
            await asyncio.sleep(10)

    async def send_button(self, page, code, state):
        self.events.append(("button", page, code, state))
        if self.stall == ("button", state):
            await asyncio.sleep(10)


class FakeDvt:
    def __init__(self, rsd):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class FakePc(FakeDvt):
    async def kill(self, pid):
        killed.append(pid)


def phone_with(hid):
    ph = pmod.Phone(Config())

    async def get_hid():
        return hid
    ph.hid = get_hid
    return ph


def held(events):
    down = {}
    for e in events:
        if e[0] == "touch":
            down["touch"] = e[1] in (pmod.DIGITIZER_EVENT_START, pmod.DIGITIZER_EVENT_POSITION)
        else:
            down[e[1:3]] = e[3] == pmod.HID_BUTTON_STATE_DOWN
    return [k for k, v in down.items() if v]


async def cancel_mid(coro, after=0.02):
    t = asyncio.create_task(coro)
    await asyncio.sleep(after)
    t.cancel()
    try:
        await t
    except BaseException:
        pass


async def hid_cases():
    h = FakeHid()
    await cancel_mid(phone_with(h).tap(0.5, 0.5))
    check("tap cancelled mid-press still lifts the finger", h.events[-1] == ("touch", pmod.DIGITIZER_EVENT_END) and not held(h.events))
    h = FakeHid()
    await cancel_mid(phone_with(h).drag_pt(200, 700, 200, 300, 0.3, 0.25), 0.1)
    check("drag cancelled mid-move still lifts the finger", not held(h.events))
    h = FakeHid()
    await cancel_mid(phone_with(h).button("lock"))
    check("lock button cancelled mid-press is released", not held(h.events) and len(h.events) == 2)
    h = FakeHid()
    await cancel_mid(phone_with(h).hid_keys("Hello World"), 0.12)
    check("typing cancelled mid-key releases the key and shift", not held(h.events) and len(h.events) > 2)
    h = FakeHid(stall=("button", pmod.HID_BUTTON_STATE_DOWN))
    await cancel_mid(phone_with(h).button("home"), 0.05)
    check("release is sent even when the press itself was cancelled", not held(h.events))
    h = FakeHid()
    ph = phone_with(h)
    await ph.hid_keys("Ab\n")
    check("typing sends balanced key events", not held(h.events) and len(h.events) == 8)


class FakeWda:
    def __init__(self):
        self.taps = 0
        self.base = None
        self.ok_at = 0.0

    async def ping(self):
        return False

    async def source_xml(self):
        return "<x/>"


async def passcode_cases():
    pmod.passcode = lambda: "123456"
    ph = pmod.Phone(Config())
    ph.wda = FakeWda()
    taps = []
    states = {"locked": True, "backlight": "off", "entered": [0, 0, 1, 1]}

    async def is_locked():
        return states["locked"]

    async def backlight():
        return states["backlight"]

    async def tap(x, y):
        taps.append((x, y))

    async def nothing(*a, **k):
        return None

    async def screen_state():
        return "passcode", []

    async def entered(**k):
        return states["entered"].pop(0) if states["entered"] else 1
    ph.is_locked, ph.backlight, ph.tap, ph.button, ph.drag = is_locked, backlight, tap, nothing, nothing
    ph.screen_state, ph.entered_count = screen_state, entered
    ph.guard.read = lambda: {"unverified": 0}
    ph.guard.bump = lambda: taps.append("submit")

    ph.passcode_left = 0
    try:
        await ph.unlock()
        ok = False
    except pmod.HumanNeeded as e:
        ok = "used" in str(e)
    check("no passcode entry without a session budget", ok and not taps)

    ph.passcode_left = 1
    ph.guard.read = lambda: {"unverified": 2}
    try:
        await ph.unlock()
        ok = False
    except pmod.HumanNeeded as e:
        ok = "guard tripped" in str(e)
    check("no passcode entry after 2 unverified submits, even with a session budget", ok and not taps and ph.passcode_left == 1)
    ph.guard.read = lambda: {"unverified": 0}

    ph.passcode_left = 1
    states["backlight"] = "activeOn"
    try:
        await ph.unlock()
        ok = False
    except pmod.HumanNeeded as e:
        ok = "screen" in str(e)
    check("locked phone with its screen on is left alone (the owner may be using it)", ok and not taps and ph.passcode_left == 1)

    states["backlight"] = "off"
    try:
        await ph.unlock()
        ok = False
    except pmod.HumanNeeded as e:
        ok = "did not register" in str(e)
    check("a digit that doesn't register stops entry before submit, with no re-tap", ok and len(taps) == 2 and "submit" not in taps)
    n = len(taps)
    try:
        await ph.unlock()
        ok = False
    except pmod.HumanNeeded as e:
        ok = "used" in str(e)
    check("no second entry after one that did not unlock the phone", ok and len(taps) == n and ph.passcode_left == 0)

    real_submit_sleep = pmod.asyncio.sleep

    async def no_sleep(_s):
        await real_submit_sleep(0)
    counts = {"submit": 0, "clear": 0}
    ph.guard.bump = lambda: counts.__setitem__("submit", counts["submit"] + 1)
    ph.guard.clear = lambda: counts.__setitem__("clear", counts["clear"] + 1)

    async def tap_unlocks(x, y):
        taps.append((x, y))
        if counts["submit"] > counts["clear"]:
            states["locked"] = False
    pmod.asyncio.sleep = no_sleep
    try:
        ph.tap = tap_unlocks
        ph.lock_read_direct = True
        ph.passcode_left = 1
        for _ in range(3):
            states["locked"], states["entered"] = True, [0, 0, 1, 2, 3, 4, 5]
            await ph.unlock()
        check("a phone that locks itself again is unlocked again after each confirmed unlock",
              counts == {"submit": 3, "clear": 3} and ph.passcode_left == 1)
        states["locked"], states["entered"] = True, [0, 0, 1, 2, 3, 4, 5]
        before, typed = dict(counts), len(taps)
        ph.allowed = lambda: len(taps) < typed + 2
        try:
            await ph.unlock()
            stopped = False
        except pmod.HumanNeeded as e:
            stopped = "session ended" in str(e)
        check("Stop during an unlock halts typing before submit",
              stopped and len(taps) == typed + 2 and counts == before and ph.passcode_left == 0)
        ph.allowed = lambda: True
        ph.passcode_left, ph.lock_read_direct = 1, False
        states["locked"], states["entered"] = True, [0, 0, 1, 2, 3, 4, 5]
        try:
            await ph.unlock()
            weak = False
        except pmod.HumanNeeded:
            weak = True
        check("an unlock seen only through the screen fallback does not clear the guard or renew the entry",
              weak and counts == {"submit": 4, "clear": 3} and ph.passcode_left == 0)
        ph.passcode_left, ph.lock_read_direct = 1, True
        ph.tap = tap
        states["locked"], states["entered"] = True, [0, 0, 1, 2, 3, 4, 5]
        refused = 0
        for _ in range(2):
            try:
                await ph.unlock()
            except pmod.HumanNeeded:
                refused += 1
        check("an unconfirmed entry ends the budget even after earlier successes",
              refused == 2 and counts == {"submit": 5, "clear": 3} and ph.passcode_left == 0)
    finally:
        pmod.asyncio.sleep = real_submit_sleep

    ph_empty = pmod.Phone(Config())

    async def no_caps(n=8, timeout=2.0, stop_if=None):
        return []

    ph_empty.captions = no_caps
    st_empty, _ = await ph_empty.screen_state()
    check("screen_state returns unknown (not unlocked) when captions are empty", st_empty == "unknown")

    ph_rp = pmod.Phone(Config(transport="rp"))
    rp_calls = []

    class FakeRsd:
        async def get_value(self, key=None, domain=None):
            rp_calls.append(("get_value", key))
            return True

    async def fake_connect():
        rp_calls.append(("connect",))
        ph_rp.rsd = FakeRsd()
        ph_rp.transport = "rp"
        return ph_rp.rsd

    async def fail_screen():
        rp_calls.append(("screen_state",))
        return "unlocked", []

    ph_rp.connect = fake_connect
    ph_rp.screen_state = fail_screen
    locked_rp = await ph_rp._is_locked()
    check("_is_locked connects over rp and queries PasswordProtected without AccessibilityAudit fallback",
          locked_rp is True and rp_calls == [("connect",), ("get_value", "PasswordProtected")])

    import tempfile
    td = pathlib.Path(tempfile.mkdtemp())
    g = pmod.Guard()
    g.path = td / "passcode_guard.json"
    g.bump()
    check("guard atomic write persists mode 600 and increments unverified",
          g.read()["unverified"] == 1 and (g.path.stat().st_mode & 0o777) == 0o600)
    g.path.write_text("{corrupt")
    check("corrupt passcode_guard.json fails closed instead of resetting to 0",
          g.read()["unverified"] >= Config().max_unverified_submits)


async def prompt_case():
    ph = pmod.Phone(Config())
    ph.wda = FakeWda()
    taps = []

    async def visible():
        return True

    async def never(*a, **k):
        taps.append(a)

    async def run_forever(cfg):
        await asyncio.sleep(30)

    class Svc:
        def __init__(self, rsd):
            pass
        run = staticmethod(run_forever)
    pmod.XCUITestService = Svc
    ph.prompt_visible = visible
    ph.tap = never
    t0 = time.time()
    try:
        await ph._launch(object(), None, t0)
        ok = False
    except pmod.HumanNeeded as e:
        ok = "the owner enters it" in str(e)
    check("UI Automation prompt without a session answer is handed to the owner; the agent types nothing", ok and not taps)
    check("runner launch keeps waiting in the background for the owner", ph.runner_task is not None and not ph.runner_task.done())
    ph.runner_task.cancel()


async def runner_kill_case():
    pmod.DvtProvider = FakeDvt
    pmod.ProcessControl = FakePc
    ph = pmod.Phone(Config())
    ph.rsd = object()

    async def procs(*needles):
        return [{"pid": 4242, "path": pmod.RUNNER_EXE}] if pmod.RUNNER_EXE in needles else []

    async def conn():
        return object()

    async def no_close():
        return None
    ph.processes, ph.connect, ph.wda.close_session = procs, conn, no_close
    pid = await ph.stop_runner()
    check("stop_runner kills the runner by process name", killed == [4242] and pid == [4242])


async def idle_gate_cases():
    from iphone_cua import daemon as d
    ph = d.phone
    names = ("connect", "backlight", "is_locked", "read_lock_value", "captions", "close", "tap", "button", "rsd", "transport", "_ax")
    keep = {n: getattr(ph, n) for n in names}
    env = pmod.os.environ.pop("IPHONE_CUA_TEST", None)
    consent, touched = d.consent_active, []

    async def nothing(*a, **k):
        return None

    async def touch(*a, **k):
        touched.append(a)
    d.consent_active = lambda: False
    stages = []
    ph.connect = ph.close = nothing
    ph.tap = ph.button = touch
    try:
        for light, locked, want_ok, want in (
                ("off", True, True, "idle"),
                ("off", False, False, "unlocked"),
                ("activeOn", True, False, d.LOCKED_LIT),
                ("activeDimmed", True, False, d.LOCKED_LIT),
                ("activeOn", False, False, "iPhone screen is activeOn"),
                ("activeOn", None, False, "iPhone screen is activeOn"),
                (None, True, False, "state unknown")):
            async def backlight():
                return light

            async def lock_value():
                return locked
            ph.backlight, ph.is_locked, ph.read_lock_value = backlight, lock_value, lock_value
            ok, why = await d._phone_idle()
            check(f"gate: screen {light}, locked {locked} -> {'free' if want_ok else 'deferred'}", ok is want_ok and want in why)
            stages.append(list(ph.timings.pop("idle_check_stages", ())))
        check("gate: every idle check, passed or refused, records where its time went",
              stages == [["tunnel", "screen_off", "lock", "rest"]] * 2 + [["tunnel", "screen_off", "rest"]] * 5)

        focus, reads = [], []

        class Ax:
            async def move_focus_and_wait(self, *a, **k):
                focus.append("move_focus_and_wait")
                raise TimeoutError

        class BrokenRsd:
            async def get_value(self, key=None, domain=None):
                reads.append(key)
                raise OSError("read failed")

        async def captions(*a, **k):
            focus.append("captions")
            return await keep["captions"](*a, **k)

        async def lit():
            return "activeOn"
        ph.backlight, ph.captions = lit, captions
        ph.is_locked, ph.read_lock_value = keep["is_locked"], keep["read_lock_value"]
        ph.rsd, ph.transport, ph._ax = BrokenRsd(), "rp", Ax()
        ok, why = await d._phone_idle()
        r = d.busy_reply(why)
        check("gate: a failed lock read on a lit screen never moves accessibility focus",
              reads == ["PasswordProtected"] and not focus and not touched)
        check("gate: a failed lock read on a lit screen gives the generic refusal",
              ok is False and why == "iPhone screen is activeOn (owner in use)" and r.status_code == 409 and b'"locked"' not in r.body)
        r = d.busy_reply(f"{d.LOCKED_LIT} activeOn (may be in use)", "r")
        check("a lit locked phone is still refused, with no request to lock it", r.status_code == 409
              and b'"state":"owner_in_use"' in r.body and b'"locked":true' in r.body and b"do not ask the owner" in r.body and not touched)
    finally:
        d.consent_active = consent
        for n, v in keep.items():
            setattr(ph, n, v)
        if env is not None:
            pmod.os.environ["IPHONE_CUA_TEST"] = env


async def daemon_cases():
    from iphone_cua import daemon as d
    calls = []

    async def rec(name, value=None):
        calls.append(name)
        return value

    ph = d.phone
    ph.rsd = object()
    ph.stop_runner = lambda kill=True: rec("stop_runner")
    ph.button = lambda name: rec("button " + name)
    ph.close = lambda: rec("close")
    locked = {"v": False}
    ph.is_locked = lambda: rec("is_locked", locked["v"])
    d.web.close = lambda: rec("web_close")
    d.pmap.flush = lambda force=False: rec("flush")
    await d._end_session()
    check("agent end: runner stopped, phone locked, tunnel closed", calls[-3:] == ["is_locked", "button lock", "close"] and "stop_runner" in calls)
    calls.clear()
    locked["v"] = True
    await d._end_session()
    check("agent end on an already locked phone presses nothing (no screen wake)", "button lock" not in calls and calls[-1] == "close")
    calls.clear()
    locked["v"] = False
    await d._end_session("app")
    check("The owner stops from the phone: no lock press under the owner's hand", "button lock" not in calls and calls[-1] == "close")
    check("session end leaves no passcode or prompt budget",
          ph.passcode_left == 0 and ph.prompt_left == 0 and d.keepalive["session"] is None)

    d.cfg.require_consent = False
    ph.wda.ok_at = time.time()

    async def false():
        return False
    ph.is_locked = false
    ph.passcode_left = 0
    d.keepalive["last_act"] = time.time()
    d.keepalive["awake"] = None

    async def bl():
        return "activeOn"
    ph.backlight = bl
    d.awake = lambda on: calls.append(f"awake {on}")
    await d.ensure_ready(need_runner=False)
    first = (ph.passcode_left, ph.prompt_left)
    ph.passcode_left = ph.prompt_left = 0
    await d.ensure_ready(need_runner=False)
    check("passcode and prompt budgets are set per session, not per call",
          first == (1, 1) and ph.passcode_left == 0 and ph.prompt_left == 0)

    async def true():
        return True

    async def unlock():
        calls.append("unlock")
        return {"state": "unlocked", "s": 0}
    keep = ph.is_locked, ph.unlock, d.runner_up, d.nap, dict(d.last)
    ph.is_locked, ph.unlock, d.runner_up = true, unlock, lambda: True
    d.nap = lambda s: asyncio.sleep(0)
    for text, want in (('e1 btn "Flashlight" =Off\ne2 btn "Camera"', 1), ('e1 secure "Passcode field"', 1), ('e1 icon "Photos"', 0)):
        calls.clear()
        d.keepalive.update(last_act=time.time(), awake=object())
        ph.wda.ok_at = time.time()
        d.last.update(app="com.apple.springboard", text=text)
        await d.ensure_ready()
        check(f"lock screen seen mid-session is unlocked at once ({text[:22]})", calls.count("unlock") == want)
    calls.clear()
    d.keepalive.update(last_act=time.time(), awake=object())
    d.last.update(app="com.apple.springboard", text='e1 secure "Passcode field"', targets={"e2": {"x": 1, "y": 2, "label": "Camera", "type": "Button"}})
    try:
        await d.act("tap", {"id": "e2"})
        check("a tap aimed at the lock screen is refused after the unlock", False)
    except KeyError:
        check("a tap aimed at the lock screen is refused after the unlock", calls.count("unlock") == 1 and not d.last["targets"])

    d.keepalive.update(last_act=time.time(), awake=object())
    d.last.update(app="com.apple.springboard", text='e1 secure "Passcode field"', rows=[["Camera"]], src="<old/>")
    await d.ensure_ready()
    check("find and read take a fresh look after an unlock", d.last["rows"] is None and d.last["src"] is None)

    async def refuse():
        raise d.HumanNeeded("screen on")
    ph.unlock = refuse
    d.last.update(app="com.apple.springboard", text='e1 secure "Passcode field"')
    stamp = time.time() - 1
    calls.clear()
    d.keepalive.update(last_act=stamp, awake=object())
    try:
        await d.ensure_ready()
    except d.HumanNeeded:
        pass
    check("a refused unlock lets the screen sleep", d.keepalive["last_act"] == stamp and calls == ["awake False"])
    ph.is_locked, ph.unlock, d.runner_up, d.nap = keep[:4]

    looks, real, active = [], d.user_apps, d.consent_active

    async def none():
        looks.append(1)
        return {}
    d.user_apps, d.consent_active = none, lambda: True
    first = [await d.find_new_app("No Such App") for _ in range(2)]
    check("an unknown app name is looked up once a minute", looks == [1] and first == ["No Such App"] * 2)
    d.consent_active = lambda: False
    try:
        await d.find_new_app("Other App")
        check("an app never opens after the session ends", False)
    except d.HumanNeeded:
        check("an app never opens after the session ends", True)
    d.user_apps, d.consent_active = real, active
    d.last.clear()
    d.last.update(keep[4])
    d.keepalive["awake"] = None
    d.keepalive["task"].cancel()

    drags = []

    async def drag(x1, y1, x2, y2, secs=0.25, hold=0.0, rest=False):
        drags.append((y1, y2))
    d.drag_fast = drag
    d.last["kbtop"] = 538
    for args in (("up",), ("down",), ("up", 420), ("down", -420)):
        await d.scroll_toward(*args)
    ys = [y for pair in drags for y in pair] + list(d.above_keyboard(874 * 0.75, 874 * 0.3))
    check("scrolls with the keyboard up stay above the keyboard (no stray key presses)", ys and max(ys) < 538)
    d.last["kbtop"] = None


def static_case():
    files = {p.name: p.read_text() for p in (ROOT / "iphone_cua").glob("*.py")}
    others = "".join(v for k, v in files.items() if k != "keylog.py")
    check("no phone log streaming in the daemon outside keylog.py", "OsTraceService" not in others and "syslog" not in others)
    users = [k for k, v in files.items() if "KeyLog" in v and k != "keylog.py"]
    tree = ast.parse(files["phone.py"])
    callers = [f.name for f in ast.walk(tree) if isinstance(f, ast.AsyncFunctionDef)
               and any(isinstance(n, ast.Call) and getattr(n.func, "id", None) == "KeyLog" for n in ast.walk(f))]
    check("the one-process key log is opened only while answering the prompt", users == ["phone.py"] and callers == ["_answer_prompt"])
    extra = "".join((ROOT / p).read_text() for p in ("runner/CUACommands.m", "lab/proof_daemon.py", "lab/phone_proof.py"))
    check("no phone log streaming in the runner route or the phone proof", "OsTraceService" not in extra and "syslog" not in extra)
    runner = (ROOT / "runner/CUACommands.m").read_text()
    check("runner never types when neither a keyboard came up nor a field took focus",
          'if (![self focused:seen]) {\n      t[@"no_kb"] = @YES;\n      return YES;' in runner)
    check("proof daemon never unlocks and follows the live consent", 'c.require_consent, c.auto_unlock = "127.0.0.1", PORT, True, False' in extra and "D.consent_active = consent_active" in extra)
    import tempfile
    from tools import wda_inject
    with tempfile.TemporaryDirectory() as td:
        w = pathlib.Path(td)
        (w / "WebDriverAgentRunner").mkdir()
        (w / "WebDriverAgentLib" / "Utilities").mkdir(parents=True)
        (w / "WebDriverAgentRunner" / "UITestingUITests.m").write_text(
            "+ (void)setUp\n{\n" + wda_inject.KB_CALL + "  [super setUp];\n}\n"
        )
        (w / "WebDriverAgentLib" / "Utilities" / "FBConfiguration.m").write_text(
            wda_inject.KB_METHOD + "\n  controller.predictionEnabled = NO;\n}\n"
        )
        wda_inject.preserve_keyboard_prefs(w)
        wda_inject.preserve_keyboard_prefs(w)
        ut = (w / "WebDriverAgentRunner" / "UITestingUITests.m").read_text()
        fc = (w / "WebDriverAgentLib" / "Utilities" / "FBConfiguration.m").read_text()
        check("wda_inject strips keyboard preference mutation idempotently (predictive text & autocorrect preserved)",
              "configureDefaultKeyboardPreferences" not in ut and wda_inject.KB_GUARD in fc and fc.count("if (YES) { return; }") == 1)


async def main():
    static_case()
    await hid_cases()
    await passcode_cases()
    await prompt_case()
    await runner_kill_case()
    await idle_gate_cases()
    await daemon_cases()
    print(f"safety tests: {sum(c for _, c in results)}/{len(results)} passed")
    if not all(c for _, c in results):
        raise SystemExit(1)


clock.run(main())
