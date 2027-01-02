import asyncio
import contextlib
import logging
import os
import pathlib
import socket
import sys
import tempfile
import time

tmp = pathlib.Path(tempfile.mkdtemp())
os.environ["IPHONE_CUA_HOME"] = str(tmp)
os.environ["IPHONE_CUA_TEST"] = "1"

import httpx
from starlette.testclient import TestClient

from iphone_cua import daemon as d
from iphone_cua import gate as gmod
from iphone_cua import quiet
from iphone_cua import phone as pmod
from iphone_cua import script as smod
from iphone_cua import wda as wmod
from iphone_cua import web as webmod
from iphone_cua.config import Config
from lab import clock

logging.basicConfig(level=logging.ERROR, force=True)

gmod.STATE = tmp
gmod.APNS_FILE = tmp / "apns.json"
CASES = []


def case(name, limit=3.0):
    def wrap(fn):
        CASES.append((name, limit, fn))
        return fn
    return wrap


def new_gate(**kw):
    g = gmod.Gate(**kw)
    g.key = b"k" * 32
    g.path = tmp / f"gate-{len(list(tmp.iterdir()))}.json"
    return g


@contextlib.contextmanager
def patched(obj, **kw):
    keep = {k: getattr(obj, k, None) for k in kw}
    for k, v in kw.items():
        setattr(obj, k, v)
    try:
        yield
    finally:
        for k, v in keep.items():
            setattr(obj, k, v)


def idle_gate(during, **kw):
    g = new_gate(**kw)

    async def is_idle():
        r = during(g)
        if asyncio.iscoroutine(r):
            await r
        return True, "idle"
    g.is_idle = is_idle
    return g


async def scheduled(g, secs=60):
    req, _ = await g.request("sched", "later", 5)
    await g.decide(req["id"], "later", start=time.time() - 1)
    req["end"] = time.time() + secs
    return req


@case("gate: a scheduled start cancelled during the idle check never starts")
async def _():
    g = idle_gate(lambda g: g.decide(req["id"], "cancel"))
    req = await scheduled(g)
    await g.tick()
    assert g.session is None and req["status"] == "cancelled", req["status"]


@case("gate: a scheduled start never replaces a session the owner allowed during the idle check")
async def _():
    async def allow(g):
        other, _ = await g.request("other", "now", 5)
        await g.decide(other["id"], "allow")
    g = idle_gate(allow)
    await scheduled(g)
    await g.tick()
    assert g.session["agent"] == "other", g.session


@case("gate: a scheduled start whose time passed during the idle check never starts")
async def _():
    g = idle_gate(lambda g: asyncio.sleep(0.1))
    req = await scheduled(g, 0.05)
    await g.tick()
    assert g.session is None and req["status"] == "expired", req["status"]


@case("gate: unplugging never ends a session allowed during the charging check")
async def _():
    async def power():
        g.session = {"rid": "n", "agent": "new", "reason": "", "until": time.time() + 60, "started": 1, "rule": None}
        return False
    g = new_gate(power=power)
    g.rules["*"] = {"days": list(range(7)), "charging": True}
    g.session = {"rid": "o", "agent": "old", "reason": "", "until": time.time() + 60, "started": 0, "rule": "*"}
    await g.tick()
    assert g.session and g.session["agent"] == "new"


@case("gate: switching Always to Ask during the idle check stops the auto-allow")
async def _():
    g = idle_gate(lambda g: g.set_mode("ask"))
    g.mode = "always"
    req, _ = await g.request("a", "r", 5)
    assert g.session is None and req["status"] == "pending", req["status"]


@case("gate: removing a rule during the idle check stops the auto-allow")
async def _():
    g = idle_gate(lambda g: g.set_rule("a", None))
    g.rules["a"] = {"days": list(range(7)), "charging": False, "start": "00:00", "end": "00:00"}
    req, _ = await g.request("a", "r", 5)
    assert g.session is None and req["status"] == "pending", req["status"]


@case("gate: a request the owner denies during the idle check stays denied")
async def _():
    g = idle_gate(lambda g: g.decide(next(iter(g.requests)), "deny"))
    g.mode = "always"
    req, _ = await g.request("a", "r", 5)
    assert g.session is None and req["status"] == "denied", req["status"]


@case("gate: concurrent Always requests share one session")
async def _():
    starts = []

    async def on_start():
        starts.append(1)
    g = idle_gate(lambda g: asyncio.sleep(0.02), on_start=on_start)
    g.mode = "always"
    got = await asyncio.gather(*(g.request(f"a{i}", "r", 5) for i in range(3)))
    assert len(starts) == 1 and sorted(r["status"] for r, _ in got) == ["auto", "joined", "joined"], (starts, [r["status"] for r, _ in got])


@case("gate: a hung charging check cannot stall expiry")
async def _():
    async def power():
        await asyncio.sleep(60)
    g = new_gate(power=power)
    with patched(gmod, POWER_TIMEOUT_S=0.05):
        assert await g.charging() is None


@case("gate: odd signatures and tokens are refused, not a crash")
async def _():
    g = new_gate()
    h = {"x-gate-ts": str(int(time.time())), "x-gate-nonce": "n1", "x-gate-sig": "é"}
    assert g.verify("GET", "/app/state", h, b"") == "bad signature"
    req, _ = await g.request("a", "r", 5)
    for tok, exp in (("é", req["exp"]), (req["tok"], None), (5, req["exp"]), (req["tok"], "x")):
        assert await g.decide(req["id"], "allow", tok=tok, exp=exp) == "bad request token"
    assert g.session is None


@case("gate: a push failure leaves the request pending and reported")
async def _():
    async def boom(*a, **k):
        raise FileNotFoundError("curl")
    g = new_gate()
    g.apns.send = boom
    req, push = await g.request("a", "r", 5)
    assert req["status"] == "pending" and not push["sent"] and "FileNotFoundError" in push["why"]


@case("gate: a corrupt gate.json starts in Ask mode and is kept aside")
async def _():
    with patched(gmod, STATE=pathlib.Path(tempfile.mkdtemp())):
        p = gmod.STATE / "gate.json"
        for bad in ('{"mode": "always", ', '["always"]'):
            p.write_text(bad)
            g = gmod.Gate()
            assert g.mode == "ask" and not g.rules and not g.active()
            assert (gmod.STATE / "gate.json.corrupt").read_text() == bad


@contextlib.contextmanager
def web_gate(**kw):
    g = new_gate(**kw)
    with patched(d, gate=g, AGENT_TOKEN=None):
        with patched(d.cfg, consent_phone_ips=["192.0.2.10"], agent_cidrs=["127.0.0.1/32"], require_consent=True):
            yield g


def client(ip, **kw):
    return TestClient(d.app, client=(ip, 5000), **clock.TESTCLIENT, **kw)


@case("consent page: agent text is shown as text, never as markup")
async def _():
    with web_gate() as g:
        await g.request("<b>x</b>", "<script>document.forms[0].submit()</script>{nonce}", 5)
        page = client("192.0.2.10").get("/consent").text
        assert "<script>" not in page and "<b>x" not in page and "&lt;script&gt;" in page and "{nonce}" in page


@case("agent API: malformed calls get a 400")
async def _():
    with web_gate() as g:
        a = client("127.0.0.1", raise_server_exceptions=False)
        js = {"Content-Type": "application/json"}
        bad = [("/act", b"{"), ("/act", b"[]"), ("/act", b'{"op": ["tap"]}'), ("/act", b'{"op": "tap", "args": [1]}'),
               ("/session/request", b"{"), ("/session/request", b"[1]"), ("/session/request", b'{"minutes": "soon"}'),
               ("/session/request", b'{"minutes": Infinity}'), ("/session/request", b'{"propose_at": Infinity}'),
               ("/session/request", b'{"propose_at": "6pm"}')]
        codes = [a.post(p, content=b, headers=js).status_code for p, b in bad]
        assert codes == [400] * len(bad), codes
        assert not g.requests


@case("agent API: a NaN wait ends instead of spinning forever")
async def _():
    class Req:
        query_params = {"secs": "nan"}
    with web_gate(), patched(d, is_agent=lambda r: True):
        r = await asyncio.wait_for(d.api_wait_consent(Req()), 1)
        assert r.status_code == 400


class Hid:
    def __init__(self, fail_after=None):
        self.events = []
        self.fail_after = fail_after

    async def _send(self, e, down):
        if down and self.fail_after is not None and len([x for x in self.events if x[1]]) >= self.fail_after:
            raise ConnectionError("gone")
        self.events.append((e, down))

    async def send_digitizer(self, x, y, kind, **k):
        await self._send("touch", kind != pmod.DIGITIZER_EVENT_END)

    async def send_button(self, page, code, state):
        await self._send(code, state == pmod.HID_BUTTON_STATE_DOWN)


def phone_with(hids):
    ph = pmod.Phone(Config())
    hids = list(hids)

    async def hid():
        return hids[0]

    async def close_hid():
        if len(hids) > 1:
            hids.pop(0)
    ph.hid, ph.close_hid = hid, close_hid
    return ph


@case("HID: typing that broke half-way is reported, never typed again from the start")
async def _():
    a, b = Hid(fail_after=2), Hid()
    with contextlib.suppress(ConnectionError):
        await phone_with([a, b]).hid_keys("abcd", hold=0, gap=0)
        raise AssertionError("reported as typed")
    assert not b.events, f"{len(b.events)} events typed again"


class Link:
    def __init__(self, state="open"):
        self._writer = None if state == "closed here" else self
        self._reader = self
        self.state = state

    def is_closing(self):
        return self.state == "closing"

    def at_eof(self):
        return self.state == "closed by the phone"


@contextlib.contextmanager
def touch_services(*plan):
    made, plan = [], list(plan)

    class Svc(Hid):
        def __init__(self, rsd):
            super().__init__()
            self._service = Link()
            made.append(self)

        async def __aenter__(self):
            if plan and plan.pop(0) == "refused":
                raise ConnectionError("refused")
            return self

        async def __aexit__(self, *a):
            return None
    with patched(pmod, IndigoHIDService=Svc):
        yield made


@case("HID: a connection that failed to open, or is already known dead, is reopened and the press sent once")
async def _():
    ph = pmod.Phone(Config())
    ph.rsd = object()
    with touch_services("refused") as made:
        await ph.tap(0.5, 0.5)
        assert [len(m.events) for m in made] == [0, 2]
        for state in ("closed here", "closing", "closed by the phone"):
            old = made[-1]
            old._service = Link(state)
            await ph.tap(0.5, 0.5)
            assert made[-1] is not old and len(old.events) == 2 and len(made[-1].events) == 2, state
        n = len(made)
        await ph.tap(0.5, 0.5)
        assert len(made) == n, "a healthy connection was reopened"


@case("HID: a press whose link broke after the write is reported, never pressed twice")
async def _():
    class Lost(Hid):
        async def _send(self, e, down):
            self.events.append((e, down))
            if down:
                raise ConnectionError("link dropped after the write")
    for act in (lambda p: p.tap(0.5, 0.5), lambda p: p.button("home"), lambda p: p.hid_keys("a"), lambda p: p.drag(0.5, 0.8, 0.5, 0.2, 0.01)):
        a, b = Lost(), Hid()
        try:
            await act(phone_with([a, b]))
            raise AssertionError("reported as done")
        except ConnectionError:
            pass
        assert sum(down for _, down in a.events) == 1 and not b.events, (a.events, b.events)


@case("HID: a hung connect is bounded")
async def _():
    class Svc(Hid):
        def __init__(self, rsd):
            super().__init__()

        async def __aenter__(self):
            await asyncio.sleep(60)

        async def __aexit__(self, *a):
            return None
    ph = pmod.Phone(Config())
    ph.rsd = object()
    with patched(pmod, IndigoHIDService=Svc), patched(pmod, OPEN_TIMEOUT_S=0.05):
        try:
            await ph.tap(0.5, 0.5)
            raise AssertionError("tapped")
        except TimeoutError:
            pass


@case("Stop: no gesture, launch, screenshot or runner call after the session ended; the lock button still works")
async def _():
    h = Hid()
    ph = phone_with([h])
    ph.allowed = lambda: False
    sent = []
    ph.wda.base, ph.wda.sid, ph.wda.ok_at = "http://x", "s", time.time()
    ph.wda.client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: sent.append(r.url.path) or httpx.Response(200, json={"value": {}})))

    async def launched(*a):
        sent.append("connect")
        raise ConnectionError("x")
    ph.connect = launched
    for make in (lambda: ph.tap(0.5, 0.5), lambda: ph.drag_pt(1, 2, 3, 4), lambda: ph.hid_keys("a"), lambda: ph.button("home"),
                 lambda: ph.wda.cua({"do": "look"}), lambda: ph.wda.keys("x"), lambda: ph.launch_app("b"), lambda: ph.screenshot()):
        try:
            await make()
            raise AssertionError("went through")
        except pmod.HumanNeeded:
            pass
    assert not h.events and not sent, (h.events, sent)
    await ph.button("lock")
    assert len(h.events) == 2
    await ph.wda.close_session()
    assert sent == ["/session/s"]


async def refused(coro):
    try:
        await coro
    except pmod.HumanNeeded:
        return
    raise AssertionError("went through")


@case("Stop: a touch whose connection was still opening, or was being retried, is not sent")
async def _():
    for first in ("slow", "failed"):
        live, h, opens = [True], Hid(), []
        ph = pmod.Phone(Config())
        ph.allowed = lambda: live[0]

        async def hid():
            opens.append(1)
            live[0] = False
            if first == "failed" and len(opens) == 1:
                raise ConnectionError("open failed")
            return h
        ph.hid = hid
        await refused(ph.tap(0.5, 0.5))
        assert not h.events and len(opens) == 1, (first, h.events, len(opens))


@case("Stop: a drag stops at the next step and lifts the finger; no drag runs longer than the cap")
async def _():
    live, h = [True], Hid()
    ph = phone_with([h])
    ph.allowed = lambda: live[0]
    t = asyncio.create_task(ph._drag(0.5, 0.8, 0.5, 0.2, 0.6, 0.0))
    await asyncio.sleep(0.12)
    live[0] = False
    n = len(h.events)
    await refused(t)
    assert n > 1 and [down for _, down in h.events[n:]] == [False], h.events[n:]
    live[0] = True
    slept, real = [], asyncio.sleep

    async def quick(s, *a):
        slept.append(s)
        await real(0)
    for secs in (3600, float("inf"), float("nan"), -1):
        slept.clear()
        with patched(pmod.asyncio, sleep=quick):
            await ph._drag(0.5, 0.8, 0.5, 0.2, secs, secs)
        assert 0 <= sum(slept) <= 10.01, (secs, sum(slept))


@case("Stop: typing stops before the next key, with every key released")
async def _():
    live, h = [True], Hid()
    ph = phone_with([h])
    ph.allowed = lambda: live[0]
    t = asyncio.create_task(ph.hid_keys("ABCDEF", hold=0.02, gap=0.02))
    await asyncio.sleep(0.05)
    live[0] = False
    n = sum(down for _, down in h.events)
    await refused(t)
    downs = [e for e, down in h.events if down]
    assert n and len(downs) == n and sorted(downs) == sorted(e for e, down in h.events if not down), h.events


@case("Stop: a screenshot, app launch or runner launch still connecting does not go ahead")
async def _():
    live, sent = [True], []

    class Svc:
        def __init__(self, *a):
            pass

        async def __aenter__(self):
            live[0] = False
            return self

        async def __aexit__(self, *a):
            return None

        async def get_screenshot(self):
            sent.append("screenshot")
            return b""

        async def launch_application(self, *a, **k):
            sent.append("launch")

        async def run(self, cfg):
            sent.append("runner")
    ph = pmod.Phone(Config())
    ph.rsd = object()
    ph.allowed = lambda: live[0]
    with patched(pmod, DvtProvider=Svc, Screenshot=Svc, AppServiceService=Svc, XCUITestService=Svc):
        await refused(ph.screenshot())
        live[0] = True
        await refused(ph.launch_app("b"))
        live[0] = False
        await refused(ph._launch(object(), None, time.time()))
        await asyncio.sleep(0)
    assert not sent and ph.runner_task is None, sent


@case("Stop: a Safari click still connecting is not run, and Safari is closed again")
async def _():
    from pymobiledevice3.services import webinspector
    for stop_at in ("tunnel", "connect", "open_app", "start_session"):
        live, log = [True], []

        def at(name):
            log.append(name)
            if name == stop_at:
                live[0] = False

        class Svc:
            def __init__(self, lockdown):
                pass

            async def connect(self):
                at("connect")

            async def open_app(self, *a, **k):
                at("open_app")

            async def automation_session(self, app):
                return self

            async def start_session(self):
                at("start_session")

            async def stop_session(self):
                log.append("stop_session")

            async def execute_script(self, *a):
                log.append("click")
                return "ok"

            async def close(self):
                log.append("closed")

        async def connect():
            at("tunnel")
            return object()

        def check():
            if not live[0]:
                raise pmod.HumanNeeded("ended")
        w = webmod.Web(connect, check=check)
        with patched(webinspector, WebinspectorService=Svc):
            await refused(w.run({"click": "Buy"}))
        after = log[log.index(stop_at) + 1:]
        assert set(after) <= {"stop_session", "closed"} and w.session is None and w.svc is None, (stop_at, log)


@case("Stop: a runner launch in progress gives up at once")
async def _():
    ph = pmod.Phone(Config())
    alive = [True, True, False]
    ph.allowed = lambda: alive.pop(0) if alive else False

    class Svc:
        def __init__(self, rsd):
            pass

        async def run(self, cfg):
            await asyncio.sleep(60)

    async def no(*a, **k):
        return False
    ph.runner_alive = ph.prompt_visible = ph.is_locked = no
    with patched(pmod, XCUITestService=Svc):
        try:
            await ph._launch(object(), None, time.time())
            raise AssertionError("launched")
        except pmod.HumanNeeded:
            pass
        finally:
            ph.runner_task.cancel()


@case("Stop: a Safari wait loop does not reopen Safari")
async def _():
    opened = []

    async def connect():
        opened.append(1)
        raise ConnectionError("x")
    with patched(d, consent_active=lambda: False), patched(d.web, connect=connect, session=None, svc=None):
        try:
            await d.web.js("return 1")
            raise AssertionError("ran")
        except d.HumanNeeded:
            pass
    assert not opened


async def end_with(g, calls, ph_locked=False):
    async def rec(name, v=None):
        calls.append(name)
        return v
    ph = d.phone
    with patched(ph, rsd=object(), stop_runner=lambda kill=True: rec("stop_runner"), button=lambda n: rec("button " + n),
                 close=lambda: rec("close"), is_locked=lambda: rec("is_locked", ph_locked)):
        with patched(d.web, close=lambda: rec("web")), patched(d.pmap, flush=lambda force=False: rec("flush")):
            await g(calls)
            for _ in range(20):
                await asyncio.sleep(0.005)


@case("session end: a request right after the owner's Stop does not make the agent lock the phone in their hand")
async def _():
    calls = []
    with web_gate() as g:
        g.on_end = d._spawn_end

        async def go(calls):
            req, _ = await g.request("a", "r", 5)
            await g.decide(req["id"], "allow")
            await g.stop("stopped from the app", via="app")
            await g.request("b", "another", 5)
        await end_with(go, calls)
    assert "close" in calls and "button lock" not in calls, calls


@case("session end: an agent revoke with no session left cleans up without locking; one that ends a session still locks")
async def _():
    for owner_stopped in (True, False):
        calls = []
        with web_gate() as g:
            g.on_end = d._spawn_end

            async def go(calls):
                req, _ = await g.request("a", "r", 5)
                await g.decide(req["id"], "allow")
                if owner_stopped:
                    await g.stop("stopped from the app", via="app")
                    await asyncio.sleep(0.02)
                    calls.clear()
                await g.stop("ended by the agent", via="agent")
            await end_with(go, calls)
        assert "close" in calls and ("button lock" in calls) is not owner_stopped, (owner_stopped, calls)


@case("session end: an agent revoke during the owner's Stop does not lock the phone")
async def _():
    calls = []
    with web_gate() as g:
        g.on_end = d._spawn_end

        async def go(calls):
            req, _ = await g.request("a", "r", 5)
            await g.decide(req["id"], "allow")
            push = asyncio.Event()
            g._fire_apns = lambda c: (c.close(), push.wait())[1]
            stop = asyncio.create_task(g.stop("stopped from the app", via="app"))
            await asyncio.sleep(0)
            await g.stop("ended by the agent", via="agent")
            push.set()
            await stop
        await end_with(go, calls)
    assert "close" in calls and "button lock" not in calls, calls


@case("session end: late cleanup leaves the next session and its passcode limit alone")
async def _():
    calls = []
    with web_gate() as g:
        g.on_end = d._spawn_end

        async def go(calls):
            req, _ = await g.request("a", "r", 5)
            await g.decide(req["id"], "allow")
            async with d.act_lock:
                await g.stop("ended by the agent", via="agent")
                await asyncio.sleep(0.02)
                req, _ = await g.request("b", "next", 5)
                await g.decide(req["id"], "allow")
                d._init_session()
                d.phone.passcode_left = 0
        await end_with(go, calls)
        d._init_session()
        left = d.phone.passcode_left
    d.keepalive["session"] = None
    assert left == 0 and not {"button lock", "close", "stop_runner"} & set(calls), (left, calls)


@contextlib.contextmanager
def acting(fn):
    with web_gate() as g:
        g.session = {"rid": "x", "agent": "a", "reason": "", "until": time.time() + 60, "started": 0}
        with patched(d, act=fn):
            yield client("127.0.0.1", raise_server_exceptions=False)


@case("retry: an action that reached the phone is never repeated; one that did not is")
async def _():
    runs = []
    d.phone.wda.base, d.phone.wda.sid = "http://x", "s"

    def answer(r):
        runs.append(r.url.path)
        raise httpx.ReadError("cut")

    async def double_tap(op, args):
        d.phone.wda.base, d.phone.wda.sid = "http://x", "s"
        await d.phone.wda.double_tap(1, 2)
    with patched(d.phone.wda, client=httpx.AsyncClient(transport=httpx.MockTransport(answer))), acting(double_tap) as c:
        r = c.post("/act", json={"op": "double_tap", "args": {}})
    assert runs == ["/session/s/wda/doubleTap"] and r.status_code == 500, runs
    tries = []

    async def early(op, args):
        tries.append(op)
        if len(tries) == 1:
            raise wmod.WdaError("runner not reachable")
        return "ok"
    with acting(early) as c:
        assert c.post("/act", json={"op": "tap", "args": {}}).json()["ok"] and len(tries) == 2
    d.phone.wda.base = d.phone.wda.sid = None


@case("retry: a script whose last look failed is not run a second time")
async def _():
    acts = []

    async def act(op, args):
        acts.append(op)
        last.update(targets={}, rows=None)
        return "ok"

    async def snapshot():
        raise wmod.WdaError("runner not reachable (ReadError)")
    last = {"targets": {"e1": {"label": "Go"}}, "rows": [1], "text": "x"}

    async def run(op, args):
        return await smod.Runner(act, snapshot, last).run([{"tap": {"id": "e1"}}])
    with acting(run) as c:
        r = c.post("/act", json={"op": "script", "args": {}}).json()
    assert acts == ["tap"] and r["ok"] and r["result"]["ok"] and "not reachable" in r["result"]["screen_error"], (acts, r)


@case("script: a risky button is refused by what it is, not by what the step called it")
async def _():
    acts = []

    async def act(op, args):
        acts.append((op, args))
    last = {"targets": {"e1": {"label": "Send"}, "e2": {"label": "Weekend"}}, "rows": [1], "text": "x"}
    for tap in ({"id": "e1"}, {"id": "e1", "label": "Weekend"}, "sen"):
        r = await smod.Runner(act, None, last).run([{"tap": tap}])
        assert not r["ok"] and "refused" in r["steps"][0]["error"] and not acts, (tap, acts)
    last["unread"] = True
    assert (await smod.Runner(act, None, last).run([{"tap": {"id": "e2"}}]))["ok"] and len(acts) == 1


SCREEN = {"a": {"id": "a", "label": "Send message", "type": "Button", "x": 10, "y": 300},
          "b": {"id": "b", "label": "Message, 3 new", "type": "Button", "x": 20, "y": 400},
          "f": {"id": "f", "label": "Post a reply", "type": "TextField", "x": 30, "y": 500}}


@contextlib.contextmanager
def screen(targets, tap=None):
    taps = []

    async def ok(*a, **k):
        return None

    async def tap_fast(x, y, expect=None):
        taps.append((x, y))
        return (tap(len(taps)) if tap else None) or {"why": "nav"}

    async def tap_pt(x, y):
        taps.append((x, y))

    async def snapshot():
        return "x"
    keep = dict(d.last)
    d.last.update(targets=targets, rows=[], src=None, quiet=False, text="x", unread=False, scrolled=False, size=None)
    with web_gate() as g, patched(d, ensure_ready=ok, calm=ok, tap_fast=tap_fast, snapshot=snapshot, snapshot_quiet=ok), \
            patched(d.phone, tap_pt=tap_pt), patched(d.cfg, fast=True):
        g.session = {"rid": "A", "agent": "A", "reason": "", "until": time.time() + 60, "started": 1, "rule": None}
        try:
            yield taps
        finally:
            d.last.clear()
            d.last.update(keep)


async def script_tap(tap):
    r = await d.run_script([{"tap": tap}], False)
    return "ok" if r["ok"] else r["steps"][-1]["error"]


@case("script: the send/pay/delete refusal covers the target the tap really lands on")
async def _():
    for tap in ({"id": "gone", "label": "message"}, {"label": "message", "via": "quiet"}, {"id": "gone", "label": "message", "via": "quiet"}):
        with screen(dict(SCREEN)) as taps:
            got = await script_tap(tap)
        assert "refused" in got and not taps, (tap, got, taps)
    with screen(dict(SCREEN)) as taps:
        assert await script_tap({"id": "b"}) == "ok" and taps == [(20, 400)], taps
        await d.act("tap", {"label": "Send message", "observe": False})
        assert taps[1:] == [(10, 300)], "a direct tap the agent names itself is still allowed"
        try:
            d.resolve({"text": "hi", "label": "Send message", "guard": True}, d.TEXT_TYPES)
            raise AssertionError("typed into a send button")
        except smod.ScriptError:
            pass
        assert d.resolve({"text": "hi", "label": "post a", "guard": True}, d.TEXT_TYPES) == (30, 500)


@case("script: the refusal is checked again after a scroll, a moved target and a repeat tap")
async def _():
    safe = {"b": {"id": "b", "label": "Message, 3 new", "type": "Button", "x": 20, "y": 820}}
    risky = {"a": {"id": "a", "label": "Send message", "type": "Button", "x": 10, "y": 300}}

    async def scrolled(label, *a, **k):
        d.last.update(targets=risky, scrolled=True)
        return 10, 300
    with screen(dict(safe)) as taps, patched(d, reveal=scrolled):
        got = await script_tap("message")
        assert "refused" in got and not taps, (got, taps)

    def moved(n):
        d.last["targets"] = risky
        raise KeyError("the screen moved")
    with screen({"b": {**safe["b"], "y": 400}}, moved) as taps:
        got = await script_tap("message")
        assert "refused" in got and taps == [(20, 400)], (got, taps)

    async def near(label, *a, **k):
        d.last["scrolled"] = True
        return 20, 820

    def unchanged(n):
        d.last["targets"] = risky
        return {"why": "same"}
    with screen(dict(safe), unchanged) as taps, patched(d, reveal=near):
        got = await script_tap("message")
        assert "refused" in got and taps == [(20, 820)], (got, taps)


@contextlib.contextmanager
def opening(path, reveal):
    relaunches = []

    async def ok(*a, **k):
        return None

    async def terminate(bundle):
        relaunches.append(bundle)
    with patched(d, activate=ok, go_root=ok, reveal=reveal, shown=lambda *a, **k: "x"), patched(d.web, close=ok), patched(d.phone.wda, terminate=terminate), \
            patched(d.directory, bundle_for=lambda a: "b.app", route=lambda b, p: [{"label": s} for s in path]):
        yield relaunches


async def script_open(path):
    r = await d.run_script([{"open": f"App > {path}"}], False)
    return "ok" if r["ok"] else r["steps"][-1]["error"]


async def reveal_match(label, *a, **k):
    hit = d._match(d.last["targets"], label)
    return hit and (hit["x"], hit["y"])


@case("script: an open step's path never taps a send/pay/delete button")
async def _():
    for is_fast in (True, False):
        with screen(dict(SCREEN)) as taps, opening(["mess"], reveal_match) as relaunches, \
                patched(d, fast=lambda: is_fast), patched(d.phone, smart_tap=d.phone.tap_pt):
            got = await script_open("mess")
            assert "refused" in got and not taps and not relaunches, (is_fast, got, taps, relaunches)
            await d.act("open", {"app": "App > mess", "observe": False})
            assert taps == [(10, 300)], "a direct open the agent names itself is still allowed"


@case("script: an open step that relaunches the app checks its path again before every tap")
async def _():
    safe = {"b": SCREEN["b"]}

    def first(n):
        d.last["targets"] = {}
    with screen(dict(safe), first) as taps, opening(["mess", "gone"], reveal_match) as relaunches:
        async def activate(bundle):
            if relaunches:
                d.last["targets"] = dict(SCREEN)
        with patched(d, activate=activate):
            got = await script_open("mess > gone")
        assert "refused" in got and taps == [(20, 400)] and relaunches == ["b.app"], (got, taps, relaunches)


@case("route: a phone map step never taps or types into a send/pay/delete button")
async def _():
    for is_fast in (True, False):
        with screen(dict(SCREEN)) as taps, patched(d, reveal=reveal_match, fast=lambda: is_fast), patched(d.phone, smart_tap=d.phone.tap_pt):
            ctx = d.RouteCtx()
            for make in (lambda: ctx.tap("mess", None, False), lambda: ctx.type("hi", "Send message")):
                try:
                    await make()
                    raise AssertionError("not refused")
                except smod.ScriptError:
                    pass
            assert not taps, taps
            d.last["targets"] = {"b": SCREEN["b"]}
            assert await ctx.tap("mess", None, False) and taps == [(20, 400)], taps


@case("script: a raw x/y tap anywhere on a send/pay/delete button is refused, read from the current screen")
async def _():
    send = {"a": {"id": "a", "label": "Send, 2 photos", "type": "Button", "x": 350, "y": 800, "rect": [310, 780, 80, 40]}}
    for x, y in ((350, 800), (312, 782), (390, 820)):
        with screen(dict(send)) as taps:
            got = await script_tap({"x": x, "y": y})
            assert "refused" in got and not taps, (x, y, got, taps)
    with screen(dict(send)) as taps:
        assert await script_tap({"x": 300, "y": 800}) == "ok" and taps == [(300, 800)], taps

    async def snapshot():
        d.last["targets"] = dict(send)
        return "x"
    with screen(dict(SCREEN)) as taps, patched(d, snapshot=snapshot):
        r = await d.run_script([{"sleep": 0}, {"tap": {"x": 312, "y": 782}}], False)
        assert not r["ok"] and "refused" in r["steps"][-1]["error"] and not taps, (r, taps)


async def raw_tap_after(*before):
    send = {"a": {"id": "a", "label": "Send", "type": "Button", "x": 350, "y": 800, "rect": [310, 780, 80, 40]}}

    async def snapshot():
        d.last.update(targets=dict(send), rows=[], quiet=False, unread=False)
        return "x"

    async def ok(*a, **k):
        return "ok"

    async def ocr(*a, **k):
        return {}
    words = {"o1": {"id": "o1", "label": "Send", "type": "Text", "x": 350, "y": 800, "rect": [335, 793, 30, 14]}}
    with screen(dict(SCREEN)) as taps, patched(d, snapshot=snapshot, web_run=ok, ax_ms_by_app={"slow.app": 900.0}), \
            patched(d.phone, drag_pt=ok), patched(d.phone.wda, grab_mjpeg=ok), \
            patched(quiet, ocr=ocr, ocr_targets=lambda *a: dict(words)):
        d.last["app"] = "slow.app"
        r = await d.run_script([*before, {"tap": {"x": 312, "y": 782}}], False)
        assert r.get("failed_at") == len(before) and "refused" in r["steps"][-1]["error"] and not taps, (r, taps)


@case("script: a raw x/y tap as the first step looks at the screen first, not at the last one read")
async def _():
    await raw_tap_after()


@case("script: a raw x/y tap after a web step looks at the screen first")
async def _():
    await raw_tap_after({"web": {"click": "x"}})


@case("script: a raw x/y tap after a swipe in a slow app checks real buttons, not the words OCR read")
async def _():
    await raw_tap_after({"swipe": "up"})


@case("script: a risky word is caught before a comma or other punctuation, never inside a longer word")
async def _():
    for label in ("Send", "Send, 2 photos", "send 3", "Delete: draft", "Pay\u2026", "Place order, $12", " Post\nnow"):
        assert smod.risky(label), label
    for label in ("Sender", "Posts", "Payments", "Orders, 3", "Post-it", "Message, Send later", "", None):
        assert not smod.risky(label), label


@case("session: a script or queued action from an ended session never runs inside the next one")
async def _():
    def start(name):
        d.gate.session = {"rid": name, "agent": name, "reason": "", "until": time.time() + 60, "started": time.time(), "rule": None}

    async def post(c, op, args):
        return await c.post("/act", json={"op": op, "args": args})
    web = []

    async def close():
        web.append("closed")
    with screen(dict(SCREEN)) as taps, patched(d.web, close=close):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=d.app, client=("127.0.0.1", 5000)), base_url="http://127.0.0.1") as c:
            old = asyncio.create_task(post(c, "script", {"steps": [{"sleep": 0.15}, {"tap": {"id": "b"}}], "final_snapshot": False}))
            await asyncio.sleep(0.05)
            queued = asyncio.create_task(post(c, "tap", {"id": "b", "observe": False}))
            await asyncio.sleep(0.03)
            start("B")
            r, q = (await old).json(), await queued
            assert not taps and not r["result"]["ok"] and r["result"]["failed_at"] == 1 and q.status_code == 403, (taps, r, q.text)
            assert (await post(c, "tap", {"id": "b", "observe": False})).json()["ok"] and taps == [(20, 400)], taps

            async def run(step):
                start("C")
                return "ok"
            with patched(d.web, run=run):
                await post(c, "web", {"click": "x"})
            assert web == ["closed"], web

        async def stale():
            d.bound_session.set(d.session_key())
            start("D")
            for make in (lambda: d.phone.tap(0.5, 0.5), lambda: d.phone.screenshot(), lambda: d.phone.launch_app("b")):
                await refused(make())
            return True
        assert await asyncio.create_task(stale()) and d.session_live()
        with patched(d.cfg, require_consent=False):
            d.bound_session.set(("dev",))
            d.phone.check_session()


class Tun:
    live = 0
    made = []

    def __init__(self, **k):
        self.rsd = None
        Tun.made.append(self)

    async def aopen(self):
        if Tun.live:
            raise RuntimeError("A userspace tunnel is already active in this process")
        Tun.live += 1
        await asyncio.sleep(0.02)
        self.rsd = object()
        return self.rsd

    async def aclose(self):
        Tun.live, self.rsd = 0, None


@case("tunnel: callers that connect at once share one tunnel")
async def _():
    Tun.live, Tun.made = 0, []
    with patched(pmod, UserspaceRsdTunnel=Tun):
        ph = pmod.Phone(Config(transport="usb"))
        got = await asyncio.gather(*(ph.connect() for _ in range(3)))
    assert len(set(map(id, got))) == 1 and len(Tun.made) == 1


@case("tunnel: one the library tore down (cable pulled) is replaced on the next call")
async def _():
    Tun.live, Tun.made = 0, []
    with patched(pmod, UserspaceRsdTunnel=Tun):
        ph = pmod.Phone(Config(transport="usb"))
        first = await ph.connect()
        await ph.tunnel.aclose()
        second = await ph.connect()
    assert second is not first and len(Tun.made) == 2


@case("tunnel: a full disk while saving the port does not fail a good connection")
async def _():
    Tun.live, Tun.made = 0, []

    async def port(*a, **k):
        return 50000

    def full(*a):
        raise OSError("disk full")
    with patched(pmod, UserspaceRsdTunnel=Tun), patched(pmod.rpdiscover, find_port=port, remember=full):
        ph = pmod.Phone(Config(transport="rp"))
        assert await ph.connect() is ph.rsd and ph.transport == "rp"


class Stubborn:
    def __init__(self, rsd=None):
        pass

    async def run(self, cfg):
        while True:
            try:
                await asyncio.sleep(1.5)
                return
            except asyncio.CancelledError:
                continue


@case("runner: stopping one that ignores cancel is bounded")
async def _():
    ph = pmod.Phone(Config())
    ph.runner_task = asyncio.create_task(Stubborn().run(None))
    await asyncio.sleep(0)
    with patched(pmod, RUNNER_STOP_S=0.05):
        took = clock.stopwatch()
        await ph.stop_runner()
        assert took() < 1 and ph.runner_task is None


@case("runner: cancelling a stop is honoured")
async def _():
    ph = pmod.Phone(Config())
    ph.runner_task = asyncio.create_task(Stubborn().run(None))
    await asyncio.sleep(0)
    t = asyncio.create_task(ph.stop_runner())
    await asyncio.sleep(0.02)
    t.cancel()
    await asyncio.wait({t})
    assert t.cancelled()


@case("runner: the idle stop waits for a call that just started")
async def _():
    log, real = [], asyncio.sleep

    async def stop(kill=True):
        log.append(d.act_lock.locked())
        d.phone.wda.base = None

    async def quick(s):
        await real(0)
    with web_gate(), patched(d.phone, stop_runner=stop), patched(d.cfg, runner_idle_s=1), patched(d.phone.wda, base="http://x"):
        d.keepalive.update(runner_used=0.0, last_act=0.0)
        with patched(d.asyncio, sleep=quick):
            await asyncio.wait_for(d.keepalive_loop(), 1)
    assert log == [True], log


@case("phone state: hung lock and screen reads are bounded")
async def _():
    async def hang(*a, **k):
        await asyncio.sleep(60)

    class Info:
        def __init__(self, rsd):
            pass
        __aenter__ = hang

        async def __aexit__(self, *a):
            return None
    ph = pmod.Phone(Config())
    ph.rsd = object()

    async def state():
        return "locked", []
    ph.read_lock_value, ph.screen_state = hang, state
    with patched(pmod, DeviceInfoService=Info), patched(pmod, READ_TIMEOUT_S=0.05):
        assert await ph.is_locked() is True and ph.lock_read_direct is False
        assert await ph.backlight() is None


class Lockdown:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.queue = asyncio.Queue()
        self.closed = 0

    async def get_value(self, domain=None, key=None):
        delay, value = self.answers.pop(0)
        asyncio.get_running_loop().call_later(delay, self.queue.put_nowait, value)
        return await self.queue.get()

    async def close(self):
        self.closed += 1


@case("phone state: a late reply to an abandoned read is never taken as the answer to the next one")
async def _():
    async def state():
        return "locked", []

    async def record(*a):
        return None
    for transport in ("lan", "rp"):
        shared = Lockdown((0.1, False), (0, True), (0, True))
        own = [Lockdown((0, True), (0.1, False), (0, True)), Lockdown((0, True), (0, {"ExternalConnected": True}))]
        made = []

        async def reader(*a, **k):
            made.append(own[len(made)])
            return made[-1]

        async def service(name):
            return object()
        shared.start_lockdown_service = service
        ph = pmod.Phone(Config(transport=transport, lan_host="x"))
        ph.transport, ph.screen_state = transport, state
        ph.rsd = ph.lockdown = shared
        with patched(pmod, create_using_tcp=reader, create_using_remote=reader, get_preferred_pair_record=record, READ_TIMEOUT_S=0.05):
            got = []
            for _ in range(4):
                got.append((await ph.is_locked(), ph.lock_read_direct))
                await asyncio.sleep(0.07)
            assert got == [(True, False), (True, True), (True, False), (True, True)], (transport, got)
            assert made == own and [o.closed for o in own] == [1, 0] and not shared.closed, (transport, made)
            if transport == "rp":
                assert await ph.charging() is True
            ph.rsd = None
            await ph.close()
            await asyncio.sleep(0.01)
            assert own[1].closed == 1, transport


@case("phone state: a cancelled charging check does not leave its reply for the lock check")
async def _():
    shared, own = Lockdown((0.03, {"ExternalConnected": True}), (0, True)), Lockdown((0, False))

    async def reader(*a, **k):
        return own

    async def service(name):
        return object()
    shared.start_lockdown_service = service
    ph = pmod.Phone(Config(transport="rp"))
    ph.transport, ph.rsd = "rp", shared
    with patched(pmod, create_using_remote=reader):
        t = asyncio.create_task(ph.charging())
        waiting = asyncio.create_task(ph.charging())
        await asyncio.sleep(0.01)
        waiting.cancel()
        t.cancel()
        await asyncio.wait({t, waiting})
        await asyncio.sleep(0.04)
        assert await ph.is_locked() is False and ph.lock_read_direct


def wda_with(answer):
    w = wmod.Wda(Config())
    w.base, w.sid, w.ok_at = "http://x", "s", time.time()
    w.client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    return w


@case("runner client: a timeout is a runner error and the next call checks the runner first")
async def _():
    def slow(r):
        raise httpx.ReadTimeout("")
    w = wda_with(slow)
    try:
        await w.keys("x")
        raise AssertionError("no error")
    except wmod.WdaError as e:
        assert str(e) and "not reachable" not in str(e)
    assert w.ok_at == 0.0


@case("runner client: a broken write or a failed new session is a runner error")
async def _():
    def cut(r):
        raise httpx.WriteError("x")
    for sid in ("s", None):
        w = wda_with(cut)
        w.sid = sid
        try:
            await w.keys("x")
            raise AssertionError("no error")
        except wmod.WdaError as e:
            assert "not reachable" in str(e)
    w = wda_with(lambda r: httpx.Response(500, text="<html>"))
    w.sid = None
    try:
        await w.keys("x")
        raise AssertionError("no error")
    except wmod.WdaError:
        pass


@case("runner client: a session that stays invalid fails instead of recursing")
async def _():
    n = []

    def invalid(r):
        n.append(1)
        if r.url.path == "/session":
            return httpx.Response(200, json={"value": {"sessionId": "s2"}})
        return httpx.Response(404, json={"value": {"error": "invalid session id", "message": "invalid session id"}})
    try:
        await wda_with(invalid).keys("x")
        raise AssertionError("no error")
    except wmod.WdaError:
        assert len(n) < 10, len(n)


@case("video: a frame that did not arrive is None, not the previous picture")
async def _():
    s = wmod.MjpegStream("http://x")
    s.frame, s.seq = b"old", 3
    assert await s.next_frame(after_seq=3, timeout=0.02) == (None, 3)
    s.seq = 4
    assert await s.next_frame(after_seq=3, timeout=0.02) == (b"old", 4)


OCR = """
import json, struct, sys, time
while True:
    h = sys.stdin.buffer.read(4)
    if len(h) < 4: break
    b = sys.stdin.buffer.read(struct.unpack(">I", h)[0]).decode()
    if b == "slow": time.sleep(0.1)
    if b == "hang": time.sleep(60)
    print(json.dumps({"items": [], "got": b, "pad": "x" * (200000 if b == "big" else 0)}), flush=True)
"""


@contextlib.contextmanager
def fake_ocr():
    p = tmp / "ocr"
    p.write_text(f"#!{sys.executable}\n{OCR}")
    p.chmod(0o755)
    quiet._ocr_procs.clear()
    with patched(quiet, OCR_BIN=p, ensure_ocr=lambda: p, _ocr_lock=asyncio.Lock()):
        yield


@case("OCR: a cancelled read never hands its text to the next screen")
async def _():
    with fake_ocr():
        t = asyncio.create_task(quiet.ocr(b"slow"))
        await asyncio.sleep(0.05)
        t.cancel()
        await asyncio.wait({t})
        got = (await quiet.ocr(b"new"))["got"]
        await quiet.close_ocr()
    assert got == "new", got


@case("OCR: a dense screen over 64 KB is read")
async def _():
    with fake_ocr():
        assert (await quiet.ocr(b"big"))["got"] == "big"
        await quiet.close_ocr()


@case("OCR: a hung reader is bounded")
async def _():
    with fake_ocr(), patched(quiet, OCR_TIMEOUT_S=0.05):
        try:
            await quiet.ocr(b"hang")
            raise AssertionError("no error")
        except TimeoutError:
            pass
        finally:
            await quiet.close_ocr()


@case("Safari: a failed start is closed and not reused")
async def _():
    from pymobiledevice3.services import webinspector
    closed = []

    class Session:
        async def start_session(self):
            raise RuntimeError("no window")

        async def stop_session(self):
            closed.append("session")

    class Svc:
        def __init__(self, lockdown):
            pass

        async def connect(self):
            pass

        async def open_app(self, *a, **k):
            return "app"

        async def automation_session(self, app):
            return Session()

        async def close(self):
            closed.append("svc")

    async def connect():
        return object()
    w = webmod.Web(connect)
    with patched(webinspector, WebinspectorService=Svc):
        for _ in range(2):
            try:
                await w.js("return 1")
                raise AssertionError("no error")
            except RuntimeError as e:
                assert str(e) == "no window", e
    assert w.session is None and w.svc is None and closed.count("svc") == 2, closed


@case("Safari: a page that never answers is bounded")
async def _():
    class Session:
        async def execute_script(self, *a):
            await asyncio.sleep(60)
    w = webmod.Web(None)
    w.session = Session()
    with patched(webmod, CALL_TIMEOUT_S=0.05):
        try:
            await w.js("return 1")
            raise AssertionError("no error")
        except TimeoutError:
            pass


@case("shutdown: a waiting agent cannot hold the daemon open", 6)
async def _():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with web_gate(), patched(d, GRACEFUL_STOP_S=0.05):
        conf = d.server_config("127.0.0.1", port)
        srv = d.IdleServer(conf)
        task = asyncio.create_task(srv.serve())
        while not srv.started:
            await asyncio.sleep(0.01)
        async with httpx.AsyncClient() as c:
            wait = asyncio.create_task(c.get(f"http://127.0.0.1:{port}/session/wait", params={"secs": 600}))
            while not srv.server_state.tasks:
                await asyncio.sleep(0.01)
            srv.should_exit = True
            done, _ = await asyncio.wait({task}, timeout=2)
            srv.force_exit = True
            wait.cancel()
            await asyncio.wait({wait, task}, timeout=2)
    assert done, "still serving after 2 s"


@case("MCP: an unreachable daemon or a non-JSON reply is a readable error; a script keeps the consent hint")
async def _():
    from iphone_cua import mcp_server

    def down(r):
        raise httpx.ConnectError("refused")
    for fn, want in ((down, "daemon"), (lambda r: httpx.Response(500, text="Internal Server Error"), "500"),
                     (lambda r: httpx.Response(403, json={"error": "no consent", "hint": "call request_session"}), "request_session")):
        with patched(mcp_server, client=httpx.Client(transport=httpx.MockTransport(fn))):
            for out in (mcp_server._act("tap", label="x"), mcp_server.iphone_script([{"tap": "x"}])):
                assert "ERROR" in out and want in out, out


async def main(cases=None, exit_proc=True):
    todo = CASES if cases is None else cases
    bad = 0
    for name, limit, fn in todo:
        err = None
        t = asyncio.create_task(fn())
        done, _ = await asyncio.wait({t}, timeout=limit)
        if not done:
            err = f"still running after {limit:g} s"
            t.cancel()
            await asyncio.wait({t}, timeout=1)
        elif t.cancelled():
            err = "cancelled"
        elif t.exception():
            err = f"{type(t.exception()).__name__}: {t.exception()}"[:200]
        bad += err is not None
        print("FAIL" if err else "PASS", name, err or "")
    if exit_proc:
        print(f"reliability tests: {len(todo) - bad}/{len(todo)} passed", flush=True)
        os._exit(1 if bad else 0)
    return bad


if __name__ == "__main__":
    clock.run(main())
