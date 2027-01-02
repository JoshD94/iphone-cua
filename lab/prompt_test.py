import asyncio
import time

from iphone_cua import keylog as kmod
from iphone_cua import phone as pmod
from iphone_cua.config import Config
from lab import clock

CODE = "123456"
results = []


def check(name, cond):
    results.append((name, cond))
    print(("PASS " if cond else "FAIL ") + name)


class FakeKeys:
    made = []

    def __init__(self, rsd):
        self.keys = 0
        self.pid = 77
        self.entered = self.closed = False
        FakeKeys.made.append(self)

    async def __aenter__(self):
        self.entered = True
        return self

    async def __aexit__(self, *a):
        self.closed = True
        return False

    async def wait_flowing(self, secs):
        return self.phone_state["flowing"]

    async def wait_keys(self, target, secs, settle=0.3):
        await asyncio.sleep(0)
        if self.phone_state.get("stall_key") is not None and self.keys == self.phone_state["stall_key"]:
            await asyncio.sleep(30)
        return self.keys


class FakeWda:
    def __init__(self):
        self.base = None
        self.ok_at = 0.0
        self.sessions = 0

    async def ping(self):
        return False

    async def new_session(self):
        self.sessions += 1


class Guard:
    def __init__(self, unverified=0):
        self.g = {"unverified": unverified}
        self.bumps = self.clears = 0

    def read(self):
        return dict(self.g)

    def bump(self):
        self.bumps += 1
        self.g["unverified"] += 1

    def clear(self):
        self.clears += 1
        self.g["unverified"] = 0


class FakeCfg:
    runner_app_env = None


def rig(**over):
    st = {"prompt": True, "up": False, "flowing": True, "drop_at": None, "double_at": None, "accept": True,
          "runner": "wait", "spawns": 0, "taps": [], "stall_key": None, "dismiss": True}
    st.update(over)
    cfg = Config()
    cfg.prompt_relaunch_s = 30
    cfg.prompt_dismiss_s = 0.3
    ph = pmod.Phone(cfg)
    ph.wda = FakeWda()
    ph.guard = Guard(st.pop("unverified", 0))
    ph.prompt_left = st.pop("budget", 1)
    FakeKeys.phone_state = st
    pmod.KeyLog = FakeKeys
    pmod.passcode = lambda: CODE

    async def visible():
        return st["prompt"]

    async def alive():
        return st["up"]

    async def tap(x, y):
        st["taps"].append((x, y))
        keys = FakeKeys.made[-1] if FakeKeys.made and not FakeKeys.made[-1].closed else None
        n = len(st["taps"])
        if keys is not None and n - 1 != st["drop_at"]:
            keys.keys += 2 if n - 1 == st["double_at"] else 1
        if n == len(CODE) and st["accept"]:
            if st["dismiss"]:
                st["prompt"] = False
            if st["runner"] == "wait":
                st["up"] = True

    async def nothing(*a, **k):
        return None

    async def false():
        return False

    async def active():
        return "activeOn"

    async def unlocked():
        return "unlocked", []

    async def connect():
        return object()

    async def awake(secs=60):
        await asyncio.sleep(secs)

    class Svc:
        def __init__(self, rsd):
            st["spawns"] += 1

        async def run(self, c):
            if st["runner"] == "die":
                await asyncio.sleep(0.05)
                raise ConnectionError("DTX capability handshake timed out")
            if st["runner"] == "die_once":
                st["runner"] = "up_next"
                await asyncio.sleep(0.05)
                raise ConnectionError("DTX capability handshake timed out")
            if st["runner"] == "up_next":
                st["up"] = True
            await asyncio.sleep(60)

    async def create_for(rsd, runner_bundle_id=None):
        return FakeCfg()

    pmod.XCUITestService = Svc
    pmod.TestConfig.create_for = staticmethod(create_for)
    ph.prompt_visible, ph.runner_alive, ph.tap = visible, alive, tap
    ph.backlight, ph.is_locked, ph.screen_state, ph.connect = active, false, unlocked, connect
    ph.unlock, ph.hold_awake = nothing, awake
    return ph, st


def key_taps(ph, n):
    return [ph._key_xy(d, ph.cfg.prompt_rows) for d in CODE[:n]]


async def human(coro):
    try:
        return await coro, None
    except pmod.HumanNeeded as e:
        return None, str(e)


async def stop(ph):
    if ph.runner_task and not ph.runner_task.done():
        ph.runner_task.cancel()
        await asyncio.wait([ph.runner_task])


async def answer_cases():
    FakeKeys.made.clear()
    ph, st = rig()
    out, err = await human(ph.start_runner())
    k = FakeKeys.made[-1]
    check("prompt answered: every key at the prompt keypad, runner up",
          out and out.get("prompt") == "answered" and st["taps"] == key_taps(ph, 6) and err is None)
    check("one unverified submit while typing, cleared once the runner is up",
          ph.guard.bumps == 1 and ph.guard.clears == 1 and ph.guard.g["unverified"] == 0)
    check("the session's one prompt answer is spent", ph.prompt_left == 0 and ph.prompt_at == 0.0)
    check("key log opened for the answer and closed right after", k.entered and k.closed and len(FakeKeys.made) == 1)
    await stop(ph)

    FakeKeys.made.clear()
    ph, st = rig(drop_at=2)
    out, err = await human(ph.start_runner())
    check("a key the phone log doesn't confirm stops before submit, no re-tap",
          err and "key 2 not confirmed" in err and st["taps"] == key_taps(ph, 3) and ph.guard.bumps == 0)
    check("unconfirmed answer falls back to the owner; runner keeps waiting for the owner",
          "the owner enters it" in err and ph.runner_task is not None and not ph.runner_task.done() and ph.prompt_at > 0)
    check("key log closed after a stopped answer", FakeKeys.made[-1].closed)
    out, err = await human(ph.start_runner())
    check("same session, prompt still up: no second answer", err and "used" in err and "key 2 not confirmed" in err and len(st["taps"]) == 3)
    await stop(ph)

    FakeKeys.made.clear()
    ph, st = rig(double_at=1)
    out, err = await human(ph.start_runner())
    check("a key counted twice (surprise) stops before submit",
          err and "key 1 not confirmed" in err and len(st["taps"]) == 2 and ph.guard.bumps == 0)
    await stop(ph)

    FakeKeys.made.clear()
    ph, st = rig(budget=0)
    out, err = await human(ph.start_runner())
    check("no session budget: hands the prompt to the owner, types nothing, opens no log",
          err and "used" in err and not st["taps"] and not FakeKeys.made)
    await stop(ph)

    FakeKeys.made.clear()
    ph, st = rig(unverified=2)
    out, err = await human(ph.start_runner())
    check("passcode guard tripped: types nothing, opens no log", err and "guard" in err and not st["taps"] and not FakeKeys.made)
    await stop(ph)

    FakeKeys.made.clear()
    ph, st = rig(flowing=False)
    out, err = await human(ph.start_runner())
    check("phone key log not flowing: types nothing, log closed, budget spent",
          err and "not flowing" in err and not st["taps"] and FakeKeys.made[-1].closed and ph.prompt_left == 0)
    await stop(ph)

    FakeKeys.made.clear()
    ph, st = rig(stall_key=2)
    t = asyncio.create_task(ph.start_runner())
    await asyncio.sleep(0.3)
    t.cancel()
    await asyncio.wait([t])
    check("cancelled mid-answer: key log closed, nothing submitted",
          FakeKeys.made[-1].closed and ph.guard.bumps == 0 and len(st["taps"]) == 2)
    await stop(ph)

    FakeKeys.made.clear()
    ph, st = rig(accept=False)
    out, err = await human(ph.start_runner())
    check("prompt still up after the one answer: the owner, no second try, guard stays bumped",
          err and "no second try" in err and len(st["taps"]) == 6 and ph.guard.g["unverified"] == 1)
    await stop(ph)


async def relaunch_cases():
    FakeKeys.made.clear()
    ph, st = rig(runner="die_once")
    out, err = await human(ph.start_runner())
    check("runner handshake dies after the answer: one relaunch brings it up",
          out and out.get("prompt") == "answered" and st["spawns"] == 2)
    await stop(ph)

    FakeKeys.made.clear()
    ph, st = rig(budget=0, runner="die")
    await human(ph.start_runner())
    await asyncio.sleep(0.2)
    spawns = st["spawns"]
    errs = []
    for _ in range(5):
        out, err = await human(ph.start_runner())
        errs.append(err)
    check("11:03-11:07 replay: prompt up and runner dead, repeated calls relaunch nothing",
          spawns == 1 and st["spawns"] == 1 and all(e and "the owner enters it" in e for e in errs))

    st["prompt"] = False
    out, err = await human(ph.start_runner())
    check("prompt gone but hit just now: next launch waits out the gap", err and "allowed in" in err and st["spawns"] == 1)
    st["runner"] = "wait"
    ph.prompt_at = time.time() - 31
    t = asyncio.create_task(ph.start_runner())
    await asyncio.sleep(0.2)
    st["up"] = True
    out = await t
    check("after the gap a fresh launch runs and clears the prompt mark",
          st["spawns"] == 2 and out.get("runner") == "up" and ph.prompt_at == 0.0)
    await stop(ph)

    FakeKeys.made.clear()
    ph, st = rig(prompt=False, runner="wait")
    t = asyncio.create_task(ph.start_runner())
    await asyncio.sleep(0.1)
    st["up"] = True
    out = await t
    check("no prompt: plain launch, no key log, no passcode", out.get("runner") == "up" and not st["taps"] and not FakeKeys.made)
    await stop(ph)

    FakeKeys.made.clear()
    ph, st = rig(prompt=False, runner="wait")
    ph.cfg.launch_stall_s = 0.25
    kills = [0]

    async def fake_kill():
        kills[0] += 1
        return []

    ph.kill_runner_procs = fake_kill
    t = asyncio.create_task(ph.start_runner())
    await asyncio.sleep(0.45)
    st["up"] = True
    out = await t
    check("silent launch stall with no prompt cleans up and relaunches once",
          out.get("runner") == "up" and st["spawns"] == 2 and kills[0] == 1)
    await stop(ph)

    FakeKeys.made.clear()
    ph, st = rig(prompt=False, runner="wait")
    ph.cfg.launch_stall_s = 0.15
    cancel_kills = [0]
    runner_cancelling = asyncio.Event()

    async def fake_cancel_kill():
        cancel_kills[0] += 1
        return []

    class HangCancelSvc:
        def __init__(self, rsd):
            st["spawns"] += 1

        async def run(self, c):
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                runner_cancelling.set()
                await asyncio.sleep(0.3)
                raise

    pmod.XCUITestService = HangCancelSvc
    ph.kill_runner_procs = fake_cancel_kill
    outer = asyncio.create_task(ph.start_runner())
    await asyncio.wait_for(runner_cancelling.wait(), 1.5)
    outer.cancel()
    cancelled_cleanly = False
    try:
        await asyncio.wait_for(outer, 1.0)
    except asyncio.CancelledError:
        cancelled_cleanly = True
    check("outer cancellation during 35s stall recovery propagates CancelledError without relaunching",
          cancelled_cleanly and st["spawns"] == 1 and cancel_kills[0] == 0)
    await stop(ph)

    FakeKeys.made.clear()
    ph, st = rig()
    bl_calls = [0]

    async def count_bl():
        bl_calls[0] += 1
        return "activeOn"

    ph.backlight = count_bl
    out, err = await human(ph.start_runner())
    check("prompt answer checks backlight once before digits instead of once per digit",
          out and err is None and bl_calls[0] == 1)
    await stop(ph)


class FakeTrace:
    opened = []
    pid_seen = []

    def __init__(self, rsd):
        pass

    async def get_pid_list(self):
        return {"Payload": {"55": {"ProcessName": "SpringBoard"}, "77": {"ProcessName": kmod.PROMPT_PROC}}}

    async def syslog(self, pid=None):
        FakeTrace.pid_seen.append(pid)
        FakeTrace.opened.append(True)
        E = type("E", (), {})
        try:
            for f, m in ((kmod.PROMPT_PROC, "hello"), (kmod.PROMPT_PROC, "Did post notification. notification:  (1008) error:0"),
                         ("/x/Other", "Did post notification. notification:  (1008) error:0"),
                         (kmod.PROMPT_PROC, "Did post notification. notification:  (1001) error:0")):
                e = E()
                e.filename, e.message = "/System/Library/" + f if "/" not in f else f, m
                yield e
            await asyncio.sleep(60)
        finally:
            FakeTrace.opened[-1] = False


async def keylog_cases():
    kmod.OsTraceService = FakeTrace
    async with kmod.KeyLog(object()) as k:
        flowing = await k.wait_flowing(1)
        n = await k.wait_keys(1, 1, settle=0.05)
        live = k.open()
    check("key log follows only the prompt's process and counts only its key notifications",
          flowing and n == 1 and FakeTrace.pid_seen == [77])
    check("key log stream is closed when the answer ends", live and not k.open() and FakeTrace.opened == [False])

    class NoProc(FakeTrace):
        async def get_pid_list(self):
            return {"Payload": {"55": {"ProcessName": "SpringBoard"}}}
    kmod.OsTraceService = NoProc
    FakeTrace.pid_seen.clear()
    async with kmod.KeyLog(object()) as k:
        flowing = await k.wait_flowing(0.2)
    check("prompt process missing: no stream opened at all", not flowing and FakeTrace.pid_seen == [])

    kmod.OsTraceService = FakeTrace
    FakeTrace.opened.clear()

    async def use():
        async with kmod.KeyLog(object()) as k:
            await k.wait_flowing(1)
            await asyncio.sleep(10)
    t = asyncio.create_task(use())
    await asyncio.sleep(0.1)
    t.cancel()
    await asyncio.wait([t])
    check("key log stream closed when the caller is cancelled", t.cancelled() and FakeTrace.opened == [False])

    send_keys = asyncio.Event()

    class TuiOnlyTrace(FakeTrace):
        async def syslog(self, pid=None):
            E = type("E", (), {})
            seq = (
                (kmod.PROMPT_PROC, kmod.TUI_KEY + " -> <private>"),
                (kmod.PROMPT_PROC, kmod.TUI_KEY + " -> <private>"),
                (kmod.PROMPT_PROC, "PasscodeViewController[8] viewDidAppear"),
            )
            for f, m in seq:
                e = E()
                e.filename, e.message = "/System/Library/" + f, m
                yield e
            await send_keys.wait()
            for m in (kmod.TUI_KEY + " -> <private>", "Did post notification. notification:  (1008) error:0", kmod.TUI_KEY + " -> <private>"):
                e = E()
                e.filename, e.message = "/System/Library/" + kmod.PROMPT_PROC, m
                yield e
            await asyncio.sleep(60)

    kmod.OsTraceService = TuiOnlyTrace
    async with kmod.KeyLog(object()) as k:
        await k.wait_flowing(1)
        await k.wait_ready(0.5)
        k.reset_count()
        send_keys.set()
        n = await k.wait_keys(2, 1, settle=0.05)
    check("key log resets setup TUI events at viewDidAppear and counts TUI+AX without double-counting",
          k.appeared.is_set() and n == 2)


async def main():
    await keylog_cases()
    await answer_cases()
    await relaunch_cases()
    print(f"prompt tests: {sum(c for _, c in results)}/{len(results)} passed")
    if not all(c for _, c in results):
        raise SystemExit(1)


clock.run(main())
