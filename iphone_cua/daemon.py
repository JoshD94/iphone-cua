import asyncio
import collections
import contextlib
import contextvars
import base64
import hashlib
import hmac
import html
import io
import ipaddress
import json
import logging
import math
import os
import time

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from . import phonemap, prof, quiet
from . import script as scriptmod
from .web import Web
from .compact import compact, from_xml, render
from .screen import Ids, from_rows, render_diff
from .screen import render as render_rows
from .config import TOKEN_HEADER, Config, agent_token
from .directory import Directory
from .gate import Gate
from .phone import HumanNeeded, Phone
from .prof import nap, span
from .wda import MjpegStream, WdaError, gesture_secs

log = logging.getLogger("iphone_cua")
cfg = Config.load()
AGENT_TOKEN = agent_token()
phone = Phone(cfg)
directory = Directory()
gate = Gate(on_end=lambda: _spawn_end(), power=lambda: phone.charging(), on_start=lambda: _spawn_start(), is_idle=lambda: _phone_idle())
pmap = phonemap.PhoneMap()
web = Web(phone.connect, release=phone.kill_bundle, check=lambda: phone.check_session())
app_versions = {}
ax_ms_by_app = {}
metrics = collections.deque(maxlen=200)
last = {"targets": {}, "app": None, "src": None, "rows": None, "sig": "", "shown": None, "shown_app": None}
ids = Ids()


def consent_active():
    return gate.active() or not cfg.require_consent


bound_session = contextvars.ContextVar("bound_session", default=None)


def session_live():
    return consent_active() and (not cfg.require_consent or bound_session.get() in (None, session_key()))


phone.allowed = lambda: session_live()
prewarm = {"task": None}


async def _spawn_end():
    via, gate.ended_via = gate.ended_via, None
    asyncio.create_task(_end_session(via))


LOCKED_LIT = "iPhone is locked but its screen is"
UNREACHABLE = "iPhone not reachable or pairing rejected; run scripts/pair"


def busy_reply(why, rid=None):
    extra = {"rid": rid} if rid else {}
    if why == UNREACHABLE:
        return JSONResponse({"ok": False, "state": "unreachable", **extra, "error": why}, 503)
    if (why or "").startswith(LOCKED_LIT):
        return JSONResponse({"ok": False, "state": "owner_in_use", "locked": True, **extra,
                             "error": f"{why}; a call, navigation, StandBy or a notification can light it. Nothing was touched. "
                                      "Check again later in the background; do not ask the owner to lock the phone, it is already locked."}, 409)
    return JSONResponse({"ok": False, "state": "owner_in_use", **extra,
                         "error": f"needs the owner: {why}; do not use Phone CUA while the owner is using the iPhone. "
                                  "Stop and wait until the phone is locked with screen off or ask the owner."}, 409)


async def _phone_idle():
    if os.environ.get("IPHONE_CUA_TEST") or cfg.transport == "sim":
        return True, "idle"
    async with act_lock:
        if consent_active():
            return True, "session active"
        ok = False
        laps = prof.Laps()
        try:
            try:
                await asyncio.wait_for(phone.connect(), 25)
            except Exception as e:
                log.info("idle check could not connect: %r", e)
                return False, UNREACHABLE
            finally:
                laps.lap("tunnel")
            bl = await asyncio.wait_for(phone.backlight(), 15)
            laps.lap("screen_off")
            if bl != "off":
                with contextlib.suppress(Exception):
                    if bl and await asyncio.wait_for(phone.read_lock_value(), 10) is True:
                        return False, f"{LOCKED_LIT} {bl} (may be in use)"
                return False, f"iPhone screen is {bl or 'state unknown'} (owner in use)"
            locked = await asyncio.wait_for(phone.is_locked(), 10)
            laps.lap("lock")
            if not locked:
                return False, "iPhone is unlocked (owner in use)"
            ok = True
            return True, "idle"
        except Exception as e:
            log.info("idle check failed: %r", e)
            return False, f"iPhone idle state unconfirmed ({type(e).__name__})"
        finally:
            laps.lap("rest")
            phone.timings["idle_check_stages"] = laps.stages()
            log.info("idle check %s in %.2fs: %s", "passed" if ok else "refused", laps.total(), laps.line())
            if not ok and not consent_active():
                with contextlib.suppress(Exception):
                    await phone.close()


async def _spawn_start():
    if not cfg.prewarm or cfg.driver == "quiet" or cfg.transport == "sim" or os.environ.get("IPHONE_CUA_TEST"):
        return
    t = prewarm["task"]
    if t and not t.done():
        return
    prewarm["task"] = asyncio.create_task(_prewarm_session(), name="prewarm")


act_lock = asyncio.Lock()


_auth_cache = {"host_key": None, "own": frozenset(), "tok_raw": None, "tok_digest": b"",
               "phone_key": None, "phone_ips": frozenset(), "cidr_key": None, "nets": (), "ip_ok": {}}


def client_ip(request: Request):
    return request.client.host if request.client else ""


def is_phone(request: Request):
    return client_ip(request) in set(cfg.consent_phone_ips)


def host_ok(request: Request):
    host = request.headers.get("host", "").strip().lower()
    name = host[1:].split("]", 1)[0] if host.startswith("[") else host.rsplit(":", 1)[0]
    if not name:
        return False
    hk = (cfg.consent_host, cfg.daemon_host, tuple(cfg.allowed_hosts))
    if _auth_cache["host_key"] != hk:
        own = {"127.0.0.1", "localhost", "::1", cfg.consent_host, *cfg.allowed_hosts}
        if cfg.daemon_host not in ("", "0.0.0.0", "::"):
            own.add(cfg.daemon_host)
        _auth_cache["own"] = frozenset(h.lower() for h in own if h)
        _auth_cache["host_key"] = hk
    return name in _auth_cache["own"]


def token_ok(request: Request):
    sent = request.headers.get(TOKEN_HEADER, "")
    if not AGENT_TOKEN or not sent:
        return False
    if _auth_cache["tok_raw"] != AGENT_TOKEN:
        _auth_cache["tok_digest"] = hashlib.sha256(AGENT_TOKEN.encode()).digest()
        _auth_cache["tok_raw"] = AGENT_TOKEN
    return hmac.compare_digest(hashlib.sha256(sent.encode()).digest(), _auth_cache["tok_digest"])


def is_agent(request: Request):
    ip = client_ip(request)
    if AGENT_TOKEN is not None and not (token_ok(request) and host_ok(request)):
        log.info("agent call refused from %s: missing or wrong token or host", ip)
        return False
    pk = (tuple(cfg.wda_hosts), tuple(cfg.consent_phone_ips), cfg.lan_host, cfg.rp_host, cfg.wda_bind_ip, cfg.phone_ip)
    if _auth_cache["phone_key"] != pk:
        _auth_cache["phone_ips"] = frozenset({*cfg.wda_hosts, *cfg.consent_phone_ips, cfg.lan_host, cfg.rp_host, cfg.wda_bind_ip, cfg.phone_ip} - {""})
        _auth_cache["phone_key"] = pk
    if ip in _auth_cache["phone_ips"]:
        return False
    if getattr(request, "method", "GET") == "POST" and not request.headers.get("content-type", "").startswith("application/json"):
        return False
    ck = tuple(cfg.agent_cidrs)
    if _auth_cache["cidr_key"] != ck:
        _auth_cache["nets"] = tuple(ipaddress.ip_network(n, strict=False) for n in ck)
        _auth_cache["cidr_key"] = ck
        _auth_cache["ip_ok"].clear()
    hit = _auth_cache["ip_ok"].get(ip)
    if hit is not None:
        return hit
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    ok = any(addr in net for net in _auth_cache["nets"])
    if len(_auth_cache["ip_ok"]) >= 512:
        _auth_cache["ip_ok"].clear()
    _auth_cache["ip_ok"][ip] = ok
    return ok


def record(op, t0, out_bytes, extra=None):
    m = {"op": op, "ms": round((time.time() - t0) * 1000), "bytes": out_bytes, "tok": round(out_bytes / 4)}
    if extra:
        m.update(extra)
    metrics.append(m)
    return m


keepalive = {"task": None, "last_act": 0.0, "runner_used": 0.0, "awake": None, "session": None}
LIVE_CONFIG = ("scroll_wait_s", "scroll_read_s", "switch_settle_s", "read_gap_s", "change_min_s", "home_first_s", "drag_dur_s", "drag_hold_s", "steady_s", "tap_first_s", "nav_settle_s", "driver", "runner_idle_s", "settle_s", "ready_cache_s", "type_frequency", "type_via", "open_cap_s", "keepalive_idle_s",
               "tap_via", "change_wait_s", "fast", "prewarm")
SCREEN_FREE_OPS = {"open", "snapshot", "screenshot", "read", "find", "tree", "items", "home", "terminate", "wait", "runner_start", "route", "learn", "do"}
RUNNER_OPS = {"find", "tree", "items", "do", "double_tap", "long_press", "runner_start", "route", "learn"}


def runner_up():
    return phone.wda.base is not None and time.time() - phone.wda.ok_at < 15


async def _awake_holder():
    while True:
        try:
            await phone.hold_awake(30)
        except Exception as e:
            log.info("power assertion failed: %r", e)
            await asyncio.sleep(5)


def awake(on):
    t = keepalive["awake"]
    if on and (t is None or t.done()):
        keepalive["awake"] = asyncio.create_task(_awake_holder())
    elif not on and t is not None:
        t.cancel()
        keepalive["awake"] = None


async def keepalive_loop():
    while True:
        await asyncio.sleep(2)
        if phone.hid_idle() and not act_lock.locked():
            await phone.close_hid()
        if phone.sc_idle() and not act_lock.locked():
            await phone.close_screenshot()
        if cfg.runner_idle_s and phone.wda.base is not None and not act_lock.locked() \
                and time.time() - keepalive["runner_used"] > cfg.runner_idle_s:
            async with act_lock:
                if phone.wda.base is not None and time.time() - keepalive["runner_used"] > cfg.runner_idle_s:
                    log.info("runner idle %ds; stopping it", cfg.runner_idle_s)
                    with contextlib.suppress(Exception):
                        await phone.stop_runner()
        if not consent_active() or time.time() - keepalive["last_act"] > cfg.keepalive_idle_s:
            awake(False)
        if (not consent_active() and not act_lock.locked() and phone.wda.base is None
                and phone._hid_svc is None and phone._sc is None and keepalive["awake"] is None):
            return


def session_key():
    s = gate.session if gate.active() else None
    return (s.get("rid"), s.get("started")) if s else ("dev",)


def _init_session():
    if keepalive["session"] != session_key():
        keepalive["session"] = session_key()
        phone.passcode_left = 1 if consent_active() else 0
        phone.prompt_left = 1
        phone.prompt_err = ""
        ids.__init__()
        last.update(shown=None, shown_app=None)


async def _prewarm_session():
    async with act_lock:
        if not consent_active() or runner_up():
            return
        bound_session.set(session_key())
        _init_session()
        keepalive["last_act"] = keepalive["runner_used"] = time.time()
        if keepalive["task"] is None or keepalive["task"].done():
            keepalive["task"] = asyncio.create_task(keepalive_loop())
        t0 = time.time()
        try:
            await phone.start_runner()
            if consent_active():
                awake(True)
                keepalive["last_act"] = keepalive["runner_used"] = time.time()
                record("runner_prewarm", t0, 0)
        except asyncio.CancelledError:
            raise
        except HumanNeeded as e:
            log.info("prewarm deferred: %s", e)
        except Exception as e:
            log.info("prewarm failed: %r", e)


def on_lock_screen():
    if last.get("app") != "com.apple.springboard":
        return False
    text = last.get("text") or ""
    return "Passcode field" in text or ('"Flashlight"' in text and '"Camera"' in text)


async def ensure_ready(need_runner=True):
    if not session_live():
        raise HumanNeeded("the session ended; stopped before touching the phone")
    was_idle = time.time() - keepalive["last_act"] > cfg.keepalive_idle_s or keepalive["awake"] is None
    before = keepalive["last_act"]
    keepalive["last_act"] = time.time()
    if keepalive["task"] is None or keepalive["task"].done():
        keepalive["task"] = asyncio.create_task(keepalive_loop())
    _init_session()
    t0 = time.time()
    if need_runner:
        keepalive["runner_used"] = time.time()
        if time.time() - phone.wda.ok_at > cfg.ready_cache_s and not await phone.runner_alive():
            await web.close()
            await phone.start_runner()
            awake(True)
            record("runner_start", t0, 0)
            return
    lock_screen = on_lock_screen()
    if need_runner and runner_up() and keepalive["awake"] is not None and not was_idle and not lock_screen and time.time() - phone.wda.ok_at < 15.0:
        awake(True)
        return
    lock_ttl = max(cfg.ready_cache_s, 20.0) if (need_runner and runner_up() and keepalive["awake"] is not None) else cfg.ready_cache_s
    locked = None if was_idle or lock_screen else phone.fresh("locked", lock_ttl)
    if locked is None:
        locked = await phone.is_locked()
    if locked:
        try:
            await phone.unlock()
        except HumanNeeded:
            keepalive["last_act"] = before
            awake(False)
            raise
        last.update(targets={}, app=None, text="", rows=None, src=None, fresh=False)
        record("unlock", t0, 0)
        await nap(0.8)
        awake(True)
        return True
    elif was_idle and await phone.backlight() != "activeOn" and runner_up():
        await phone.wda.tap(-5, -5)
    awake(True)


def use_runner(op, args):
    via = args.get("via") or cfg.driver
    if via == "quiet":
        return op in RUNNER_OPS or (op == "open" and (">" in (args.get("app") or "") or args.get("path")))
    if via == "auto":
        return runner_up() or op in RUNNER_OPS or (op == "open" and (">" in (args.get("app") or "") or args.get("path")))
    return True


async def snapshot_quiet():
    async with span("snapshot"):
        res = await quiet.ocr(await phone.screenshot())
    targets = quiet.ocr_targets(res, phone.size)
    last.update(targets=targets, app=None, src=None, quiet=True)
    last["text"] = quiet.render_ocr(targets)
    return last["text"]


def fast():
    return cfg.fast and phone.wda.has_cua is not False


def apply_look(v, max_items=120):
    t0 = time.perf_counter()
    rows, size, app = v.get("rows") or [], v.get("size") or list(phone.size), v.get("bundle")
    snap, targets = from_rows(rows, size, app, bool(v.get("kb")), ids, max_items=max_items)
    name = directory.name_for(app) or app
    last.update(targets=targets, app=app, src=None, rows=rows, size=size, sig=v.get("sig", ""), head=v.get("head", ""),
                title=snap.get("title"), snap=snap, name=name, quiet=False, fresh=True, unread=True, why=v.get("why"),
                kbtop=v.get("kbtop") if v.get("kb") else None)
    last["text"] = render_rows(snap, name)
    prof.add("py_parse", time.perf_counter() - t0)
    return snap, name


async def cua(body, max_items=120):
    t0 = time.time()
    last["seq"] = last.get("seq", 0) + 1
    async with span("runner"):
        v = await phone.wda.cua(body)
    for k, ms in (v.get("t") or {}).items():
        if isinstance(ms, (int, float)) and k in ("front", "ax", "walk", "act", "kb", "keys", "total"):
            prof.add(f"r_{k}", ms / 1000)
    if v.get("tl"):
        prof.note("reads", f"{v.get('why')}: {v['tl'].strip()}")
    if v.get("error") and not v.get("rows"):
        raise RuntimeError(f"runner: {v['error']}")
    snap, name = apply_look(v, max_items)
    ax_ms = (v.get("t") or {}).get("ax")
    if isinstance(ax_ms, (int, float)) and last.get("app"):
        ax_ms_by_app[last["app"]] = float(ax_ms)
    record("look", t0, len(last["text"]), {"rows": len(last["rows"]), "items": len(snap["items"]), "reads": v.get("reads"),
                                          "why": v.get("why"), "tl": v.get("tl"), "runner_t": v.get("t")})
    if body.get("do") in ("open", "home") and v.get("why") != "stable":
        unsettled(cfg.switch_settle_s)
    elif v.get("why") == "nav":
        tot = (v.get("t") or {}).get("total", 0)
        if tot < 350:
            unsettled(max(0.05, min(cfg.nav_settle_s, (360 - tot) / 1000.0)) if tot > 0 else cfg.nav_settle_s)
        else:
            last["calm_at"] = 0.0
    elif v.get("why") in ("stable", "settled"):
        last["calm_at"] = 0.0
    elif body.get("do") == "look" and body.get("wait") == 0 and (body.get("first") or time.monotonic() >= (last.get("calm_at") or 0.0)):
        last["calm_at"] = 0.0
    return v


def shown(diff=True):
    snap, name = last["snap"], last["name"]
    text = render_diff(last["shown"], snap, name, last["shown_app"]) if diff else last["text"]
    last.update(shown=snap, shown_app=name)
    return text


confirm = {"task": None}


def unsettled(secs):
    last["calm_at"] = time.monotonic() + secs
    t = confirm["task"]
    if t and not t.done():
        t.cancel()
    seq = last.get("seq")

    async def run():
        await asyncio.sleep(secs)
        if act_lock.locked() or last.get("seq") != seq:
            return
        async with act_lock:
            if last.get("seq") != seq:
                return
            try:
                await cua({"do": "look", "wait": 0})
            except Exception as e:
                log.info("confirm look failed: %r", e)
                return
            last["calm_at"] = 0.0
            last["unread"] = False

    confirm["task"] = asyncio.create_task(run())


async def calm():
    at = last.get("calm_at") or 0.0
    if not at or not fast():
        return
    t = confirm["task"]
    if t and not t.done():
        t.cancel()
    gap = at - time.monotonic()
    if gap > 0:
        await nap(gap)
    await cua({"do": "look", "wait": 0})
    last["calm_at"] = 0.0


def watch(until="change", wait=None, **extra):
    return {"do": "look", "prev": last.get("sig", ""), "head": last.get("head", ""), "until": until,
            "wait": cfg.change_wait_s if wait is None else wait, "gap": cfg.read_gap_s, "steady": cfg.steady_s,
            "min": cfg.change_min_s if until == "change" else 0, **extra}


async def act_fast(body, wait=None):
    return await cua({**watch(wait=wait), **body})


async def alongside(body, move):
    look = asyncio.create_task(cua(body))
    try:
        await move
    except BaseException:
        look.cancel()
        raise
    return await look


async def tap_fast(x, y, expect=None):
    if cfg.tap_via == "runner":
        v = await act_fast({"do": "tap", "x": x, "y": y, **({"expect": expect} if expect else {})})
        if v.get("moved"):
            raise KeyError(f"the screen moved: {expect!r} is no longer at that spot (found {v['moved']!r}); here is the screen now")
        return v
    return await alongside(watch(first=cfg.tap_first_s), phone.smart_tap(x, y))


async def drag_fast(x1, y1, x2, y2, secs=None, hold=None, until="settle", rest=False, lead_extra=0.0):
    secs = gesture_secs(cfg.drag_dur_s if secs is None else secs)
    hold = gesture_secs(cfg.drag_hold_s if hold is None else hold)
    wait = cfg.scroll_wait_s if until == "settle" else cfg.change_wait_s
    if cfg.tap_via == "runner":
        return await act_fast({"do": "drag", "from": [x1, y1], "to": [x2, y2], "dur": secs, "hold": hold, "until": until}, wait)
    lead = round(secs + hold + (lead_extra or cfg.scroll_read_s), 3)
    if until != "settle":
        body = watch(until, wait, first=round(secs + hold, 3))
    elif rest:
        body = watch("settle", wait, first=lead, same_reads=2)
    else:
        body = {"do": "look", "wait": 0, "first": lead}
    return await alongside(body, phone.drag_pt(x1, y1, x2, y2, secs, hold=hold))


async def swipe_back():
    await drag_fast(2, 437, 320, 437, 0.25, hold=0.0, until="change")


async def snapshot(full=False):
    if last.get("mode") == "quiet":
        return await snapshot_quiet()
    if fast():
        try:
            await cua({"do": "look", "wait": 0}, max_items=400 if full else 120)
            last.update(shown=last["snap"], shown_app=last["name"], unread=False)
            return last["text"]
        except WdaError as e:
            if "-> 404" not in str(e):
                raise
            log.info("runner has no /cua; using the XML source path")
            phone.wda.has_cua = False
    return await snapshot_xml(full)


async def snapshot_xml(full=False):
    t0 = time.time()
    last["quiet"] = False
    async with span("snapshot"):
        for attempt in range(3):
            try:
                src = from_xml(await phone.wda.source_xml())
                break
            except Exception as e:
                if attempt == 2 or "stale" not in str(e).lower():
                    raise
                await asyncio.sleep(0.4)
    t1 = time.time()
    app = src.get("bundleId")
    snap, targets = compact(src, max_items=400 if full else 120)
    last.update(targets=targets, app=app, src=src, title=snap.get("title"), rows=None, sig="", fresh=True)
    text = render(snap, directory.name_for(app) or app)
    last["text"] = text
    raw_bytes = phone.wda.last.get("bytes", 0)
    record("snapshot", t0, len(text), {"wda_ms": round((t1 - t0) * 1000), "raw_bytes": raw_bytes,
                                        "raw_tok": round(raw_bytes / 4), "items": len(snap["items"])})
    return text


def full_targets():
    if last.get("rows") is not None:
        return from_rows(last["rows"], last.get("size"), last.get("app"), False, ids, max_items=5000, onscreen=False)
    return compact(last["src"], max_items=5000, onscreen=False)


def inside(rect, pt):
    if not rect:
        return False
    x, y, w, h = rect
    return x <= pt[0] <= x + w and y <= pt[1] <= y + h


def guarded(args, pt, skip=()):
    if args.get("guard") and pt is not None:
        raw = "x" in args and "y" in args
        for t in last["targets"].values():
            if ((t["x"], t["y"]) == tuple(pt) or raw and inside(t.get("rect"), pt)) and t.get("type") not in skip:
                scriptmod.refuse_risky(t)
    return pt


def resolve(args, prefer=()):
    return guarded(args, _resolve(args, prefer), TEXT_TYPES if "text" in args else ())


def _resolve(args, prefer=()):
    if "x" in args and "y" in args:
        return float(args["x"]), float(args["y"])
    lab = (args.get("label") or "").lower()
    if prefer and lab and not args.get("id"):
        for t in last["targets"].values():
            if t["type"] in prefer and lab in (t["label"] or "").lower():
                return t["x"], t["y"]
    tid = args.get("id")
    if tid and tid in last["targets"]:
        t = last["targets"][tid]
        return t["x"], t["y"]
    if tid and not args.get("label"):
        raise KeyError(f"{tid} is not on the current screen")
    lab = (args.get("label") or "").lower()
    if lab:
        best = None
        for t in last["targets"].values():
            l = (t["label"] or "").lower()
            if l == lab:
                return t["x"], t["y"]
            if lab in l and best is None:
                best = t
        if best:
            return best["x"], best["y"]
    raise KeyError(f"target not found: {args}; take a snapshot first")


def _match(targets, lab, ident=None):
    if ident:
        for t in targets.values():
            if t.get("ident") == ident:
                return t
    lab = (lab or "").lower()
    if not lab:
        return None
    best = None
    for t in targets.values():
        l = (t["label"] or "").lower()
        if l == lab or l.split(",")[0].strip() == lab:
            return t
        if lab in l and best is None:
            best = t
    return best


def content():
    return sorted((str(r[0]), str(r[6] or ""), str(r[7] or "")) for r in last.get("rows") or [])


async def to_top():
    if fast() and cfg.tap_via == "runner":
        await act_fast({"do": "tap", "x": 345, "y": 14, "until": "settle", "same_reads": 2}, cfg.scroll_wait_s)
        return
    if fast():
        await alongside(watch("settle", cfg.scroll_wait_s, first=cfg.tap_first_s, same_reads=2), phone.smart_tap(345, 14))
        return
    await phone.wda.tap_w3c(345, 14)
    await asyncio.sleep(0.6)
    await snapshot()


async def tap_back():
    back = next((t for t in last["targets"].values() if t.get("ident") == "BackButton"), None)
    if back:
        last["calm_at"] = 0.0
        if fast():
            await tap_fast(back["x"], back["y"])
        else:
            await phone.smart_tap(back["x"], back["y"])
        return True
    await calm()
    back = next((t for t in last["targets"].values() if t.get("ident") == "BackButton"), None)
    if back:
        if fast():
            await tap_fast(back["x"], back["y"])
        else:
            await phone.smart_tap(back["x"], back["y"])
        return True
    if any(t["y"] < 130 and t["x"] < 130 and t["type"] == "Button" for t in last["targets"].values()):
        if fast():
            await swipe_back()
        else:
            await phone.wda.swipe_w3c(2, 437, 320, 437, 0.25)
        return True
    return False


async def go_root(max_back=6):
    prev = None
    if fast():
        if last.get("rows") is None:
            await snapshot()
        for _ in range(max_back):
            head = (last.get("app"), last.get("title"))
            if head == prev or not await tap_back():
                break
            prev = head
        return
    for _ in range(max_back):
        text = await snapshot()
        head = text.splitlines()[0]
        if head == prev:
            break
        prev = head
        if not await tap_back():
            break
        await asyncio.sleep(0.5)


def above_keyboard(*ys):
    top = last.get("kbtop")
    if not top:
        return ys
    lo, hi = 150, max(200, top - 30)
    return tuple(min(max(lo + (y - 160) * (hi - lo) / (700 - 160), lo), hi) if hi < 700 else y for y in ys)


async def scroll_toward(direction, d=None, rest=False):
    if d is not None:
        y1, y2 = 430 + d / 2, 430 - d / 2
    else:
        y1, y2 = (700, 160) if direction == "up" else (160, 700)
    y1, y2 = (min(max(y, 150), 700) for y in above_keyboard(y1, y2))
    if fast():
        await drag_fast(200, y1, 200, y2, rest=rest)
        return
    if d is not None:
        await phone.wda.swipe_w3c(200, y1, 200, y2, 0.3)
    else:
        await phone.drag_pt(200, y1, 200, y2, 0.3)
    await asyncio.sleep(0.5)
    await snapshot()


async def reveal(label, tries=12, ident=None, bars=False, top_first=False):
    last["scrolled"] = False
    direction = None
    prev = None
    prev_y = None
    topped = False
    hit = None
    for _ in range(tries):
        await calm()
        if last["src"] is None and last.get("rows") is None:
            await snapshot()
        H = (last.get("size") or phone.size)[1]
        hit = _match(last["targets"], label, ident)
        if hit and (bars or hit.get("bar") or hit.get("type") == "Tab" or 110 < hit["y"] < H - 120):
            return hit["x"], hit["y"]
        _, full = full_targets()
        tgt = hit or _match(full, label, ident)
        if hit and 0 < hit["y"] < H - 4 and prev_y is not None and abs(hit["y"] - prev_y) < 5:
            return hit["x"], hit["y"]
        if tgt:
            direction = "down" if tgt["y"] < 100 else "up"
        elif top_first and not topped:
            topped = True
            await to_top()
            last["scrolled"] = True
            prev_y = None
            continue
        elif direction is None:
            direction = "up"
        sig = tuple(sorted((t["label"] or "") for t in last["targets"].values()))
        log.info("reveal ident=%s tgt=%s dir=%s top=%s", ident, tgt and tgt["y"], direction, topped)
        same = sig == prev or (not tgt and prev is not None and len(sig) >= 4
                               and len(set(sig) - set(prev)) <= 1 and len(set(prev) - set(sig)) <= 1)
        if same and (not tgt or (prev_y is not None and abs(tgt["y"] - prev_y) < 5)):
            if hit and 0 < hit["y"] < H - 4:
                return hit["x"], hit["y"]
            if direction == "down":
                return None
            if not topped:
                topped = True
                await to_top()
                last["scrolled"] = True
                prev = None
                prev_y = None
                continue
            direction = "down"
        prev = sig
        prev_y = tgt["y"] if tgt else None
        if tgt:
            d = max(-420, min(420, tgt["y"] - 430))
            await scroll_toward(direction, d if abs(d) >= 60 else (60 if d >= 0 else -60), rest=True)
        else:
            await scroll_toward(direction, rest=True)
        last["scrolled"] = True
    if hit and 0 < hit["y"] < (last.get("size") or phone.size)[1] - 4:
        return hit["x"], hit["y"]
    return None


async def walk_route(bundle, path, guard=False):
    for step in directory.route(bundle, path):
        if step.get("url"):
            await phone.wda.open_url(step["url"])
            if fast():
                await cua(watch("stable", cfg.open_cap_s, prev=""))
                continue
            await asyncio.sleep(0.8)
            await snapshot()
            continue
        pt = await reveal(step.get("label"), ident=step.get("ident"), bars=step.get("in") in ("TabBar", "Toolbar", "NavigationBar"), top_first=True)
        if pt is None:
            raise KeyError(f"could not find {step.get('label')!r} on the way to {path!r}")
        guarded({"guard": guard}, pt)
        if fast():
            await tap_fast(*pt)
            continue
        await phone.smart_tap(*pt)
        await asyncio.sleep(0.5)
        await snapshot()


async def activate(bundle):
    if fast():
        prev_app = last.get("app")
        if cfg.transport != "sim" and phone.rsd is not None:
            try:
                v = await alongside(watch("arrive", cfg.open_cap_s, want=bundle, prev=""), phone.launch_app(bundle))
            except Exception as e:
                log.info("coredevice launch failed (%s); falling back to runner open", str(e)[:80])
                v = await act_fast({"do": "open", "bundle": bundle, "want": bundle, "until": "arrive", "prev": ""}, cfg.open_cap_s)
        else:
            v = await act_fast({"do": "open", "bundle": bundle, "want": bundle, "until": "arrive", "prev": ""}, cfg.open_cap_s)
        if prev_app != bundle:
            unsettled(cfg.switch_settle_s)
        return v
    await phone.wda.activate(bundle)


unknown_apps = {}


async def user_apps():
    from pymobiledevice3.services.installation_proxy import InstallationProxyService
    async with InstallationProxyService(lockdown=await phone.connect()) as ip:
        return await ip.get_apps(application_type="User")


async def find_new_app(app):
    if time.time() - unknown_apps.get(app, 0) < 60:
        return app
    try:
        apps = await asyncio.wait_for(user_apps(), 8)
        if apps:
            directory.save_user_apps(apps)
    except Exception as e:
        log.info("app list refresh failed: %r", e)
    if not session_live():
        raise HumanNeeded("the session ended; stopped before opening the app")
    bundle = directory.bundle_for(app)
    if not bundle:
        unknown_apps[app] = time.time()
    return bundle or app


async def op_open(args):
    await web.close()
    app = args.get("app") or ""
    path = args.get("path")
    if ">" in app and not path:
        app, path = [s.strip() for s in app.split(">", 1)]
    bundle = directory.bundle_for(app) or await find_new_app(app)
    try:
        await activate(bundle)
    except Exception as e:
        log.info("activate failed (%s); waking and retrying", str(e)[:80])
        locked = await phone.is_locked()
        log.info("locked=%s backlight=%s", locked, await phone.backlight())
        await phone.unlock() if locked else await phone.button("home")
        await asyncio.sleep(0.8)
        await activate(bundle)
    if path:
        if not fast():
            await asyncio.sleep(0.6)
        await go_root()
        try:
            await walk_route(bundle, path, args.get("guard", False))
        except KeyError:
            log.info("route failed from current screen; relaunching app")
            await phone.wda.terminate(bundle)
            await activate(bundle)
            if not fast():
                await asyncio.sleep(1.0)
            await go_root()
            await walk_route(bundle, path, args.get("guard", False))
        return shown() if fast() else await snapshot()
    if fast():
        return shown()
    return await until_stable(bundle)


async def until_stable(bundle):
    end = time.time() + cfg.open_cap_s
    text = await snapshot()
    while time.time() < end:
        if last.get("app") == bundle:
            again = await snapshot()
            if again == text:
                return text
            text = again
        else:
            await nap(0.1)
            text = await snapshot()
    return text


async def sysmon(secs, match):
    from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
    from pymobiledevice3.services.dvt.instruments.sysmontap import Sysmontap
    agg = {}
    async with DvtProvider(await phone.connect()) as dvt:
        tap = await Sysmontap.create(dvt, interval=1000)
        async with tap:
            t0 = time.time()
            async for procs in tap.iter_processes():
                for p in procs:
                    name = p.get("name") or ""
                    if any(m.lower() in name.lower() for m in match):
                        a = agg.setdefault(name, {"cpu": [], "mem_mb": []})
                        a["cpu"].append(p.get("cpuUsage") or 0)
                        a["mem_mb"].append(round((p.get("physFootprint") or 0) / 1e6, 1))
                if time.time() - t0 > secs:
                    break
    return {n: {"samples": len(v["cpu"]), "cpu_avg": round(sum(v["cpu"]) / len(v["cpu"]), 2),
                "cpu_max": round(max(v["cpu"]), 2), "mem_mb": max(v["mem_mb"])} for n, v in agg.items()}


TEXT_TYPES = ("TextField", "SearchField", "SecureTextField", "TextView")


async def wait_focus(timeout=3.0):
    w = phone.wda
    end = time.time() + timeout
    while True:
        el, kb = await asyncio.gather(w.active_element(), w.keyboard_up())
        if el and kb:
            return el
        if time.time() > end:
            return el if el else None
        await nap(0.1)


async def field_text(el):
    v, ph = await asyncio.gather(phone.wda.attr(el, "value"), phone.wda.attr(el, "placeholderValue"))
    v = v or ""
    return "" if ph and v == ph else v


def _typed_ok(got, expected, secure):
    if secure:
        return len(got) == len(expected)
    return got == expected


async def op_type_fast(args):
    text = args["text"]
    clear = bool(args.get("clear"))
    freq = cfg.type_frequency or 240
    body = {"do": "type", "text": text, "clear": clear, "freq": freq, "prev": "", "wait": 0}
    await calm()
    had_kb = bool((last.get("snap") or {}).get("keyboard"))
    if args.get("id") or args.get("label") or ("x" in args and "y" in args):
        x, y = resolve(args, TEXT_TYPES)
        body.update(x=x, y=y)
    v = await cua(body)
    t = v.get("t") or {}
    if t.get("no_kb"):
        at = f" at {round(body['x'])},{round(body['y'])}" if "x" in body else ""
        raise RuntimeError(f"no text field took focus{at} (tapped {1 + bool(t.get('retap'))}x, {t.get('kb')} ms); tap a text field first")
    before = "" if clear else (v.get("t") or {}).get("before") or ""
    expected = before + text
    tries = 0
    while True:
        f = next((t for t in last["targets"].values() if t.get("focus")), None)
        got = (f or {}).get("fv") or ""
        secure = bool(f) and f.get("type") == "SecureTextField"
        ok = f is not None and _typed_ok(got, expected, secure)
        if ok or tries >= 1 or f is None:
            break
        tries += 1
        log.info("type mismatch: field has %d chars, expected %d; retyping slower", len(got), len(expected))
        v = await cua({"do": "type", "text": expected, "clear": True, "freq": 30, "prev": "", "wait": 0})
    last["type"] = {"ok": ok, "retries": tries, "focus_only": bool(t.get("focus_only"))}
    if not ok:
        raise RuntimeError(f"field shows {got!r} after {tries} retries, expected {expected!r}")
    if args.get("submit"):
        await cua({"do": "type", "text": "\n", "prev": last.get("sig", ""), "wait": cfg.change_wait_s})
    elif bool(v.get("kb")) != had_kb or not v.get("kb"):
        unsettled(cfg.nav_settle_s)


async def op_type_runner(args):
    w = phone.wda
    text = args["text"]
    target = None
    if args.get("id") or args.get("label") or ("x" in args and "y" in args):
        target = resolve(args)
        await w.tap(*target)
    el = await wait_focus()
    if el is None and target:
        await w.tap(*target)
        el = await wait_focus()
    if el is None:
        raise RuntimeError("no text field has keyboard focus; tap a field first")
    secure = (await w.attr(el, "type")) == "XCUIElementTypeSecureTextField"
    before = "" if args.get("clear") else await field_text(el)
    if args.get("clear") and await field_text(el):
        await w.clear(el)
    expected = before + text
    if cfg.type_via == "hid" and phone.hid_typable(text):
        await phone.hid_keys(text)
    else:
        await w.keys(text, cfg.type_frequency)
    got = await field_text(el)
    tries = 0
    while not _typed_ok(got, expected, secure) and tries < 2:
        tries += 1
        log.info("type mismatch (try %d): field has %d chars, expected %d", tries, len(got), len(expected))
        await w.clear(el)
        await wait_focus(1.5)
        await w.keys(expected, cfg.type_frequency)
        got = await field_text(el)
    last["type"] = {"ok": _typed_ok(got, expected, secure), "retries": tries}
    if not last["type"]["ok"]:
        raise RuntimeError(f"field shows {got!r} after {tries} retries, expected {expected!r}")
    if args.get("submit"):
        await w.keys("\n")


async def op_type_quiet(args):
    text = args["text"]
    if args.get("id") or args.get("label") or ("x" in args and "y" in args):
        await phone.tap_pt(*resolve(args))
    end = time.time() + 8
    up = False
    while time.time() < end:
        res = await quiet.ocr(await phone.screenshot())
        if quiet.keyboard_visible(quiet.ocr_targets(res, phone.size), phone.size):
            up = True
            break
        await nap(0.1)
    if not up:
        raise RuntimeError("keyboard did not appear after tapping the field")
    await phone.hid_keys(text + ("\n" if args.get("submit") else ""))
    res = await quiet.ocr(await phone.screenshot())
    seen = " ".join(t["label"] for t in quiet.ocr_targets(res, phone.size).values())
    last["type"] = {"ok": text.split("\n")[0][:20].lower() in seen.lower(), "via": "hid+ocr"}


def _item_key(t):
    return (t.get("type"), t.get("label"), t.get("value"))


def slow_ax(threshold=350.0):
    return ax_ms_by_app.get(last.get("app") or "", 0.0) > threshold


def _match_until(targets, until):
    if not until:
        return False
    terms = [s.strip() for s in until.lower().split("|") if s.strip()]
    if not terms:
        return False
    parts = [(t.get("full") or t.get("label") or "").lower() for t in targets.values()]
    joined = " ".join(parts)
    return any(term in joined for term in terms)


async def vision_snapshot(frame=None):
    img = frame
    if img is None:
        try:
            img = await phone.wda.grab_mjpeg()
        except Exception:
            img = None
    if img is None:
        img = await phone.screenshot()
    res = await quiet.ocr(img, fast=True)
    targets = quiet.ocr_targets(res, phone.size)
    app = last.get("app")
    name = directory.name_for(app) or app or "?"
    text = quiet.render_ocr(targets, f"app={name} (vision-fast)")
    last.update(targets=targets, text=text, quiet=True, rows=None, unread=True, calm_at=0.0)
    return text


async def _op_read_vision(max_pages, until, seen, order, start_page=0):
    W, H = phone.size
    pages, ended, empty_streak, found = start_page, False, 0, False
    url = phone.wda.mjpeg_url() if phone.wda else None

    async def run_loop(stream):
        nonlocal pages, ended, empty_streak, found
        for page in range(start_page, max_pages):
            if page:
                seq = stream.seq if stream else None
                await phone.drag_pt(W / 2, H * 0.80, W / 2, H * 0.22, 0.13, hold=0.04)
                await nap(0.06)
                img = (await stream.next_frame(after_seq=seq, timeout=0.8))[0] if stream else None
            else:
                img = (await stream.next_frame(timeout=0.8))[0] if stream else None
            await vision_snapshot(img)
            pages += 1
            new = 0
            for t in last["targets"].values():
                k = _item_key(t)
                if k not in seen:
                    seen.add(k)
                    order.append(t)
                    new += 1
            if _match_until(last["targets"], until):
                found = True
                break
            if page:
                empty_streak = empty_streak + 1 if new == 0 else 0
                if empty_streak >= 3:
                    ended = True
                    break

    if url:
        async with MjpegStream(url) as stream:
            await run_loop(stream)
    else:
        await run_loop(None)
    return pages, ended, found


async def op_read(args):
    max_pages = min(int(args.get("max_pages", 20)), 50)
    until = (args.get("until") or "").lower()
    W, H = phone.size
    seen, order = set(), []
    pages, ended, found, empty_streak = 0, False, False, 0
    # Why: social feeds (e.g. X) stall XCAccessibility for 2-9s per read; auto-switch to MJPEG + Mac Vision --fast (~25ms).
    use_vision = bool(args.get("vision")) or (args.get("vision") is not False and slow_ax(350.0))
    if use_vision:
        pages, ended, found = await _op_read_vision(max_pages, until, seen, order, 0)
    else:
        for page in range(max_pages):
            if page and fast():
                await drag_fast(W / 2, H * 0.78, W / 2, H * 0.26)
            elif page:
                await phone.drag_pt(W / 2, H * 0.78, W / 2, H * 0.26, 0.25, hold=0.2)
                await nap(cfg.settle_s)
            if not (fast() and (page or (last.get("rows") is not None and not last.get("quiet")))):
                await snapshot()
            pages += 1
            new = 0
            for t in last["targets"].values():
                if t.get("type") in ("Keyboard", "Key"):
                    continue
                k = _item_key(t)
                if k not in seen:
                    seen.add(k)
                    order.append(t)
                    new += 1
            if _match_until(last["targets"], until):
                found = True
                break
            if page:
                empty_streak = empty_streak + 1 if new == 0 else 0
                if empty_streak >= 2:
                    ended = True
                    break
            if args.get("vision") is not False and slow_ax(350.0) and pages < max_pages:
                pages, ended, found = await _op_read_vision(max_pages, until, seen, order, pages)
                break
    why = " (matched until)" if found else (" (end of list)" if ended else " (stopped: max_pages)")
    lines = [f"read {len(order)} items over {pages} screens{why}"]
    for t in order:
        s = f'{(t.get("type") or "").lower()} "{t.get("label")}"'
        if t.get("value") not in (None, t.get("label")):
            s += f" ={t['value']}"
        lines.append(s)
    return "\n".join(lines)


async def act(op, args):
    if op == "status":
        return await status_payload()
    if op == "unlock":
        return json.dumps(await phone.unlock())
    if op == "probe":
        return {"locked": await phone.is_locked(), "backlight": await phone.backlight(), "runner": await phone.runner_alive()}
    if op == "automation_ui_kill":
        return {"killed": await phone.kill_automation_ui()}
    if op == "automation_ui":
        return {"automation_ui": await phone.processes("AutomationModeUI"), "runner": await phone.processes("WebDriverAgentRunner")}
    if op == "hid_close":
        await phone.close_hid()
        return "closed"
    if op == "sysmon":
        return await sysmon(float(args.get("secs", 10)), args.get("match", ["WebDriverAgent", "testmanagerd", "SpringBoard"]))
    if op in ("lock_now", "lock"):
        await phone.button("lock")
        return "locked"
    if op == "runner_stop":
        return {"killed_pid": await phone.stop_runner(kill=args.get("kill", True)), "s": phone.timings.get("runner_stop_s")}
    if op == "config":
        for k in LIVE_CONFIG:
            if k in args:
                setattr(cfg, k, type(getattr(cfg, k))(args[k]))
        return {k: getattr(cfg, k) for k in LIVE_CONFIG}
    if op == "map":
        return map_summary(args.get("app"))
    if op == "script":
        return await run_script(args.get("steps") or [], args.get("final_snapshot", True))
    if op == "web":
        await ensure_ready(False)
        res = await web_run(args)
        return res if res is not None else "ok"
    if op == "web_close":
        await web.close()
        return "closed"
    if op == "ax":
        await ensure_ready(False)
        rsd = await phone.connect()
        phone.check_session()
        return quiet.ax_captions_text(await quiet.ax_captions(rsd, int(args.get("limit", 80))))
    need = use_runner(op, args)
    last["mode"] = "runner" if need else "quiet"
    last["unread"] = False
    if await ensure_ready(need) and op not in SCREEN_FREE_OPS:
        raise KeyError("the phone had locked and is unlocked now, so the old screen is gone; take a snapshot, then act")
    if op == "runner_start":
        return {"runner": True, "s": phone.timings.get("runner_start_s")}
    if op == "route":
        return await run_route_path(args["path"])
    if op == "learn":
        bundle = directory.bundle_for(args["app"]) or args["app"]
        a = pmap.load_app(bundle)
        if a is None:
            a = {"name": args["app"], "bundle": bundle, "private": True, "entry": "root", "version": await app_version(bundle),
                 "screens": {}, "routes": {}}
            pmap.save_app(a)
        await snapshot()
        sc = pmap.relearn(a, args.get("screen", "root"), last["targets"], last.get("title"), None)
        await pmap.flush()
        return sc
    w = phone.wda
    before = last.get("text")
    if need and op in ("tap", "type", "read", "double_tap", "long_press", "find"):
        await calm()
    if op == "snapshot":
        return await snapshot(args.get("full", False))
    if op == "read":
        return await op_read(args)
    if op == "tap":
        revealed = False
        try:
            if args.get("label") and not args.get("id") and "x" not in args and need:
                hit = _match(last["targets"], args["label"])
                H = (last.get("size") or phone.size)[1]
                if hit is None or (not hit.get("bar") and hit.get("type") != "Tab" and hit.get("ident") != "BackButton"
                                   and not (110 < hit["y"] < H - 120)):
                    raise KeyError(args["label"])
                pt = guarded(args, (hit["x"], hit["y"]))
            else:
                pt = resolve(args)
        except KeyError:
            if args.get("label") and need:
                pt = guarded(args, await reveal(args["label"]))
                revealed = True
            elif (args.get("label") or args.get("id")) and not need:
                await snapshot_quiet()
                pt = resolve(args)
            else:
                pt = None
            if pt is None:
                raise
        if need and fast():
            want = args.get("label") or (last["targets"].get(args.get("id") or "") or {}).get("label")
            scrolled = revealed and last.get("scrolled")
            held = content(), last.get("head")
            try:
                v = await tap_fast(*pt, expect=want)
            except KeyError:
                if not want:
                    raise
                hit = _match(last["targets"], want, None)
                if not hit:
                    raise
                log.info("target moved; tapping it at its new spot once")
                v = await tap_fast(*guarded(args, (hit["x"], hit["y"])), expect=want)
            hit = scrolled and v.get("why") != "nav" and (content(), last.get("head")) == held and _match(last["targets"], want, None)
            if hit:
                log.info("tap right after a scroll changed nothing; tapping %r once more", want)
                await tap_fast(*guarded(args, (hit["x"], hit["y"])), expect=want)
            return reply(args)
        last["tap_via"] = await phone.smart_tap(*pt) if need else (await phone.tap_pt(*pt), "hid")[1]
    elif op == "double_tap":
        await w.double_tap(*resolve(args))
    elif op == "long_press":
        await w.long_press(*resolve(args), args.get("secs", 1.0))
    elif op == "type":
        if args.get("legacy"):
            if args.get("id") or args.get("label"):
                await phone.tap_pt(*resolve(args))
                await asyncio.sleep(0.4)
            await w.keys(args["text"])
        elif need and fast():
            await op_type_fast(args)
            return reply(args, f"typed ok={last['type']['ok']}\n")
        elif need:
            await op_type_runner(args)
        else:
            await op_type_quiet(args)
    elif op == "swipe":
        d = args.get("dir", "up")
        W, H = phone.size
        v = {"up": (W / 2, H * 0.75, W / 2, H * 0.3), "down": (W / 2, H * 0.3, W / 2, H * 0.75),
             "left": (W * 0.85, H / 2, W * 0.15, H / 2), "right": (W * 0.15, H / 2, W * 0.85, H / 2),
             "back": (2, H / 2, W * 0.7, H / 2)}[d]
        if need and fast() and args.get("via") != "wda":
            if d in ("up", "down"):
                v = (v[0], *above_keyboard(v[1]), v[2], *above_keyboard(v[3]))
            if d != "back" and slow_ax(450.0) and args.get("vision") is not False:
                await phone.drag_pt(*v, args.get("secs") or cfg.drag_dur_s, hold=cfg.drag_hold_s)
                await nap(0.06)
                return await vision_snapshot()
            if d == "back":
                await drag_fast(*v, args.get("secs", 0.20), hold=0.0, until="change")
            else:
                await drag_fast(*v, args.get("secs"), hold=cfg.drag_hold_s, lead_extra=0.04)
            return reply(args)
        if args.get("via") == "wda":
            await w.swipe_w3c(*v, args.get("secs", 0.25))
        else:
            await phone.drag_pt(*v, args.get("secs", 0.25))
        args.setdefault("settle", 0.1)
    elif op == "back":
        if not need:
            await phone.drag_pt(2, phone.size[1] / 2, phone.size[0] * 0.7, phone.size[1] / 2, 0.25)
        elif fast():
            if last.get("rows") is None:
                await snapshot()
            if not await tap_back():
                await swipe_back()
            return reply(args)
        else:
            if last["src"] is None:
                await snapshot()
            bb = next((t for t in last["targets"].values() if t.get("ident") == "BackButton"), None)
            try:
                await phone.smart_tap(*((bb["x"], bb["y"]) if bb else resolve({"label": args.get("label") or "Back"})))
            except KeyError:
                await w.swipe_w3c(2, 437, 300, 437, 0.25)
    elif op == "home" and need and fast():
        first = 0.0 if last.get("app") == "com.apple.springboard" else cfg.home_first_s
        await act_fast({"do": "home", "want": "com.apple.springboard", "until": "arrive", "prev": "", "first": first}, 1.5)
        return reply(args)
    elif op == "home":
        await (w.home() if need else phone.button("home"))
        args.setdefault("settle", 0.6)
    elif op == "open":
        if need:
            return await op_open(args)
        await web.close()
        await phone.launch_app(directory.bundle_for(args.get("app")) or args.get("app"))
        args.setdefault("settle", 0.5)
    elif op == "screenshot":
        t0 = time.time()
        png = await w.screenshot_png() if need else await phone.screenshot()
        scale = float(args.get("scale", 0.5))
        from PIL import Image
        im = Image.open(io.BytesIO(png))
        if scale != 1:
            im = im.resize((int(im.width * scale), int(im.height * scale)))
        buf = io.BytesIO()
        im.convert("RGB").save(buf, "JPEG", quality=int(args.get("quality", 60)))
        b = buf.getvalue()
        img_tok = round(im.width * im.height / 750)
        record("screenshot", t0, len(b), {"img_tok": img_tok, "px": [im.width, im.height]})
        return {"image_jpeg_b64": base64.b64encode(b).decode(), "w": im.width, "h": im.height}
    elif op == "find":
        q = (args.get("label") or "").lower()
        if last["src"] is None and last.get("rows") is None:
            await snapshot()
        snap, targets = full_targets()
        hits = [it for it in snap["items"] if q in (it.get("l") or "").lower() or q in str(it.get("v", "")).lower()]
        last["targets"].update(targets)
        return "\n".join(f'{h["id"]} {h["t"]} "{h.get("l")}"' + (f' ={h["v"]}' if "v" in h else "") for h in hits[:30]) or "no match"
    elif op == "tree":
        await snapshot(True)
        return json.dumps(last["src"])
    elif op == "items":
        await snapshot(args.get("full", True))
        return json.dumps(list(last["targets"].values()))
    elif op == "terminate":
        bundle = directory.bundle_for(args["app"]) or args["app"]
        if need:
            await w.terminate(bundle)
            return "ok"
        await phone.connect()
        phone.check_session()
        return {"killed_pid": await phone.kill_bundle(bundle)}
    elif op == "do":
        return await run_shortcut(args["name"], args)
    elif op == "wait":
        await asyncio.sleep(min(float(args.get("secs", 1)), 10))
    else:
        raise ValueError(f"unknown op {op}")
    if args.get("observe", True):
        text = await observe(op, args, before)
        if op == "type" and last.get("type"):
            text = f"typed ok={last['type']['ok']}\n" + text
        return text
    return "ok"


def reply(args, prefix=""):
    if not args.get("observe", True):
        return "ok"
    return prefix + shown(diff=not args.get("full"))


async def observe(op, args, before):
    await nap(float(args.get("settle", cfg.settle_s)))
    text = await snapshot()
    for _ in range(3 if op in ("tap", "back", "home", "open") else 0):
        if text != before:
            break
        await nap(0.2)
        text = await snapshot()
    return text


async def app_version(bundle):
    hit = app_versions.get(bundle)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    from pymobiledevice3.services.installation_proxy import InstallationProxyService
    try:
        async with InstallationProxyService(lockdown=await phone.connect()) as ip:
            apps = await ip.get_apps(bundle_identifiers=[bundle])
    except Exception as e:
        log.info("version lookup failed: %r", e)
        return None
    a = apps.get(bundle) or {}
    v = f"{a.get('CFBundleShortVersionString', '?')} ({a.get('CFBundleVersion', '?')})" if a else None
    app_versions[bundle] = (time.time(), v)
    return v


class RouteCtx:
    bundle_for = staticmethod(directory.bundle_for)
    version = staticmethod(app_version)

    async def open(self, bundle):
        await op_open({"app": bundle})

    async def snapshot(self):
        if fast() and last.get("unread"):
            last["unread"] = False
            return last["text"]
        return await snapshot()

    def targets(self):
        return last["targets"]

    def title(self):
        return last.get("title")

    def text(self):
        return last.get("text")

    async def go_root(self):
        await go_root()

    async def tap(self, label, ident, bars):
        pt = await reveal(label, ident=ident, bars=bars)
        if pt is None:
            return False
        guarded({"guard": True}, pt)
        if fast():
            await tap_fast(*pt)
            return True
        await phone.smart_tap(*pt)
        await nap(0.35)
        return True

    async def type(self, text, into):
        a = {"text": text, "clear": True, "guard": True, **({"label": into} if into else {})}
        await (op_type_fast(a) if fast() else op_type_runner(a))


async def run_route_path(path):
    app_name, _, target = [x.strip() for x in path.partition(">")]
    return await phonemap.run_route(pmap, RouteCtx(), app_name, target)


async def web_run(step):
    try:
        return await web.run(step)
    finally:
        if not session_live():
            await web.close()


async def run_script(steps, final_snapshot=True):
    r = scriptmod.Runner(act, snapshot, last, web=web_run, route=run_route_path, check=phone.check_session)
    return await r.run(steps, final_snapshot)


def map_summary(app_name=None):
    if app_name:
        a = pmap.load_app(directory.bundle_for(app_name) or app_name)
        if not a:
            return {"error": "not mapped"}
        return {"name": a["name"], "bundle": a["bundle"], "version": a.get("version"), "screens": {n: s.get("anchors") for n, s in a["screens"].items()},
                "routes": list(a["routes"])[:200]}
    return {b: {"name": a["name"], "version": a.get("version")} for b, a in pmap.apps().items()}


async def run_shortcut(name, args):
    sc = directory.shortcut(name)
    if not sc:
        return f"no shortcut named {name!r}; known: {', '.join(directory.shortcuts())}"
    out = None
    for step in sc["steps"]:
        op = step["op"]
        a = {k: v for k, v in step.items() if k != "op"}
        a.setdefault("observe", step is sc["steps"][-1])
        out = await act(op, a)
    return out


async def status_payload():
    if not consent_active() and phone.wda.base is None and phone.runner_task is None:
        alive = False
    elif phone.wda.base is not None and time.time() - phone.wda.ok_at < 5.0:
        alive = True
    else:
        alive = await phone.runner_alive()
    s = gate.session if gate.active() else None
    out = {"token_required": AGENT_TOKEN is not None}
    if AGENT_TOKEN:
        out["consent_log"] = gate.log[-5:]
    return out | {"transport": phone.transport, "runner": alive, "wda": phone.wda.base, "consent_active": consent_active(),
            "consent_until": time.strftime("%H:%M:%S", time.localtime(s["until"])) if s else None, "mode": gate.mode,
            "pending": len(gate.pending()), "apns": gate.apns.ready, "app_registered": bool(gate.tokens.get("device_token")),
            "guard": phone.guard.read(), "timings": phone.timings}


VALID_OPS = frozenset((
    "status", "unlock", "probe", "automation_ui_kill", "automation_ui", "hid_close", "sysmon",
    "lock_now", "lock", "runner_stop", "config", "map", "script", "web", "web_close", "ax",
    "runner_start", "route", "learn", "snapshot", "read", "tap", "double_tap", "long_press",
    "type", "swipe", "back", "home", "open", "screenshot", "find", "tree", "items",
    "terminate", "do", "wait",
))


REPEATABLE = frozenset(("open", "home", "snapshot", "read", "find", "tree", "items", "screenshot", "runner_start", "terminate"))


def touches():
    return phone.moves + phone.wda.moves


async def json_body(request: Request):
    raw = await request.body()
    try:
        body = json.loads(raw) if raw else {}
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def finite(v):
    v = float(v)
    if not math.isfinite(v):
        raise ValueError("not a finite number")
    return v


def bad_request(why):
    return JSONResponse({"ok": False, "error": why}, 400)


async def api_act(request: Request):
    if not is_agent(request):
        return JSONResponse({"error": "forbidden"}, 403)
    body = await json_body(request)
    if body is None:
        return bad_request("the body must be a JSON object")
    op = body.get("op")
    args = body.get("args") or {}
    if not isinstance(args, dict):
        return bad_request("args must be a JSON object")
    if not isinstance(op, str) or op not in VALID_OPS:
        return JSONResponse({"ok": False, "error": f"unknown op {op!r}"}, 400)
    if op not in ("status", "automation_ui") and not consent_active():
        if gate.mode == "always":
            req, push = await gate.request(str(body.get("agent") or "agent"), str(body.get("reason") or f"auto:{op}"), cfg.consent_minutes_default)
            if req["status"] == "busy":
                return busy_reply(push.get("why"))
        else:
            return JSONResponse({"error": "no consent", "hint": "call request_session and ask the owner to tap Allow on the phone"}, 403)
    t0 = time.time()
    pr = prof.start()
    bound = bound_session.set(session_key())
    try:
        if op in ("sysmon", "probe", "status", "automation_ui", "config"):
            out = await act(op, args)
        else:
            async with act_lock:
                if not session_live():
                    return JSONResponse({"error": "no consent", "hint": "call request_session and ask the owner to tap Allow on the phone"}, 403)
                touched = touches()
                try:
                    out = await act(op, args)
                except WdaError as e:
                    if "not reachable" not in str(e) or op in ("type", "do"):
                        raise
                    if op not in REPEATABLE and touches() != touched:
                        raise WdaError(f"{e}; part of this {op} may have reached the phone, so it was not repeated. Take a snapshot first") from e
                    log.info("runner went away mid-call; restarting and retrying %s", op)
                    out = await act(op, args)
        ps = prof.summary(pr)
        record(f"act:{op}", t0, len(out) if isinstance(out, str) else 0, {"args": json.dumps(args)[:80], "prof": ps})
        return JSONResponse({"ok": True, "result": out, "ms": round((time.time() - t0) * 1000), "prof": ps})
    except HumanNeeded as e:
        return JSONResponse({"ok": False, "error": f"needs the owner: {e}"}, 409)
    except Exception as e:
        log.exception("act failed")
        if "dial plane is closed" in str(e) and phone.tunnel_gone():
            await phone.reset_tunnel(str(e))
        return JSONResponse({"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)
    finally:
        bound_session.reset(bound)


async def api_request_session(request: Request):
    if not is_agent(request):
        return JSONResponse({"error": "forbidden"}, 403)
    body = await json_body(request)
    if body is None:
        return bad_request("the body must be a JSON object")
    try:
        minutes = int(finite(body.get("minutes", cfg.consent_minutes_default)))
        at = None if body.get("propose_at") is None else finite(body["propose_at"])
    except (TypeError, ValueError):
        return bad_request("minutes and propose_at must be numbers")
    req, push = await gate.request(str(body.get("agent") or "agent"), str(body.get("reason") or ""), minutes, at)
    url = f"http://{cfg.consent_host}:{cfg.daemon_port}/consent"
    if req["status"] == "busy":
        return busy_reply(push.get("why"), req["id"])
    if consent_active():
        return JSONResponse({"ok": True, "state": "active", "rid": req["id"], "until": gate.session["until"] if gate.session else None})
    if req["status"] in ("denied", "cancelled", "expired"):
        return JSONResponse({"ok": False, "state": req["status"], "rid": req["id"]})
    if req["status"] == "proposed":
        return JSONResponse({"ok": True, "state": "proposed", "rid": req["id"], "start": req["start"], "notified": bool(push.get("sent")),
                             "message": "The owner can accept, decline or start now; wait with iphone_wait_for_consent(rid, follow=True)."})
    msg = ("The owner got a notification from the Agent Gate app; wait with iphone_wait_for_consent."
           if push.get("sent") else f"The app could not be notified ({push.get('why') or push.get('body')}); ask the owner to open Agent Gate, or {url} on the iPhone, and tap Allow.")
    return JSONResponse({"ok": True, "state": "pending", "rid": req["id"], "notified": bool(push.get("sent")),
                         "consent_url": url, "message": msg})


async def api_wait_consent(request: Request):
    if not is_agent(request):
        return JSONResponse({"error": "forbidden"}, 403)
    try:
        secs = min(finite(request.query_params.get("secs", 60)), 600)
    except ValueError:
        return bad_request("secs must be a number")
    rid = request.query_params.get("rid")
    follow = request.query_params.get("follow") in ("1", "true")
    end = time.monotonic() + secs
    while True:
        seq = gate._seq
        if consent_active():
            return JSONResponse({"ok": True, "state": "active"})
        r = gate.requests.get(rid) if rid else None
        if r and (r["status"] in ("denied", "expired", "cancelled") or (r["status"] == "scheduled" and not follow)):
            return JSONResponse({"ok": False, "state": r["status"], "start": r.get("start"), "end": r.get("end")})
        rem = end - time.monotonic()
        if rem <= 0:
            break
        await gate.wait_change(seq, rem)
    r = gate.requests.get(rid) if rid else None
    return JSONResponse({"ok": False, "state": r["status"] if r else ("pending" if gate.pending() else "none"),
                         "start": r.get("start") if r else None})


async def _app_auth(request: Request):
    body = await request.body()
    err = gate.verify(request.method, request.url.path, request.headers, body)
    if err:
        log.info("app auth refused from %s: %s", client_ip(request), err)
        return None, JSONResponse({"error": err}, 401)
    return (json.loads(body) if body else {}), None


async def app_state(request: Request):
    body, err = await _app_auth(request)
    return err or JSONResponse(gate.public_state())


async def app_decide(request: Request):
    body, err = await _app_auth(request)
    if err:
        return err
    e = await gate.decide(body.get("rid", ""), body.get("decision", ""), body.get("minutes"), body.get("start"), body.get("end"),
                          body.get("tok"), body.get("exp"))
    return JSONResponse({"error": e}, 409) if e else JSONResponse(gate.public_state())


async def app_stop(request: Request):
    body, err = await _app_auth(request)
    if err:
        return err
    await gate.stop("stopped from the app", via="app")
    return JSONResponse(gate.public_state())


async def app_allow_now(request: Request):
    body, err = await _app_auth(request)
    if err:
        return err
    e = await gate.allow_now(int(body.get("minutes", 30)))
    return JSONResponse({"error": e}, 409) if e else JSONResponse(gate.public_state())


async def app_mode(request: Request):
    body, err = await _app_auth(request)
    if err:
        return err
    e = gate.set_mode(body.get("mode", ""))
    return JSONResponse({"error": e}, 409) if e else JSONResponse(gate.public_state())


async def app_rule(request: Request):
    body, err = await _app_auth(request)
    if err:
        return err
    e = gate.set_rule(body.get("scope", "*"), body.get("rule"))
    return JSONResponse({"error": e}, 409) if e else JSONResponse(gate.public_state())


async def app_register(request: Request):
    body, err = await _app_auth(request)
    if err:
        return err
    gate.register(body)
    gate.event("app registered " + ",".join(k for k in body if k.endswith("token")), via="app")
    return JSONResponse({"ok": True})


PAGE = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">
<title>Agent access</title><style>body{font:17px -apple-system;margin:24px;background:#111;color:#eee}
button{font-size:20px;width:100%;padding:18px;margin:8px 0;border-radius:14px;border:0}
.a{background:#2a7}.r{background:#c33;color:#fff}.m{color:#aaa}</style>
<h2>iPhone agent</h2><p class=m>{state}</p><p>{reason}</p>
<form method=post action=/consent/allow><input type=hidden name=n value="{nonce}">
<button class=a name=minutes value=30>Allow for 30 min</button><button class=a name=minutes value=10>Allow for 10 min</button></form>
<form method=post action=/consent/revoke><button class=r>Stop agent now</button></form>"""


async def consent_page(request: Request):
    if not is_phone(request):
        return HTMLResponse("consent only from the phone", 403)
    pend = sorted(gate.pending(), key=lambda r: -r["at"])
    p = pend[0] if pend else {}
    state = (f"Active until {time.strftime('%I:%M %p', time.localtime(gate.session['until']))}" if gate.active()
             else ("An agent is asking for access." if p else "No request pending."))
    reason = f"{p.get('agent', '')}: {p.get('reason', '')}" if p else ""
    return HTMLResponse(PAGE.replace("{state}", state).replace("{nonce}", p.get("id", "")).replace("{reason}", html.escape(reason)))


async def consent_allow(request: Request):
    if not is_phone(request):
        return HTMLResponse("consent only from the phone", 403)
    form = await request.form()
    minutes = max(1, min(int(form.get("minutes", 30)), 120))
    err = await gate.decide(form.get("n", ""), "allow", minutes, via="web")
    if err:
        return HTMLResponse("<meta name=viewport content='width=device-width'><h2>No matching request</h2>"
                            f"<p>{err}. Ask the agent to request access again.</p>", 409)
    return HTMLResponse(f"<meta name=viewport content='width=device-width'><h2>Allowed for {minutes} min</h2><a href=/consent>back</a>")


async def consent_revoke(request: Request):
    if not (is_phone(request) or is_agent(request)):
        return HTMLResponse("forbidden", 403)
    await gate.stop("stopped from the web page" if is_phone(request) else "ended by the agent", via="web" if is_phone(request) else "agent")
    return HTMLResponse("<meta name=viewport content='width=device-width'><h2>Agent stopped</h2><a href=/consent>back</a>")


async def _end_session(via="agent"):
    t = prewarm["task"]
    if t and not t.done():
        t.cancel()
        with contextlib.suppress(BaseException):
            await t
    prewarm["task"] = None
    awake(False)
    with contextlib.suppress(Exception):
        await web.close()
    with contextlib.suppress(Exception):
        await quiet.close_ocr()
    with contextlib.suppress(Exception):
        await pmap.flush(force=True)
    async with act_lock:
        if gate.active():
            log.info("a new session started before the cleanup; leaving it alone")
            return
        if phone.rsd is not None:
            try:
                await phone.stop_runner()
            except Exception:
                log.exception("runner stop failed")
            if via not in (None, "app", "web"):
                with contextlib.suppress(Exception):
                    if not await phone.is_locked():
                        await phone.button("lock")
        await phone.close()
        keepalive["session"] = None
        phone.passcode_left = 0
        phone.prompt_left = 0
        phone.prompt_at = 0.0
        phone.prompt_err = ""


async def api_directory(request: Request):
    if not is_agent(request):
        return JSONResponse({"error": "forbidden"}, 403)
    app_name = request.query_params.get("app")
    out = directory.summary(directory.bundle_for(app_name) if app_name else None)
    if not app_name:
        out = {"apps": out, "shortcuts": directory.shortcuts()}
    return JSONResponse(out)


async def api_metrics(request: Request):
    if not is_agent(request):
        return JSONResponse({"error": "forbidden"}, 403)
    return JSONResponse(list(metrics))


async def api_status(request: Request):
    if not is_agent(request):
        return JSONResponse({"error": "forbidden"}, 403)
    return JSONResponse(await status_payload())


class IdleServer(uvicorn.Server):
    def __init__(self, config):
        self._should_exit = False
        self._exit_event = None
        self._loop = None
        super().__init__(config)

    @property
    def should_exit(self):
        return self._should_exit

    @should_exit.setter
    def should_exit(self, value):
        self._should_exit = value
        if value:
            self._wake()

    def _wake(self):
        ev, loop = self._exit_event, self._loop
        if ev is not None and loop is not None and not loop.is_closed():
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(ev.set)

    def handle_exit(self, sig, frame):
        super().handle_exit(sig, frame)
        self._wake()

    async def main_loop(self):
        self._loop = asyncio.get_running_loop()
        self._exit_event = asyncio.Event()
        if self._should_exit:
            self._exit_event.set()
        if await self.on_tick(0):
            return
        while not self._should_exit:
            await self._exit_event.wait()
            self._exit_event.clear()
            if await self.on_tick(0):
                return


async def expiry_watch():
    while True:
        gate.wake.clear()
        try:
            await gate.tick()
        except Exception:
            log.exception("gate tick failed")
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(gate.wake.wait(), 2)
            continue
        deadline = gate.next_deadline()
        if gate.wake.is_set():
            continue
        if deadline is None:
            await gate.wake.wait()
        else:
            delay = max(0.005, deadline - time.time())
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(gate.wake.wait(), delay)


@contextlib.asynccontextmanager
async def lifespan(app):
    task = asyncio.create_task(expiry_watch())
    yield
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    await phone.disconnect()


app = Starlette(routes=[
    Route("/status", api_status), Route("/act", api_act, methods=["POST"]),
    Route("/session/request", api_request_session, methods=["POST"]), Route("/session/wait", api_wait_consent),
    Route("/consent", consent_page), Route("/consent/allow", consent_allow, methods=["POST"]),
    Route("/consent/revoke", consent_revoke, methods=["POST"]),
    Route("/app/state", app_state), Route("/app/decide", app_decide, methods=["POST"]), Route("/app/stop", app_stop, methods=["POST"]),
    Route("/app/allow_now", app_allow_now, methods=["POST"]), Route("/app/mode", app_mode, methods=["POST"]),
    Route("/app/rule", app_rule, methods=["POST"]),
    Route("/app/register", app_register, methods=["POST"]), Route("/metrics", api_metrics), Route("/directory", api_directory),
], lifespan=lifespan)


GRACEFUL_STOP_S = 5


def server_config(host, port):
    return uvicorn.Config(app, host=host, port=port, log_level="warning", date_header=False, timeout_graceful_shutdown=GRACEFUL_STOP_S)


def main():
    import faulthandler
    import signal
    faulthandler.register(signal.SIGUSR1, all_threads=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("pymobiledevice3").setLevel(logging.WARNING)
    server = IdleServer(server_config(cfg.daemon_host, cfg.daemon_port))
    try:
        server.run()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
