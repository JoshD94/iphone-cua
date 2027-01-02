import asyncio
import io
import logging
import os
import random
import sys
import time
import types

from PIL import Image

from iphone_cua import keylog as kmod
from iphone_cua import phone as pmod
from iphone_cua import prof
from iphone_cua.config import Config

LOGGED_SECS = {
    "ping": (0.015, 0.02, 0.04),
    "lock_read": (0.02, 0.03, 0.06),
    "backlight": (0.07, 0.10, 0.20),
    "config": (0.40, 0.45, 0.60),
    "ax_open": (0.31, 0.33, 0.35),
    "focus_move": (0.018, 0.038, 0.060),
    "hid_open": (0.05, 0.08, 0.32),
    "hid_send": (0.010, 0.015, 0.025),
    "wake": (0.030, 0.045, 0.060),
    "face_id": (1.95, 1.97, 2.01),
    "key": (0.016, 0.035, 0.057),
    "unlock": (0.22, 0.25, 0.29),
    "launch": (0.25, 0.27, 0.35),
    "server_up": (1.55, 1.64, 2.11),
    "prompt_up": (0.60, 0.80, 1.00),
    "prompt_drawn": (0.08, 0.09, 0.10),
    "first_view": (0.08, 0.10, 0.10),
    "prompt_ready": (0.78, 0.81, 0.90),
    "log_open": (0.50, 0.70, 1.00),
    "after_answer": (1.55, 1.72, 2.61),
    "shot_open": (0.15, 0.20, 0.35),
    "shot": (0.11, 0.122, 0.16),
}
LOCK_RING = ["12:30", "Flashlight, Button", "Camera, Button"]
CASES = []


class SimLoop(asyncio.SelectorEventLoop):
    now = 1000.0

    def __init__(self):
        super().__init__()
        self.poll = self._selector.select
        self._selector.select = self.skip_ahead

    def time(self):
        return self.now

    def skip_ahead(self, timeout=None):
        if timeout is None:
            raise RuntimeError("the simulated phone has nothing left to wait for")
        self.now += timeout
        return self.poll(0)


def png(prompt):
    im = Image.new("RGB", (150, 325), (20, 20, 20))
    if prompt:
        im.paste((10, 122, 255), (60, 40, 90, 70))
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()


PNG = {False: png(False), True: png(True)}


class SimPhone:
    def __init__(self, cfg, code="123456", secs=None, prompt=False, locked=True, previous=True, late_reply=False, drop_key=None,
                 double_key=None, field_lag=0.0, owner_types=None, shots=(), config_error=None):
        self.loop = asyncio.get_running_loop()
        self.cfg = cfg
        self.code = code
        self.secs = {k: v[1] for k, v in LOGGED_SECS.items()} | (secs or {})
        self.needs_prompt, self.locked, self.previous = prompt, locked, previous
        self.late_reply, self.drop_key, self.double_key = late_reply, drop_key, double_key
        self.field_lag, self.owner_types = field_lag, owner_types
        self.shots = list(shots)
        self.config_error = config_error
        self.view = "dark" if locked else "home"
        self.focus = None
        self.backlog = []
        self.typed = self.answer = ""
        self.shown = 0
        self.keypad_ready = self.up = False
        self.answered = asyncio.Event()
        self.streams = []
        self.events = []
        self.moves = []
        self.lost = 0
        self.wrong = 0
        self.spawns = 0
        self.kills = 0
        self.links = set()
        self.bumps = self.clears = 0

    def now(self):
        return self.loop.time()

    def mark(self, name):
        self.events.append((name, self.now()))

    def at(self, name, n=0):
        return [t for e, t in self.events if e == name][n]

    def count(self, name):
        return sum(e == name for e, _ in self.events)

    async def spend(self, what):
        await asyncio.sleep(self.secs[what])

    def soon(self, what, fn, *a):
        self.loop.call_later(self.secs[what], fn, *a)

    def show(self, view):
        self.view, self.focus = view, None
        self.mark(view)

    def home_pressed(self):
        self.mark("home_press")
        if self.view == "dark":
            self.soon("wake", self.show, "lock")

    def touched(self, a, b):
        if a[1] - b[1] > 0.3:
            if self.view == "lock":
                self.show("face_id")
                self.soon("face_id", self.keypad)
            return
        self.mark("tap")
        rows = {"pad": self.cfg.lock_rows, "prompt": self.cfg.prompt_rows if self.keypad_ready else None}.get(self.view)
        if rows is None:
            self.lost += 1
            return
        digit = next(d for d, (r, c) in pmod.DIGITS.items() if (self.cfg.key_cols[c], rows[r]) == b)
        self.soon("key", self.pad_key if self.view == "pad" else self.prompt_key, digit)

    def keypad(self):
        self.show("pad")
        if self.owner_types is not None:
            self.loop.call_later(self.owner_types, self.owner_key)

    def owner_key(self):
        self.typed += "7"
        self.field_shows(len(self.typed))

    def field_shows(self, n):
        self.shown = n

    def pad_key(self, digit):
        i = self.count("digit")
        self.mark("digit")
        self.typed += digit * (0 if i == self.drop_key else 2 if i == self.double_key else 1)
        self.loop.call_later(self.field_lag, self.field_shows, len(self.typed))
        if len(self.typed) < len(self.code):
            return
        if self.typed == self.code:
            self.soon("unlock", self.unlocked)
        else:
            self.wrong, self.typed = self.wrong + 1, ""

    def unlocked(self):
        self.locked = False
        self.show("home")
        self.mark("unlocked")

    def prompt_key(self, digit):
        self.mark("prompt_digit")
        self.answer += digit
        self.write_log(kmod.TUI_KEY + " -> <private>")
        self.write_log(f"Did post notification. notification: {kmod.KEY_NOTE} error:0")
        if self.answer == self.code:
            self.show("home")
            self.mark("answered")
            self.answered.set()

    def prompt_ready(self):
        self.keypad_ready = True
        self.mark("prompt_ready")
        self.write_log("PasscodeViewController[8] viewDidAppear")

    def write_log(self, line):
        for q in self.streams:
            q.put_nowait(line)

    def ring(self):
        if self.view == "pad":
            field = f"Passcode field, {self.shown} of {len(self.code)} values entered"
            return [field, *"123456789", "Emergency", "0", "Cancel"]
        return {"dark": LOCK_RING, "lock": LOCK_RING, "home": ["Safari", "Mail", "Phone", "Music"]}.get(self.view)

    async def move(self, way, timeout):
        self.moves.append((self.now(), self.view, way.name))
        if self.ring() is None or (way.name == "Previous" and not self.previous) or self.secs["focus_move"] > timeout:
            await asyncio.sleep(timeout)
            raise TimeoutError("no focus change")
        if self.late_reply and self.view == "pad" and not self.backlog:
            self.backlog.append(self.ring()[0])
        await self.spend("focus_move")
        step = -1 if way.name == "Previous" else 1
        self.focus = 0 if self.focus is None else (self.focus + step) % len(self.ring())
        self.backlog.append(self.ring()[self.focus])
        return self.backlog.pop(0)

    async def run_runner(self):
        self.spawns += 1
        self.mark("launch")
        await self.spend("launch")
        self.mark("process")
        if self.needs_prompt and not self.answered.is_set():
            await self.spend("prompt_up")
            self.mark("prompt_start")
            self.soon("prompt_drawn", self.show, "prompt")
            self.soon("first_view", self.write_log, "TransitionViewController[7] viewDidAppear")
            self.soon("prompt_ready", self.prompt_ready)
            await self.answered.wait()
            await self.spend("after_answer")
        else:
            await self.spend("server_up")
        self.up = True
        self.mark("up")
        await asyncio.sleep(3600)


def services(sim):
    class Service:
        opening = None

        def __init__(self, *a):
            pass

        async def __aenter__(self):
            sim.links.add(self)
            try:
                if self.opening:
                    await sim.spend(self.opening)
            except BaseException:
                self.open_cancelled()
                raise
            return self

        def open_cancelled(self):
            sim.links.discard(self)

        async def __aexit__(self, *a):
            sim.links.discard(self)

    class Ax(Service):
        opening = "ax_open"

        def open_cancelled(self):
            sim.mark("ax_left_open")

        async def move_focus_and_wait(self, way, timeout=5.0):
            return types.SimpleNamespace(caption=await sim.move(way, timeout))

    class Hid(Service):
        opening = "hid_open"

        async def send_button(self, page, code, state):
            down = state == pmod.HID_BUTTON_STATE_DOWN
            if down:
                sim.mark("sent")
            await sim.spend("hid_send")
            if down and (page, code) == pmod.BUTTONS["HOME"][:2]:
                sim.home_pressed()

        async def send_digitizer(self, x, y, kind, **kw):
            if kind != pmod.DIGITIZER_EVENT_END:
                sim.mark("sent")
            await sim.spend("hid_send")
            if kind == pmod.DIGITIZER_EVENT_START:
                self.down = (x, y)
            elif kind == pmod.DIGITIZER_EVENT_END:
                sim.touched(self.down, (x, y))

    class Display(Service):
        async def get_display_info(self):
            await sim.spend("backlight")
            return {"backlightState": "off" if sim.view == "dark" else "activeOn"}

    class Dvt(Service):
        opening = "shot_open"

    class Shot(Service):
        async def get_screenshot(self):
            plan = sim.shots.pop(0) if sim.shots else "ok"
            if plan == "hang":
                sim.mark("hang")
                await asyncio.sleep(3600)
            await sim.spend("shot")
            if plan == "fail":
                raise ConnectionError("screenshot service went away")
            return PNG[sim.view == "prompt"]

    class Power(Service):
        def create_power_assertion(self, *a):
            return Service()

    class Runner(Service):
        async def run(self, cfg):
            await sim.run_runner()

    class Trace(Service):
        async def get_pid_list(self):
            await asyncio.sleep(sim.secs["log_open"] / 2)
            return {"Payload": {"77": {"ProcessName": kmod.PROMPT_PROC}} if sim.view == "prompt" else {}}

        async def syslog(self, pid=None):
            await asyncio.sleep(sim.secs["log_open"] / 2)
            lines = asyncio.Queue()
            lines.put_nowait("already running")
            sim.streams.append(lines)
            sim.mark("log_open")
            while True:
                yield types.SimpleNamespace(filename=f"/System/{kmod.PROMPT_PROC}", message=await lines.get())

    class TestConfig:
        @staticmethod
        async def create_for(rsd, runner_bundle_id=None):
            await sim.spend("config")
            sim.mark("config")
            if sim.config_error:
                raise sim.config_error
            return types.SimpleNamespace(runner_app_env=None)

    return {"AccessibilityAudit": Ax, "IndigoHIDService": Hid, "DeviceInfoService": Display, "DvtProvider": Dvt,
            "Screenshot": Shot, "PowerAssertionService": Power, "XCUITestService": Runner, "TestConfig": TestConfig}, Trace


class SimRsd:
    def __init__(self, sim):
        self.sim = sim

    async def get_value(self, key=None, domain=None):
        await self.sim.spend("lock_read")
        return self.sim.locked

    async def start_lockdown_service(self, name):
        await self.sim.spend("lock_read")
        return self

    async def close(self):
        pass


class SimGuard:
    def __init__(self, sim):
        self.sim = sim

    def read(self):
        return {"unverified": self.sim.bumps - self.sim.clears}

    def bump(self):
        self.sim.bumps += 1

    def clear(self):
        self.sim.clears = self.sim.bumps


class Lines(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def on_phone(fn, **knobs):
    log = Lines()
    pmod.log.addHandler(log)
    pmod.log.setLevel(logging.INFO)
    pmod.log.propagate = False

    async def go():
        cfg = Config()
        sim = SimPhone(cfg, **knobs)
        clock = types.SimpleNamespace(time=sim.now, monotonic=sim.now, perf_counter=sim.now)
        pmod.time = kmod.time = prof.time = clock
        fakes, kmod.OsTraceService = services(sim)
        for name, fake in fakes.items():
            setattr(pmod, name, fake)
        ph = pmod.Phone(cfg)

        async def reopened(svc, identifier=None):
            return svc

        async def ping():
            await sim.spend("ping")
            return sim.up

        async def killed():
            sim.kills += 1

        pmod.create_using_remote = reopened
        pmod.passcode = lambda: sim.code
        ph.rsd, ph.transport, ph.guard = SimRsd(sim), "rp", SimGuard(sim)
        ph.wda.ping, ph.kill_runner_procs = ping, killed
        ph.passcode_left = ph.prompt_left = 1
        sim.logs = log.lines
        sim.mark("start")
        try:
            return await fn(ph, sim)
        finally:
            if ph.runner_task:
                ph.runner_task.cancel()

    try:
        with asyncio.Runner(loop_factory=SimLoop) as runner:
            return runner.run(go())
    finally:
        pmod.time = kmod.time = prof.time = time
        pmod.log.removeHandler(log)


def case(name, **knobs):
    def wrap(fn):
        CASES.append((name, knobs, fn))
        return fn
    return wrap


async def leaked(ph, sim):
    await asyncio.sleep(3)
    await ph.close_hid()
    await ph.close_screenshot()
    return [type(link).__name__ for link in sim.links]


async def refused(coro):
    try:
        await coro
    except pmod.HumanNeeded as e:
        return str(e)
    return None


def reads_per_digit(sim):
    digits = [t for e, t in sim.events if e == "digit"]
    return max(sum(a < t <= b for t, _, _ in sim.moves) for a, b in zip(digits, digits[1:]))


@case("a locked phone is unlocked and the runner is up within 8 s (it took 11 s)")
async def _(ph, sim):
    await ph.start_runner()
    assert sim.up and not sim.locked and sim.typed == sim.code and sim.wrong == 0
    assert sim.now() - sim.at("start") < 8, f"took {sim.now() - sim.at('start'):.2f} s"


@case("the first tap comes 0.5 to 0.95 s after the keypad, whenever it shows, and no focus read is spent on the dark screen")
def _():
    async def run(ph, sim):
        await ph.unlock()
        waits.append(next(t for e, t in sim.events if e == "sent" and t > sim.at("pad")) - sim.at("pad"))
        assert not [m for m in sim.moves if m[1] in ("dark", "lock")], sim.moves[:6]

    waits = []
    for i in range(40):
        on_phone(run, secs={"face_id": 1.7 + i * 0.02})
    assert 0.5 <= min(waits) and max(waits) <= 0.95, f"{min(waits):.2f} to {max(waits):.2f} s"


@case("each digit is confirmed with two focus moves, not a walk over the whole keypad")
async def _(ph, sim):
    await ph.unlock()
    assert reads_per_digit(sim) == 2, reads_per_digit(sim)


@case("a phone that never answers the step back is still unlocked, every digit confirmed by a full read", previous=False)
async def _(ph, sim):
    await ph.unlock()
    assert sim.typed == sim.code and not sim.locked
    assert sum(way == "Previous" for _, _, way in sim.moves) == 1


@case("late focus replies never pass as a confirmed digit, and never stop a good unlock", late_reply=True)
async def _(ph, sim):
    await ph.unlock()
    assert sim.typed == sim.code and not sim.locked and sim.wrong == 0


@case("a field that shows the new digit late is read again in full instead of ending the unlock", field_lag=0.25)
async def _(ph, sim):
    await ph.unlock()
    assert sim.typed == sim.code and not sim.locked and sim.wrong == 0


@case("slow accessibility reads over a remote link still find the keypad and unlock cleanly")
def _():
    async def run(ph, sim):
        await ph.unlock()
        assert sim.typed == sim.code and not sim.locked and sim.wrong == 0
        assert reads_per_digit(sim) == 2, reads_per_digit(sim)

    for secs in ({"focus_move": 0.5}, {"focus_move": 0.5, "face_id": 3.0}, {"focus_move": 0.9}):
        on_phone(run, secs=secs)


@case("a keypad that never shows, or where the owner starts typing first, is not touched")
def _():
    async def run(ph, sim):
        why = await refused(ph.unlock())
        assert why and "keypad did not appear" in why, why
        assert sim.count("tap") == 0 and sim.bumps == 0 and sim.locked and ph.passcode_left == 0

    on_phone(run, secs={"face_id": 60})
    for after in (0, 0.3, 0.6):
        on_phone(run, owner_types=after)


@case("a digit the phone did not take stops the unlock before the submit", drop_key=2)
async def _(ph, sim):
    why = await refused(ph.unlock())
    assert why and "did not register" in why, why
    assert sim.count("tap") == 3 and sim.bumps == 0 and sim.locked and ph.passcode_left == 0


@case("a digit that lands twice stops the unlock at once, with no second read", double_key=1)
async def _(ph, sim):
    why = await refused(ph.unlock())
    assert why and "did not register" in why, why
    assert sim.count("tap") == 2 and sim.bumps == 0 and reads_after(sim, "digit", 1) == 2


def reads_after(sim, event, n):
    return sum(t > sim.at(event, n) for t, _, _ in sim.moves)


async def lookup_fails(ph, sim):
    try:
        await ph.start_runner()
        raise AssertionError("started")
    except RuntimeError as e:
        assert "not installed" in str(e), e


@case("a runner that is not installed fails before any digit is typed, and the passcode entry is not spent",
      config_error=RuntimeError("not installed"))
async def _(ph, sim):
    await lookup_fails(ph, sim)
    assert sim.count("tap") == 0 and sim.bumps == 0 and sim.locked and sim.spawns == 0
    assert ph.passcode_left == 1, f"{ph.passcode_left} passcode entries left"


@case("a runner lookup that fails once leaves the phone dark, and the next start in the session works",
      config_error=RuntimeError("not installed"))
async def _(ph, sim):
    await lookup_fails(ph, sim)
    await asyncio.sleep(5)
    assert sim.view == "dark", f"the phone was left showing {sim.view}"
    sim.config_error = None
    await ph.start_runner()
    assert sim.up and not sim.locked and sim.typed == sim.code


@case("the runner lookup is done before the phone is woken")
async def _(ph, sim):
    await ph.start_runner()
    assert sim.at("config") < sim.at("home_press") < sim.at("digit")


@case("an owner who unlocks during a slow runner lookup is left alone, and the runner still starts", secs={"config": 6})
async def _(ph, sim):
    asyncio.get_running_loop().call_later(3, sim.unlocked)
    await ph.start_runner()
    assert sim.up and sim.count("home_press") == 0 and sim.count("tap") == 0 and ph.passcode_left == 1


@case("Stop at any moment of a cold start: no touch, no submit and no launch after it")
def _():
    async def run(ph, sim):
        stop_at = sim.now() + after
        bump = ph.guard.bump
        ph.allowed = lambda: sim.now() < stop_at
        ph.guard.bump = lambda: (sim.mark("sent"), bump())
        why = await refused(ph.start_runner())
        await asyncio.sleep(1)
        late = [(e, round(t - stop_at, 3)) for e, t in sim.events if e in ("sent", "launch") and t >= stop_at]
        assert not late, f"Stop after {after:.2f} s, then {late[:4]}"
        return why

    def sweep(prompt):
        nonlocal after
        after, why = 0.03, "stopped"
        while why:
            why = on_phone(run, prompt=prompt)
            after += 0.11
            assert after < 60, f"cold start never succeeded (last: {why})"
        assert after > 5, after

    after = 0.03
    if os.environ.get("IPHONE_CUA_VERIFY_PARALLEL") and hasattr(os, "fork"):
        r_fd, w_fd = os.pipe()
        pid = os.fork()
        if pid == 0:
            os.close(r_fd)
            code = 0
            try:
                sweep(True)
            except BaseException as e:
                os.write(w_fd, f"{type(e).__name__}: {e}".encode())
                code = 1
            os.close(w_fd)
            os._exit(code)
        os.close(w_fd)
        sweep(False)
        err = os.read(r_fd, 4096).decode(errors="replace")
        os.close(r_fd)
        _, st = os.waitpid(pid, 0)
        if not os.WIFEXITED(st) or os.WEXITSTATUS(st) != 0:
            raise AssertionError(err or "Stop sweep (prompt=True) failed")
    else:
        for prompt in (False, True):
            sweep(prompt)


@case("a hung screenshot does not hide a runner that is already up", locked=False, shots=["hang"] * 9)
async def _(ph, sim):
    await ph.start_runner()
    assert sim.now() - sim.at("up") < 0.3, f"noticed {sim.now() - sim.at('up'):.2f} s late"
    await asyncio.sleep(3)
    assert not sim.links, f"{len(sim.links)} links left open"


@case("a runner that comes up while the accessibility link opens or reads is noticed at once, and no link stays open")
def _():
    async def run(ph, sim):
        await ph.start_runner()
        late = sim.now() - sim.at("up")
        assert late < 0.3, f"noticed {late:.2f} s late"
        left = await leaked(ph, sim)
        if left:
            bad.append((round(up, 2), left))
        return sim.count("ax_left_open")

    bad, cut, up = [], 0, 3.7
    while up < 4.6:
        cut += on_phone(run, locked=False, secs={"server_up": up})
        up += 0.03
    assert cut > 5, f"only {cut} starts cut the link off while it opened"
    assert not bad, f"{len(bad)} of {cut} cut links left open, first {bad[0]}"


@case("the unlock closes its accessibility link when it works, when it stops, and when it is cancelled at any moment")
def _():
    async def run(ph, sim):
        task = asyncio.create_task(ph.unlock())
        await asyncio.wait({task}, timeout=cancel_at)
        done = task.done()
        task.cancel()
        await asyncio.wait({task})
        left = await leaked(ph, sim)
        assert not left, f"{left} left open, cancelled at {cancel_at}"
        return done, sim.count("ax_left_open")

    cancel_at = None
    on_phone(run)
    on_phone(run, drop_key=2)
    on_phone(run, secs={"face_id": 60})
    cancel_at, cut, done = 0.01, 0, False
    while not done:
        done, n = on_phone(run)
        cut += n
        cancel_at += 0.08
    assert cut > 2, f"only {cut} cancels hit the link while it opened"


@case("screenshots that fail for a moment do not end the launch", locked=False, shots=["fail"] * 6)
async def _(ph, sim):
    await ph.start_runner()
    assert sim.up and sim.spawns == 1


@case("a prompt check that fails is never read as no prompt: no relaunch while the screen is unknown",
      locked=False, secs={"server_up": 300}, shots=["ok", "ok"] + ["fail"] * 999)
async def _(ph, sim):
    ph.cfg.launch_stall_s = 5
    try:
        await ph.start_runner()
        raise AssertionError("came up")
    except ConnectionError:
        pass
    assert sim.spawns == 1 and sim.kills == 0
    assert sim.now() - sim.at("launch") < 20, f"gave up after {sim.now() - sim.at('launch'):.0f} s"


@case("the prompt is answered once, after its keypad is ready and within 2.4 s of showing", prompt=True)
async def _(ph, sim):
    out = await ph.start_runner()
    assert out.get("prompt") == "answered" and sim.answer == sim.code and sim.lost == 0 and sim.spawns == 1
    assert ph.prompt_left == 0 and sim.bumps == sim.clears == 2
    assert sim.at("prompt_digit") > sim.at("prompt_ready")
    assert sim.at("answered") - sim.at("prompt") < 2.4, f"{sim.at('answered') - sim.at('prompt'):.2f} s"


@case("a key log that opens early waits for the keypad, not for the first view that appears", prompt=True,
      secs={"log_open": 0.02, "shot_open": 0.02, "shot": 0.02, "backlight": 0.02, "first_view": 0.40})
async def _(ph, sim):
    await ph.start_runner()
    assert sim.lost == 0 and sim.at("prompt_digit") > sim.at("prompt_ready") and sim.answer == sim.code


@case("a prompt keypad twice as slow as any logged one is still answered; a slower one costs one lost tap and no submit")
def _():
    async def run(ph, sim):
        why = await refused(ph.start_runner())
        return why, sim

    for log in (0.5, 0.7, 1.0):
        why, sim = on_phone(run, prompt=True, secs={"prompt_ready": 1.8, "log_open": log})
        assert why is None and sim.up and sim.lost == 0 and sim.answer == sim.code, f"log open in {log} s: {why}"
        why, sim = on_phone(run, prompt=True, secs={"prompt_ready": 2.5, "log_open": log})
        assert why and "stopped before submitting" in why and sim.lost == 1 and not sim.answer and sim.bumps == sim.clears, why


@case("a key log that opens after the keypad is ready holds the first digit back at most 1.9 s", prompt=True, secs={"log_open": 1.0})
async def _(ph, sim):
    await ph.start_runner()
    assert sim.at("log_open") > sim.at("prompt_ready") and sim.lost == 0
    assert sim.at("prompt_digit") - sim.at("prompt") < 1.9, f"{sim.at('prompt_digit') - sim.at('prompt'):.2f} s"


@case("every second of a cold start belongs to a named stage, and one line logs them", prompt=True)
async def _(ph, sim):
    t0 = sim.now()
    await ph.start_runner()
    stages = ph.timings["cold_start_stages"]
    assert abs(sum(stages.values()) - (sim.now() - t0)) < 0.1, (stages, sim.now() - t0)
    assert {"ping", "tunnel", "lock", "screen_off", "wake", "keypad", "settle", "digits", "submit", "config", "prompt_shown",
            "prompt_answer", "runner_up"} <= set(stages), stages
    assert stages.get("rest", 0) < 0.05, stages
    assert sum(line.startswith("cold_start done in") for line in sim.logs) == 1


@case("a start that fails still logs where its time went, and the next one starts a fresh clock", drop_key=0)
async def _(ph, sim):
    assert await refused(ph.start_runner())
    assert [line for line in sim.logs if line.startswith("cold_start stopped (HumanNeeded) in") and "keypad" in line], sim.logs
    assert ph.laps is None


def simulate(n, code, seed=7):
    spans = [("start to unlocked", "start", "unlocked"), ("  keypad shown to first digit", "pad", "digit"),
             ("  first digit to unlocked", "digit", "unlocked"), ("unlocked to runner launch", "unlocked", "launch"),
             ("prompt shown to answered", "prompt", "answered"), ("start to runner up", "start", "returned")]
    for prompt in (False, True):
        rng = random.Random(seed)
        rows = {name: [] for name, _, _ in spans}

        async def run(ph, sim):
            await ph.start_runner()
            sim.mark("returned")
            for name, a, b in spans:
                if sim.count(a) and sim.count(b):
                    rows[name].append(sim.at(b) - sim.at(a))

        for _ in range(n):
            on_phone(run, code=code, prompt=prompt,
                     secs={k: rng.triangular(lo, hi, mid) for k, (lo, mid, hi) in LOGGED_SECS.items()})
        print(f"{len(code)}-digit code, {'with' if prompt else 'no'} UI Automation prompt, {n} simulated starts")
        for name, v in rows.items():
            if v:
                v.sort()
                print(f"  {name:30} p50 {v[len(v) // 2]:6.2f} s   p95 {v[int(len(v) * 0.95)]:6.2f} s")


def main():
    bad = 0
    for name, knobs, fn in CASES:
        err = None
        try:
            on_phone(fn, **knobs) if asyncio.iscoroutinefunction(fn) else fn()
        except Exception as e:
            err = f"{type(e).__name__}: {e}"[:200]
        bad += err is not None
        print("FAIL" if err else "PASS", name, err or "")
    print(f"cold start tests: {len(CASES) - bad}/{len(CASES)} passed")
    raise SystemExit(1 if bad else 0)


if __name__ == "__main__":
    if "--sim" in sys.argv:
        for code in ("1234", "123456"):
            simulate(int(sys.argv[sys.argv.index("--sim") + 1]), code)
    else:
        main()
