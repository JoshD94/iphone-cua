from __future__ import annotations

import asyncio
import contextlib
from enum import IntEnum
import io
import json
import logging
import os
import tempfile
import time
from typing import Optional

from . import prof, rpdiscover
from .config import STATE, Config, passcode
from .keylog import KeyLog
from .wda import Wda, gesture_secs

DIGITIZER_EVENT_START = 0
DIGITIZER_EVENT_POSITION = 1
DIGITIZER_EVENT_END = 2
HID_BUTTON_STATE_DOWN = 1
HID_BUTTON_STATE_UP = 2
KEY_LEFT_SHIFT = 225
ASCII_TO_HID = {
    "a": (4, False), "A": (4, True), "b": (5, False), "B": (5, True), "c": (6, False), "C": (6, True),
    "d": (7, False), "D": (7, True), "e": (8, False), "E": (8, True), "f": (9, False), "F": (9, True),
    "g": (10, False), "G": (10, True), "h": (11, False), "H": (11, True), "i": (12, False), "I": (12, True),
    "j": (13, False), "J": (13, True), "k": (14, False), "K": (14, True), "l": (15, False), "L": (15, True),
    "m": (16, False), "M": (16, True), "n": (17, False), "N": (17, True), "o": (18, False), "O": (18, True),
    "p": (19, False), "P": (19, True), "q": (20, False), "Q": (20, True), "r": (21, False), "R": (21, True),
    "s": (22, False), "S": (22, True), "t": (23, False), "T": (23, True), "u": (24, False), "U": (24, True),
    "v": (25, False), "V": (25, True), "w": (26, False), "W": (26, True), "x": (27, False), "X": (27, True),
    "y": (28, False), "Y": (28, True), "z": (29, False), "Z": (29, True), "1": (30, False), "2": (31, False),
    "3": (32, False), "4": (33, False), "5": (34, False), "6": (35, False), "7": (36, False), "8": (37, False),
    "9": (38, False), "0": (39, False), "!": (30, True), "@": (31, True), "#": (32, True), "$": (33, True),
    "%": (34, True), "^": (35, True), "&": (36, True), "*": (37, True), "(": (38, True), ")": (39, True),
    " ": (44, False), "\t": (43, False), "\n": (40, False), "-": (45, False), "_": (45, True), "=": (46, False),
    "+": (46, True), "[": (47, False), "{": (47, True), "]": (48, False), "}": (48, True), "\\": (49, False),
    "|": (49, True), ";": (51, False), ":": (51, True), "'": (52, False), '"': (52, True), "`": (53, False),
    "~": (53, True), ",": (54, False), "<": (54, True), ".": (55, False), ">": (55, True), "/": (56, False),
    "?": (56, True),
}


class Direction(IntEnum):
    Previous = 3
    Next = 4
    First = 5
    Last = 6


class _LazyTestConfig:
    create_for = None


create_using_remote = None
create_using_tcp = None
create_using_usbmux = None
get_preferred_pair_record = None
tunnel_service = None
DeviceInfoService = None
IndigoHIDService = None
TunnelProvider = None
UserspaceRsdTunnel = None
AccessibilityAudit = None
DvtProvider = None
ProcessControl = None
Screenshot = None
AppServiceService = None
PowerAssertionService = None
TestConfig = _LazyTestConfig
XCUITestService = None
_PMD_LOADED = False


def _load_pmd():
    global _PMD_LOADED
    if _PMD_LOADED:
        return
    from pymobiledevice3.lockdown import create_using_remote as _r, create_using_tcp as _t, create_using_usbmux as _u
    from pymobiledevice3.pair_records import get_preferred_pair_record as _pr
    from pymobiledevice3.remote import tunnel_service as _ts
    from pymobiledevice3.remote.core_device.app_service import AppServiceService as _app
    from pymobiledevice3.remote.core_device.device_info import DeviceInfoService as _di
    from pymobiledevice3.remote.core_device.hid_service import IndigoHIDService as _hid
    from pymobiledevice3.remote.userspace_tunnel import TunnelProvider as _tp, UserspaceRsdTunnel as _ut
    from pymobiledevice3.services.accessibilityaudit import AccessibilityAudit as _ax, Direction as _dir
    from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider as _dvt
    from pymobiledevice3.services.dvt.instruments.process_control import ProcessControl as _pc
    from pymobiledevice3.services.dvt.instruments.screenshot import Screenshot as _sc
    from pymobiledevice3.services.dvt.testmanaged.xcuitest import TestConfig as _tc, XCUITestService as _xc
    from pymobiledevice3.services.power_assertion import PowerAssertionService as _pa

    g = globals()
    for name, val in (
        ("create_using_remote", _r), ("create_using_tcp", _t), ("create_using_usbmux", _u),
        ("get_preferred_pair_record", _pr), ("tunnel_service", _ts), ("DeviceInfoService", _di),
        ("IndigoHIDService", _hid), ("TunnelProvider", _tp), ("UserspaceRsdTunnel", _ut),
        ("AccessibilityAudit", _ax), ("Direction", _dir), ("DvtProvider", _dvt),
        ("ProcessControl", _pc), ("Screenshot", _sc), ("AppServiceService", _app),
        ("PowerAssertionService", _pa), ("TestConfig", _tc), ("XCUITestService", _xc),
    ):
        if g.get(name) is None or (name == "TestConfig" and g.get(name) is _LazyTestConfig and getattr(_LazyTestConfig, "create_for", None) is None) or name == "Direction":
            g[name] = val
    _PMD_LOADED = True

log = logging.getLogger("iphone_cua")
DIGITS = {"1": (0, 0), "2": (0, 1), "3": (0, 2), "4": (1, 0), "5": (1, 1), "6": (1, 2),
          "7": (2, 0), "8": (2, 1), "9": (2, 2), "0": (3, 1)}
LOCK_MARKERS = ("Flashlight", "Camera, Button", "Show Notifications")
PROMPT_MARKERS = ("Enable UI Automation", "Enter iPhone Passcode")
RUNNER_EXE = "WebDriverAgentRunner-Runner"
KEYBOARD_PAGE = 0x07
BUTTONS = {"HOME": (12, 64, 0.05), "LOCK": (12, 48, 0.05), "VOLUME_UP": (12, 233, 0.05),
           "VOLUME_DOWN": (12, 234, 0.05), "MUTE": (12, 226, 0.05), "SIRI": (12, 207, 1.0)}
OPEN_TIMEOUT_S = 10.0
READ_TIMEOUT_S = 8.0
REMOTE_LOCKDOWN = "com.apple.mobile.lockdown.remote.trusted"
RUNNER_STOP_S = 5.0
PAD_WAIT_S = 3.5
PAD_POLL_S = 0.3
PAD_FAST_S = 2.6
PAD_READ_S = 2.0
PAD_SETTLE_S = 0.4
QUICK_READ_S = 1.5
RUNNER_POLL_S = 0.1
BLIND_LIMIT_S = 10.0
PROMPT_HUMAN = "the phone shows 'Enable UI Automation' and asks for the passcode; the owner enters it on the phone, then retry"


class HumanNeeded(Exception):
    pass


def _atomic_write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(data))
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class Guard:
    path = STATE / "passcode_guard.json"

    def read(self):
        if not self.path.exists():
            return {"unverified": 0}
        try:
            d = json.loads(self.path.read_text())
            if isinstance(d, dict) and isinstance(d.get("unverified"), int):
                return d
        except (OSError, ValueError, TypeError):
            pass
        return {"unverified": 99, "corrupt": True}

    def bump(self):
        g = self.read()
        g["unverified"] += 1
        g["at"] = time.time()
        _atomic_write_json(self.path, g)

    def clear(self):
        _atomic_write_json(self.path, {"unverified": 0, "at": time.time()})


async def release(send):
    task = asyncio.ensure_future(send())
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        try:
            await asyncio.wait_for(task, 2)
        except Exception:
            pass
        raise
    except Exception as e:
        log.info("hid release failed: %r", e)


async def press(h, down, up, hold):
    try:
        await down(h)
        await asyncio.sleep(hold)
    finally:
        await release(lambda: up(h))


async def opened(svc):
    await asyncio.wait_for(svc.__aenter__(), OPEN_TIMEOUT_S)
    return svc


def link_closed(svc):
    link = getattr(svc, "_service", None)
    if link is None:
        return False
    return link._writer is None or link._writer.is_closing() or link._reader.at_eof()


class Landed:
    def __init__(self, svc, check):
        self.svc = svc
        self.check = check
        self.n = 0

    def _sending(self, down):
        if down:
            self.check()
            self.n += 1

    async def send_button(self, page, code, state):
        self._sending(state == HID_BUTTON_STATE_DOWN)
        await self.svc.send_button(page, code, state)

    async def send_digitizer(self, x, y, kind, **kw):
        self._sending(kind != DIGITIZER_EVENT_END)
        await self.svc.send_digitizer(x, y, kind, **kw)


class Phone:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.tunnel: Optional[UserspaceRsdTunnel] = None
        self.rsd = None
        self.transport = None
        self.runner_task: Optional[asyncio.Task] = None
        self.runner_launched = 0.0
        self.wda = Wda(cfg)
        self.guard = Guard()
        self.lock = asyncio.Lock()
        self.connect_lock = asyncio.Lock()
        self.moves = 0
        self.timings = {}
        self.lockdown = None
        self.read_lock = asyncio.Lock()
        self._reader = None
        self._spoiled = None
        self._closing = set()
        self.size = (402.0, 874.0)
        self._hid_svc = None
        self._hid_used = 0.0
        self._sc_dvt = None
        self._sc = None
        self._sc_used = 0.0
        self._ax = None
        self._quick_reads = False
        self.laps = None
        self.seen = {}
        self.passcode_left = 0
        self.allowed = lambda: True
        self.wda.check = self.check_session
        self.lock_read_direct = False
        self.prompt_left = 0
        self.prompt_at = 0.0
        self.prompt_err = ""

    async def _lan_provider(self):
        if get_preferred_pair_record is None or create_using_tcp is None or TunnelProvider is None or tunnel_service is None:
            _load_pmd()
        rec = await get_preferred_pair_record(self.cfg.udid, STATE)
        ld = await create_using_tcp(self.cfg.lan_host, identifier=self.cfg.udid, pair_record=rec, autopair=False, keep_alive=True)
        self.lockdown = ld
        return TunnelProvider(await tunnel_service.CoreDeviceTunnelProxy.create(ld), ld)

    def check_session(self):
        if not self.allowed():
            raise HumanNeeded("the session ended; stopped before touching the phone")

    def tunnel_gone(self):
        return self.rsd is None or (self.tunnel is not None and self.tunnel.rsd is None)

    async def connect(self):
        async with self.connect_lock:
            if self.rsd is not None and not self.tunnel_gone():
                return self.rsd
            if self.rsd is not None:
                log.info("the tunnel went away; opening a new one")
                self._drop_reader()
                self.tunnel = self.rsd = self.transport = self._hid_svc = self._sc_dvt = self._sc = None
            return await self._connect()

    async def _connect(self):
        if UserspaceRsdTunnel is None:
            _load_pmd()
        order = {"usb": ["usb"], "lan": ["lan"], "rp": ["rp"]}.get(self.cfg.transport, ["usb", "rp", "lan"])
        errors = []
        for t in order:
            t0 = time.time()
            try:
                if t == "usb":
                    tun = UserspaceRsdTunnel(serial=self.cfg.udid)
                elif t == "rp":
                    port = await rpdiscover.find_port(self.cfg.rp_host, self.cfg.rp_port)
                    self.timings["port_s"] = round(time.time() - t0, 2)
                    tun = UserspaceRsdTunnel(serial=self.cfg.udid, remotepairing_address=(self.cfg.rp_host, port))
                else:
                    tun = UserspaceRsdTunnel(provider_factory=self._lan_provider)
                self.rsd = await asyncio.wait_for(tun.aopen(), 20)
                self.tunnel, self.transport = tun, t
                if t == "rp":
                    with contextlib.suppress(OSError):
                        rpdiscover.remember(self.cfg.rp_host, port)
                self.timings["tunnel_s"] = round(time.time() - t0, 2)
                return self.rsd
            except Exception as e:
                errors.append(f"{t}: {type(e).__name__} {e}")
        raise ConnectionError("; ".join(errors))

    async def reset_tunnel(self, why=""):
        log.info("tunnel reset: %s", why)
        self.timings["tunnel_resets"] = self.timings.get("tunnel_resets", 0) + 1
        self._drop_reader()
        tun, self.tunnel, self.rsd, self._hid_svc, self._sc_dvt, self._sc = self.tunnel, None, None, None, None, None
        if self.runner_task and not self.runner_task.done():
            self.runner_task.cancel()
        if tun:
            try:
                await asyncio.wait_for(tun.aclose(), 3)
            except Exception:
                pass

    async def close(self):
        self._drop_reader()
        await self.close_hid()
        await self.close_screenshot()
        tun, self.tunnel, self.rsd, self.transport = self.tunnel, None, None, None
        if tun:
            try:
                await asyncio.wait_for(tun.aclose(), 3)
            except Exception:
                pass

    async def disconnect(self):
        if self.rsd is None:
            return
        try:
            await asyncio.wait_for(self.stop_runner(), 12)
        except Exception as e:
            log.info("stop on shutdown failed: %r", e)
        await self.close()

    async def _read_captions(self, ax, n, timeout, stop_if):
        out = []
        try:
            for _ in range(n):
                cap = (await ax.move_focus_and_wait(Direction.Next, timeout=timeout)).caption or ""
                out.append(cap)
                if stop_if and stop_if(cap):
                    break
        except TimeoutError:
            pass
        return out

    async def captions(self, n=8, timeout=2.0, stop_if=None):
        if self._ax is not None:
            return await self._read_captions(self._ax, n, timeout, stop_if)
        if AccessibilityAudit is None:
            _load_pmd()
        ax = AccessibilityAudit(await self.connect())
        try:
            await ax.__aenter__()
            return await self._read_captions(ax, n, timeout, stop_if)
        finally:
            await self._close_ax(ax)

    @staticmethod
    def _entered(caption):
        head, sep, tail = caption.partition(" of ")
        n = head.split(", ")[-1]
        return int(n) if sep and "values entered" in tail and n.isdecimal() else None

    async def entered_count(self, timeout=2.0, tries=(4, 16, 16)):
        for n in tries:
            caps = await self.captions(n, timeout=timeout, stop_if=lambda c: self._entered(c) is not None)
            if caps and self._entered(caps[-1]) is not None:
                return self._entered(caps[-1])
            if len(caps) < n:
                await asyncio.sleep(0.08)
        return None

    async def _pad_count(self, secs):
        t0 = time.time()
        fast_end = t0 + min(secs, PAD_FAST_S)
        end = t0 + secs
        while time.time() < end:
            timeout = PAD_POLL_S if time.time() < fast_end else PAD_READ_S
            n = await self.entered_count(timeout=timeout, tries=(16,))
            if n is not None:
                return n
        return await self.entered_count(timeout=PAD_READ_S, tries=(16,))

    async def _quick_count(self):
        if self._ax is None or not self._quick_reads:
            return None
        caps = []
        with contextlib.suppress(TimeoutError):
            for way in (Direction.Next, Direction.Previous):
                caps.append((await self._ax.move_focus_and_wait(way, timeout=QUICK_READ_S)).caption or "")
        n = self._entered(caps[-1]) if len(caps) == 2 else None
        self._quick_reads = n is not None
        return n

    async def _confirm_count(self, want):
        n = await self._quick_count()
        # Why: a late focus reply can only show fewer digits than are typed, so a low quick read is checked with a full one.
        if n is None or n < want:
            n = await self.entered_count()
        return n

    async def _open_ax(self):
        ax = None
        try:
            if AccessibilityAudit is None:
                _load_pmd()
            ax = AccessibilityAudit(self.rsd)
            return await asyncio.wait_for(ax.__aenter__(), OPEN_TIMEOUT_S)
        except BaseException as e:
            if ax is not None:
                await self._close_ax(ax)
            if not isinstance(e, Exception):
                raise
            log.info("accessibility link failed: %r", e)
            return None

    @staticmethod
    async def _close_ax(ax):
        with contextlib.suppress(Exception):
            await asyncio.wait_for(ax.__aexit__(None, None, None), 2)

    async def is_locked(self):
        async with prof.span("lockcheck"):
            v = await self._is_locked()
        self.seen["locked"] = (v, time.time())
        return v

    def fresh(self, key, max_age):
        v = self.seen.get(key)
        return v[0] if v and time.time() - v[1] < max_age else None

    def _locked_from(self, value):
        self.lock_read_direct = isinstance(value, bool)
        return value is not False

    def _check_allowed(self):
        if not self.allowed():
            raise HumanNeeded("the session ended; no passcode digit is typed")

    def _later(self, coro):
        task = asyncio.create_task(coro)
        self._closing.add(task)
        task.add_done_callback(lambda t: (self._closing.discard(t), t.cancelled() or t.exception()))

    def _drop_reader(self):
        conn, self._reader = self._reader, None
        if conn is not None:
            self._later(asyncio.wait_for(conn.close(), 3))

    def lap(self, name):
        if self.laps is not None:
            self.laps.lap(name)

    @contextlib.contextmanager
    def _clock(self, what, laps=None):
        if self.laps is not None:
            yield
            return
        self.laps = laps = laps or prof.Laps()
        end = "done"
        try:
            yield
        except BaseException as e:
            end = f"stopped ({type(e).__name__})"
            raise
        finally:
            self.laps = None
            laps.lap("rest")
            self.timings[f"{what}_stages"] = laps.stages()
            log.info("%s %s in %.2fs: %s", what, end, laps.total(), laps.line())

    async def _open_reader(self):
        if self.transport == "rp":
            if create_using_remote is None:
                _load_pmd()
            svc = await self.rsd.start_lockdown_service(REMOTE_LOCKDOWN)
            return await create_using_remote(svc, identifier=self.cfg.udid)
        if get_preferred_pair_record is None or create_using_tcp is None:
            _load_pmd()
        rec = await get_preferred_pair_record(self.cfg.udid, STATE)
        return await create_using_tcp(self.cfg.lan_host, identifier=self.cfg.udid, pair_record=rec, autopair=False, keep_alive=True)

    def _shared_link(self):
        return self.rsd if self.transport == "rp" else self.lockdown

    async def _read_shared(self, **query):
        async with self.read_lock:
            shared = self._shared_link()
            conn = self._reader or shared
            if conn is self._spoiled:
                conn = self._reader = await self._open_reader()
                if shared is not self._shared_link():
                    self._drop_reader()
                    raise ConnectionError("the tunnel changed while a new lock reader was opening")
            try:
                return await conn.get_value(**query)
            except BaseException:
                # Why: an unfinished read leaves its reply queued, and the next read would take it as its own answer.
                if conn is self._reader:
                    self._drop_reader()
                else:
                    self._spoiled = conn
                raise

    async def read_lock_value(self):
        if self.rsd is None and self.cfg.transport != "usb":
            await self.connect()
        if self.transport == "rp" and self.rsd is not None:
            return await self._read_shared(key="PasswordProtected")
        if self.lockdown is None or self.transport == "usb":
            if create_using_usbmux is None:
                _load_pmd()
            ld = await create_using_usbmux(serial=self.cfg.udid)
            try:
                return await ld.get_value(key="PasswordProtected")
            finally:
                await ld.close()
        return await self._read_shared(key="PasswordProtected")

    async def _is_locked(self):
        self.lock_read_direct = False
        try:
            if self.rsd is None and self.cfg.transport != "usb":
                await self.connect()
            return self._locked_from(await asyncio.wait_for(self.read_lock_value(), READ_TIMEOUT_S))
        except Exception:
            state, _ = await asyncio.wait_for(self.screen_state(), 30)
            return state != "unlocked"

    async def charging(self):
        if self.transport == "rp":
            if self.rsd is None:
                await self.connect()
            v = await self._read_shared(domain="com.apple.mobile.battery")
        else:
            if create_using_usbmux is None:
                _load_pmd()
            ld = await create_using_usbmux(serial=self.cfg.udid)
            try:
                v = await ld.get_value(domain="com.apple.mobile.battery")
            finally:
                await ld.close()
        return bool(v.get("ExternalConnected") or v.get("BatteryIsCharging"))

    async def screen_state(self):
        caps = await self.captions(6)
        if not caps:
            return "unknown", caps
        if any(m in c for c in caps for m in PROMPT_MARKERS):
            return "automation_prompt", caps
        if any("values entered" in c for c in caps):
            return "passcode", caps
        if any(m in c for c in caps for m in LOCK_MARKERS):
            return "locked", caps
        return "unlocked", caps

    async def close_hid(self):
        svc, self._hid_svc = self._hid_svc, None
        if svc is not None:
            try:
                await asyncio.wait_for(svc.__aexit__(None, None, None), 2)
            except Exception:
                pass
            log.info("hid closed")

    def hid_idle(self):
        return self._hid_svc is not None and time.time() - self._hid_used > self.cfg.hid_idle_s

    async def hid(self):
        if self.hid_idle() or link_closed(self._hid_svc):
            await self.close_hid()
        if self._hid_svc is None:
            if IndigoHIDService is None:
                _load_pmd()
            t0 = time.time()
            self._hid_svc = await opened(IndigoHIDService(await self.connect()))
            self.timings["hid_connect_s"] = round(time.time() - t0, 2)
        return self._hid_svc

    async def _hid_call(self, fn, timeout=5, check=None):
        check = check or self.check_session
        for attempt in range(2):
            h = None
            check()
            try:
                async with prof.span("hid"):
                    h = Landed(await self.hid(), check)
                    check()
                    out = await asyncio.wait_for(fn(h), timeout)
                self._hid_used = time.time()
                return out
            except HumanNeeded:
                raise
            except Exception as e:
                log.info("hid call failed: %r", e)
                if "dial plane is closed" in str(e) or "terminated" in str(e).lower():
                    await self.reset_tunnel(repr(e))
                self.timings["hid_resets"] = self.timings.get("hid_resets", 0) + 1
                await self.close_hid()
                if attempt or (h and h.n):
                    raise
            finally:
                self.moves += h.n if h else 0

    async def button(self, name):
        page, code, hold = BUTTONS[name.upper()]
        await self._hid_call(lambda h: press(h, lambda s: s.send_button(page, code, HID_BUTTON_STATE_DOWN),
                                             lambda s: s.send_button(page, code, HID_BUTTON_STATE_UP), hold),
                             check=(lambda: None) if name.upper() == "LOCK" else None)

    async def tap(self, x, y, hold=0.04):
        await self._hid_call(lambda h: press(h, lambda s: s.send_digitizer(x, y, DIGITIZER_EVENT_START),
                                             lambda s: s.send_digitizer(x, y, DIGITIZER_EVENT_END), hold))

    async def backlight(self):
        try:
            async with prof.span("backlight"):
                if DeviceInfoService is None:
                    _load_pmd()
                rsd = await self.connect()
                async with asyncio.timeout(READ_TIMEOUT_S), DeviceInfoService(rsd) as d:
                    v = (await d.get_display_info()).get("backlightState")
            self.seen["backlight"] = (v, time.time())
            return v
        except Exception:
            return None

    async def smart_tap(self, x, y):
        await self.tap_pt(x, y)
        return "hid"

    async def tap_pt(self, x, y):
        W, H = self.size
        await self.tap(min(max(x / W, 0.0), 1.0), min(max(y / H, 0.0), 1.0))

    async def _drag(self, a, b, e, f, duration, hold, steps=12):
        duration, hold = gesture_secs(duration), gesture_secs(hold)
        end = [a, b]
        W, H = self.size
        bx = (1.0 / W if e < a else (-1.0 / W if e > a else 0.0))
        by = (1.0 / H if f < b else (-1.0 / H if f > b else 0.0))

        async def go(h):
            try:
                await h.send_digitizer(a, b, DIGITIZER_EVENT_START)
                for i in range(1, steps + 1):
                    await asyncio.sleep(duration / steps)
                    u = i / steps
                    t = 1 - (1 - u) ** 3 if hold > 0 else u
                    end[:] = [a + (e - a) * t, b + (f - b) * t]
                    await h.send_digitizer(*end, DIGITIZER_EVENT_POSITION)
                n_hold = round(hold / 0.05) if hold >= 0.05 else (1 if hold > 0 else 0)
                dt = 0.05 if hold >= 0.05 else hold
                # Why: iOS UIScrollView ignores identical-position hold samples in velocity estimation; a 1 pt reverse tick zeroes lift velocity.
                for k in range(n_hold):
                    await asyncio.sleep(dt)
                    px, py = (e + bx, f + by) if k == 0 and n_hold >= 2 else (e, f)
                    end[:] = [min(max(px, 0.0), 1.0), min(max(py, 0.0), 1.0)]
                    await h.send_digitizer(*end, DIGITIZER_EVENT_POSITION)
            finally:
                await release(lambda: h.send_digitizer(*end, DIGITIZER_EVENT_END))

        await self._hid_call(go, timeout=duration + hold + 5)

    async def drag_pt(self, x1, y1, x2, y2, duration=0.18, hold=0.10):
        W, H = self.size
        c = lambda v, m: min(max(v / m, 0.0), 1.0)
        await self._drag(c(x1, W), c(y1, H), c(x2, W), c(y2, H), duration, hold)

    async def drag(self, x1, y1, x2, y2, duration=0.3):
        await self._drag(x1, y1, x2, y2, duration, 0.0)

    @staticmethod
    def hid_typable(text):
        return all(c == "\n" or c in ASCII_TO_HID for c in text)

    async def hid_keys(self, text, hold=0.03, gap=0.02):
        bad = [c for c in text if c != "\n" and c not in ASCII_TO_HID]
        if bad:
            raise ValueError(f"HID typing supports ASCII only; got {bad[:3]}")

        async def key(h, usage, shift):
            try:
                if shift:
                    await h.send_button(KEYBOARD_PAGE, KEY_LEFT_SHIFT, HID_BUTTON_STATE_DOWN)
                await h.send_button(KEYBOARD_PAGE, usage, HID_BUTTON_STATE_DOWN)
                await asyncio.sleep(hold)
            finally:
                await release(lambda: h.send_button(KEYBOARD_PAGE, usage, HID_BUTTON_STATE_UP))
                if shift:
                    await release(lambda: h.send_button(KEYBOARD_PAGE, KEY_LEFT_SHIFT, HID_BUTTON_STATE_UP))

        async def go(h):
            for ch in text:
                self.check_session()
                usage, shift = (0x28, False) if ch == "\n" else ASCII_TO_HID[ch]
                await key(h, usage, shift)
                await asyncio.sleep(gap)

        await self._hid_call(go, timeout=5 + len(text) * 0.2)

    def sc_idle(self):
        return self._sc is not None and time.time() - self._sc_used > self.cfg.hid_idle_s

    def _take_screenshot_links(self):
        sc, dvt, self._sc, self._sc_dvt = self._sc, self._sc_dvt, None, None
        return sc, dvt

    async def close_screenshot(self):
        await self._close_links(*self._take_screenshot_links())

    @staticmethod
    async def _close_links(*links):
        for obj in links:
            if obj is not None:
                try:
                    await asyncio.wait_for(obj.__aexit__(None, None, None), 2)
                except Exception:
                    pass

    async def screenshot(self):
        for attempt in range(2):
            self.check_session()
            try:
                async with prof.span("screenshot"):
                    if self.sc_idle():
                        await self.close_screenshot()
                    if self._sc is None:
                        if DvtProvider is None or Screenshot is None:
                            _load_pmd()
                        dvt = await opened(DvtProvider(await self.connect()))
                        try:
                            sc = await opened(Screenshot(dvt))
                        except BaseException:
                            with contextlib.suppress(Exception):
                                await asyncio.wait_for(dvt.__aexit__(None, None, None), 2)
                            raise
                        self._sc_dvt, self._sc = dvt, sc
                    self.check_session()
                    out = await asyncio.wait_for(self._sc.get_screenshot(), 10)
                self._sc_used = time.time()
                return out
            except HumanNeeded:
                raise
            except asyncio.CancelledError:
                self._later(self._close_links(*self._take_screenshot_links()))
                raise
            except Exception as e:
                log.info("screenshot failed: %r", e)
                await self.close_screenshot()
                if attempt:
                    raise

    async def prompt_visible(self):
        from PIL import Image
        with Image.open(io.BytesIO(await self.screenshot())) as im:
            W, H = im.size
            x0, x1 = int(0.44 * W), int(0.56 * W)
            y0, y1 = int(0.13 * H), int(0.21 * H)
            nx = (x1 - x0 + 2) // 3
            ny = (y1 - y0 + 2) // 3
            if nx <= 0 or ny <= 0:
                return False
            roi = im.crop((x0, y0, x0 + (nx - 1) * 3 + 1, y0 + (ny - 1) * 3 + 1)).convert("RGB")
            rw = roi.width
            raw = roi.tobytes()
        row_bytes = rw * 3
        hits = 0
        total = nx * ny
        for row_off in range(0, ny * 3 * row_bytes, 3 * row_bytes):
            end = row_off + nx * 9
            rs = raw[row_off:end:9]
            gs = raw[row_off + 1:end + 1:9]
            bs = raw[row_off + 2:end + 2:9]
            for r, g, b in zip(rs, gs, bs):
                if b > 200 and r < 80 and 90 < g < 170:
                    hits += 1
        return hits / total > 0.12

    def _key_xy(self, digit, rows):
        r, c = DIGITS[digit]
        return self.cfg.key_cols[c], rows[r]

    async def _take_passcode(self):
        self._check_allowed()
        if not self.cfg.auto_unlock:
            raise HumanNeeded("phone is locked and auto_unlock is off")
        code = passcode()
        if not code:
            raise HumanNeeded("phone is locked and no passcode is stored; the owner unlocks it")
        if self.guard.read()["unverified"] >= self.cfg.max_unverified_submits:
            raise HumanNeeded("passcode guard tripped (possible failed attempts); the owner must unlock by hand once")
        if self.passcode_left < 1:
            raise HumanNeeded("phone is locked and this session's passcode entry was used without a confirmed unlock; the owner unlocks it by hand")
        bl = await self.backlight()
        if bl != "off":
            raise HumanNeeded(f"phone is locked with its screen {bl or 'state unknown'}; the owner may be using it, so the "
                              "agent won't type the passcode. Retry once the screen is off, or ask him to unlock")
        self.passcode_left -= 1
        self.lap("screen_off")
        return code

    async def _answer_prompt(self, seen_at=None):
        if not self.cfg.auto_unlock:
            return "auto_unlock is off"
        code = passcode()
        if not code:
            return "no stored passcode"
        if self.guard.read()["unverified"] >= self.cfg.max_unverified_submits:
            return "passcode guard tripped; the owner must enter it by hand once"
        if self.prompt_left < 1:
            return f"this session's one prompt answer is used ({self.prompt_err})" if self.prompt_err else "this session's one prompt answer is used"
        self.prompt_left -= 1
        rows = self.cfg.prompt_rows
        async with KeyLog(await self.connect()) as keys:
            if not await keys.wait_flowing(self.cfg.prompt_log_wait_s):
                return f"phone key log not flowing (pid {keys.pid}); nothing typed"
            if hasattr(keys, "wait_ready"):
                await keys.wait_ready(seen_at=seen_at)
            if not await self.prompt_visible():
                return "prompt went away; nothing typed"
            await self._wake_for_keys()
            if hasattr(keys, "reset_count"):
                keys.reset_count()
            start = keys.keys
            for i, d in enumerate(code[:-1]):
                if not self.allowed():
                    return "the session ended; stopped before submitting"
                await self.tap(*self._key_xy(d, rows))
                n = await keys.wait_keys(start + i + 1, 3.0) - start
                if n != i + 1:
                    extra = f" [{keys.diag()}]" if hasattr(keys, "diag") else ""
                    return f"key {i} not confirmed in the phone log ({n}){extra}; stopped before submitting"
            if not self.allowed():
                return "the session ended; stopped before submitting"
            self.guard.bump()
            await self.tap(*self._key_xy(code[-1], rows))
            await keys.wait_keys(start + len(code), 0.5)
        log.info("automation prompt answered: %d keys confirmed, submitted", len(code) - 1)
        return None

    async def _wake_for_keys(self):
        if await self.backlight() != "activeOn":
            await self.tap(0.5, 0.3)
            await asyncio.sleep(0.35)

    async def _pad_via_wda(self):
        import xml.etree.ElementTree as ET
        x = await self.wda.source_xml()
        root = ET.fromstring(x.encode())
        keys, entered = {}, None
        for n in root.iter():
            a = n.attrib
            t = a.get("type", "")
            if t in ("XCUIElementTypeKey", "XCUIElementTypeButton") and len(a.get("label", "")) == 1 and a["label"].isdigit():
                keys[a["label"]] = (float(a["x"]) + float(a["width"]) / 2, float(a["y"]) + float(a["height"]) / 2)
            if t == "XCUIElementTypeSecureTextField" and "values entered" in (a.get("value") or ""):
                entered = int(a["value"].split(" ")[0])
        return keys, entered

    async def _unlock_wda(self, code, t0):
        keys, entered = {}, None
        for attempt in range(2):
            await self.button("home")
            await asyncio.sleep(1.0)
            await self.drag(0.5, 0.97, 0.5, 0.3, 0.4)
            for _ in range(6):
                await asyncio.sleep(0.3)
                keys, entered = await self._pad_via_wda()
                if entered == 0 and all(d in keys for d in code):
                    break
            log.info("pad attempt=%d keys=%d entered=%s", attempt, len(keys), entered)
            if entered == 0 and all(d in keys for d in code):
                break
        else:
            raise HumanNeeded("passcode keypad did not appear; stopped before typing any digit")
        for i, d in enumerate(code[:-1]):
            self._check_allowed()
            await self.tap_pt(*keys[d])
            await asyncio.sleep(0.3)
            _k, entered = await self._pad_via_wda()
            if entered != i + 1:
                raise HumanNeeded(f"digit {i} did not register; stopped before submitting")
        return await self._submit(code, lambda: self.tap_pt(*keys[code[-1]]), t0)

    async def _unlock_hid(self, code, t0):
        opening = asyncio.create_task(self._open_ax()) if self.rsd is not None else None
        self._quick_reads = True
        try:
            for attempt in range(2):
                await self.button("home")
                await asyncio.sleep(0.35)
                await self.drag(0.5, 0.99, 0.5, 0.4, 0.20)
                if opening is not None and self._ax is None:
                    self._ax = await opening
                self.lap("wake")
                entered = await self._pad_count(PAD_WAIT_S)
                self.lap("keypad")
                if entered == 0:
                    # Why: no phone log shows a keypad taking a tap this early, and the owner may start typing meanwhile.
                    await asyncio.sleep(PAD_SETTLE_S)
                    entered = await self._confirm_count(0)
                    self.lap("settle")
                if entered == 0:
                    break
            else:
                raise HumanNeeded("passcode keypad did not appear; stopped before typing any digit")
            rows = self.cfg.lock_rows
            for i, d in enumerate(code[:-1]):
                self._check_allowed()
                await self.tap(*self._key_xy(d, rows))
                await asyncio.sleep(0.10)
                n = await self._confirm_count(i + 1)
                if n != i + 1:
                    raise HumanNeeded(f"digit {i} did not register as expected ({n}); stopped before submitting")
            self.lap("digits")
        finally:
            ax, self._ax, self._quick_reads = self._ax, None, False
            if opening is not None and not opening.done():
                opening.cancel()
                await asyncio.wait({opening}, timeout=2)
            elif opening is not None and ax is None and not opening.cancelled() and opening.exception() is None:
                ax = opening.result()
            if ax is not None:
                self._later(self._close_ax(ax))
        return await self._submit(code, lambda: self.tap(*self._key_xy(code[-1], rows)), t0)

    async def _submit(self, code, last_key, t0):
        self._check_allowed()
        self.guard.bump()
        await last_key()
        for _ in range(40):
            await asyncio.sleep(0.08)
            if not await self.is_locked() and self.lock_read_direct:
                self.guard.clear()
                self.passcode_left = 1
                self.lap("submit")
                self.timings["unlock_s"] = round(time.time() - t0, 2)
                return {"state": "unlocked", "s": self.timings["unlock_s"]}
        raise HumanNeeded("unlock not confirmed after submitting; the owner must unlock by hand")

    async def unlock(self):
        with self._clock("unlock"):
            t0 = time.time()
            locked = await self.is_locked()
            self.lap("lock")
            if not locked:
                return {"state": "unlocked", "s": 0}
            code = await self._take_passcode()
            if await self.runner_alive():
                return await self._unlock_wda(code, t0)
            return await self._unlock_hid(code, t0)

    async def runner_alive(self):
        return await self.wda.ping()

    async def start_runner(self):
        async with self.lock:
            laps = prof.Laps()
            if await self.runner_alive():
                self.prompt_at = 0.0
                return {"runner": "already-up"}
            laps.lap("ping")
            with self._clock("cold_start", laps):
                return await self._start_runner(time.time())

    async def _start_runner(self, t0):
        answered = False
        if self.runner_task and not self.runner_task.done() and time.time() - self.runner_launched < 180:
            if await self._wait_wda(4):
                return await self._runner_up(t0, False)
            if await self.prompt_visible():
                await self._prompt_up("while the last launch waits")
                answered = True
                if await self._wait_runner(20):
                    return await self._runner_up(t0, True)
        if self.prompt_at and not answered:
            if await self.prompt_visible():
                await self._prompt_up("before relaunch")
                answered = True
            elif time.time() - self.prompt_at < self.cfg.prompt_relaunch_s:
                wait = self.cfg.prompt_relaunch_s - (time.time() - self.prompt_at)
                raise HumanNeeded(f"{PROMPT_HUMAN} (the last runner launch hit the prompt; the next one is allowed "
                                  f"in {wait:.0f} s)")
        self.lap("last_launch")
        rsd = await self.connect()
        self.lap("tunnel")
        if self.runner_task and self.runner_task.done() and not self.runner_task.cancelled() and self.runner_task.exception() is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.kill_runner_procs(), 5)
            self.runner_task = None
        if self.runner_task and not self.runner_task.done():
            self.runner_task.cancel()
        if TestConfig is None or getattr(TestConfig, "create_for", None) is None:
            _load_pmd()
        cfg, locked = await asyncio.gather(
            TestConfig.create_for(rsd, runner_bundle_id=self.cfg.runner_bundle),
            self.is_locked(),
        )
        self.lap("config")
        if self.cfg.wda_bind_ip:
            cfg.runner_app_env = {"USE_IP": self.cfg.wda_bind_ip}
        if locked:
            await self.unlock()
        hold = asyncio.create_task(self.hold_awake(60))
        try:
            return await self._launch(rsd, cfg, t0, answered)
        finally:
            hold.cancel()

    async def _prompt_up(self, when):
        self.lap("prompt_shown")
        why = await self._answer_prompt(time.time())
        self.lap("prompt_answer")
        if why is None:
            self.prompt_err = ""
            return
        if not why.startswith("this session's one prompt answer is used"):
            self.prompt_err = why
        self.prompt_at = time.time()
        log.info("automation prompt up %s; not answered (%s); waiting for the owner", when, why)
        raise HumanNeeded(f"{PROMPT_HUMAN} (auto-answer: {why})")

    def _spawn_runner(self, rsd, cfg):
        self.check_session()
        if XCUITestService is None:
            _load_pmd()
        self.runner_task = asyncio.create_task(XCUITestService(rsd).run(cfg), name="xctrunner")
        self.runner_task.add_done_callback(self._runner_ended)
        self.runner_launched = time.time()

    @staticmethod
    def _runner_ended(task):
        if not task.cancelled() and task.exception() is not None:
            log.info("runner task ended: %s: %s", type(task.exception()).__name__, task.exception())

    async def _runner_up(self, t0, answered):
        if answered:
            self.guard.clear()
        self.prompt_at = 0.0
        self.prompt_err = ""
        self.lap("runner_up")
        self.timings["runner_start_s"] = round(time.time() - t0, 2)
        return {"runner": "up", "s": self.timings["runner_start_s"], "transport": self.transport,
                **({"prompt": "answered"} if answered else {})}

    async def _wait_runner(self, secs):
        end = time.time() + secs
        while time.time() < end and self.runner_task and not self.runner_task.done():
            if await self.runner_alive():
                return True
            await asyncio.sleep(RUNNER_POLL_S)
        return False

    def _runner_exit(self):
        if self.runner_task.cancelled():
            return "cancelled"
        exc = self.runner_task.exception()
        return f"{type(exc).__name__}: {exc}"

    async def _until_up(self):
        while not await self.runner_alive():
            await asyncio.sleep(RUNNER_POLL_S)

    @staticmethod
    async def _unless_up(up, coro):
        task = asyncio.ensure_future(coro)
        try:
            await asyncio.wait({task, up}, return_when=asyncio.FIRST_COMPLETED)
            return task.result() if task.done() else None
        finally:
            if not task.done():
                task.cancel()
                await asyncio.wait({task}, timeout=2)

    async def _launch(self, rsd, cfg, t0, answered=False):
        up = None
        looked_at = time.time()

        def spawn():
            nonlocal up
            self._spawn_runner(rsd, cfg)
            up = asyncio.create_task(self._until_up())

        async def prompt_seen():
            nonlocal looked_at
            try:
                seen = await self.prompt_visible()
            except HumanNeeded:
                raise
            except Exception as e:
                if time.time() - looked_at > BLIND_LIMIT_S:
                    raise
                log.info("prompt check failed (%r); still waiting for the runner", e)
                return None
            looked_at = time.time()
            return seen

        relaunched = False
        submitted_at = time.time() if answered else None
        prompt_gap = min(1.5, self.cfg.prompt_dismiss_s)
        last_prompt = 0.0
        last_ax = last_lock = time.time()
        deadline = time.time() + 120
        try:
            spawn()
            while time.time() < deadline:
                self.check_session()
                if self.runner_task.done():
                    why = self._runner_exit()
                    if answered and not relaunched:
                        relaunched = True
                        log.info("runner exited after the prompt answer (%s); relaunching once", why)
                        up.cancel()
                        spawn()
                        continue
                    raise RuntimeError(f"runner exited: {why}")
                if up.done():
                    up.result()
                    return await self._runner_up(t0, answered)
                prompt = False
                gap_now = 0.35 if (not answered and time.time() - self.runner_launched < 6.0) else prompt_gap
                if time.time() - last_prompt >= gap_now:
                    last_prompt = time.time()
                    prompt = await self._unless_up(up, prompt_seen())
                if not prompt and not answered and not up.done() and time.time() - last_ax > 4:
                    last_ax = time.time()
                    state = await self._unless_up(up, self.screen_state())
                    prompt = True if state and state[0] == "automation_prompt" else prompt
                if up.done():
                    continue
                if prompt and not answered:
                    await self._prompt_up(f"{time.time() - self.runner_launched:.1f}s after launch")
                    answered, submitted_at = True, time.time()
                    last_prompt = looked_at = time.time()
                    continue
                if prompt and time.time() - submitted_at > self.cfg.prompt_dismiss_s:
                    self.prompt_at = time.time()
                    log.info("automation prompt still up %.1fs after the one answer; waiting for the owner",
                             time.time() - submitted_at)
                    raise HumanNeeded(f"{PROMPT_HUMAN} (it is still up after the one auto-answer; no second try)")
                if time.time() - last_lock > 3:
                    last_lock = time.time()
                    if await self._unless_up(up, self.is_locked()):
                        raise HumanNeeded("phone locked during runner launch; the owner may be using it")
                if (not answered and prompt is False and not relaunched and self.prompt_at == 0.0
                        and self.cfg.launch_stall_s > 0 and time.time() - self.runner_launched > self.cfg.launch_stall_s):
                    if await self._unless_up(up, prompt_seen()) is False:
                        relaunched = True
                        log.info("runner launch stalled %.1fs with no prompt; cleaning up and relaunching once",
                                 time.time() - self.runner_launched)
                        up.cancel()
                        await self._cancel_runner()
                        with contextlib.suppress(Exception):
                            await asyncio.wait_for(self.kill_runner_procs(), 5)
                        spawn()
                        continue
                await asyncio.wait({up, self.runner_task}, timeout=0.10 if answered else 0.20, return_when=asyncio.FIRST_COMPLETED)
            raise TimeoutError("runner did not come up within 120 s")
        finally:
            if up is not None:
                up.cancel()

    async def _wait_wda(self, secs):
        end = time.time() + secs
        while time.time() < end:
            if await self.runner_alive():
                return True
            await asyncio.sleep(RUNNER_POLL_S)
        return False

    async def kill_bundle(self, bundle):
        if DvtProvider is None or ProcessControl is None:
            _load_pmd()
        async with DvtProvider(await self.connect()) as dvt, ProcessControl(dvt) as pc:
            pid = await pc.process_identifier_for_bundle_identifier(bundle)
            if pid:
                await pc.kill(pid)
            return pid

    async def kill_runner_procs(self):
        pids = [p["pid"] for p in await self.processes(RUNNER_EXE)]
        if not pids:
            return None
        if DvtProvider is None or ProcessControl is None:
            _load_pmd()
        async with DvtProvider(await self.connect()) as dvt, ProcessControl(dvt) as pc:
            for pid in pids:
                await pc.kill(pid)
        return pids

    async def processes(self, *needles):
        if AppServiceService is None:
            _load_pmd()
        async with AppServiceService(await self.connect()) as svc:
            procs = await svc.list_processes()
        out = []
        for p in procs:
            path = str((p.get("executableURL") or {}).get("relative") or p.get("executableURL") or "")
            if any(n in path for n in needles):
                out.append({"pid": p.get("processIdentifier"), "path": path.rsplit("/", 1)[-1]})
        return out

    async def kill_automation_ui(self):
        procs = await self.processes("AutomationModeUI")
        if not procs:
            return []
        if DvtProvider is None or ProcessControl is None:
            _load_pmd()
        async with DvtProvider(await self.connect()) as dvt, ProcessControl(dvt) as pc:
            for p in procs:
                await pc.kill(p["pid"])
        return [p["pid"] for p in procs]

    async def _cancel_runner(self):
        self.runner_task.cancel()
        _, pending = await asyncio.wait({self.runner_task}, timeout=RUNNER_STOP_S)
        if pending:
            log.warning("the runner task ignored cancel for %.0fs; moving on", RUNNER_STOP_S)

    async def stop_runner(self, kill=True):
        t0 = time.time()
        await self.wda.close_session()
        if self.runner_task and not self.runner_task.done():
            await self._cancel_runner()
        self.runner_task = None
        pid = None
        if kill and self.rsd is not None:
            try:
                pid = await asyncio.wait_for(self.kill_runner_procs(), 10)
            except Exception as e:
                log.info("runner kill failed: %r", e)
        self.wda.base = None
        self.wda.ok_at = 0.0
        self.timings["runner_stop_s"] = round(time.time() - t0, 2)
        log.info("runner stopped (pid %s) in %.2fs", pid, time.time() - t0)
        return pid

    async def launch_app(self, bundle):
        self.check_session()
        if AppServiceService is None:
            _load_pmd()
        async with prof.span("launch"):
            async with AppServiceService(await self.connect()) as svc:
                self.check_session()
                return await svc.launch_application(bundle, kill_existing=False)

    async def hold_awake(self, secs=60):
        if PowerAssertionService is None:
            _load_pmd()
        async with PowerAssertionService(await self.connect()) as pa:
            async with pa.create_power_assertion("PreventUserIdleDisplaySleep", "iphone-cua", secs):
                await asyncio.sleep(secs)
