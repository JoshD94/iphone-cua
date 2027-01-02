import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
import tempfile
import time

from .config import SECRET_DIR, STATE, Config

log = logging.getLogger("iphone_cua.gate")
KEY_FILE = SECRET_DIR / "gate_key"
APNS_FILE = STATE / "apns.json"
APPLE_EPOCH = 978307200
REQUEST_TTL_S = 1800
MAX_MINUTES = 240
DEAD_TOKEN_REASONS = frozenset(("ExpiredToken", "Unregistered", "BadDeviceToken"))
SCHEDULE_RETRY_S = 15.0
POWER_TIMEOUT_S = 15.0


def _atomic_write_text(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(data)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _load_state(path):
    if not path.exists():
        return {}
    try:
        d = json.loads(path.read_text())
        if isinstance(d, dict):
            return d
    except ValueError:
        pass
    log.error("%s is unreadable; kept as %s.corrupt, starting in Ask mode with no rules", path, path.name)
    os.replace(path, path.with_name(path.name + ".corrupt"))
    return {}


class Apns:
    def __init__(self):
        self.cfg = json.loads(APNS_FILE.read_text()) if APNS_FILE.exists() else None
        c = Config.load(derive=False)
        self.team_id, self.topic = c.team_id, f"{c.bundle_prefix}.agentgate"
        self._jwt = (0.0, "")

    @property
    def ready(self):
        return bool(self.cfg and self.cfg.get("key_id") and self.cfg.get("key_path"))

    def _token(self):
        import jwt
        at, tok = self._jwt
        if time.time() - at < 1800:
            return tok
        with open(self.cfg["key_path"]) as f:
            key = f.read()
        tok = jwt.encode({"iss": self.cfg.get("team_id", self.team_id), "iat": int(time.time())}, key,
                         algorithm="ES256", headers={"kid": self.cfg["key_id"]})
        self._jwt = (time.time(), tok)
        return tok

    @staticmethod
    def is_dead_token(res):
        if not isinstance(res, dict) or res.get("sent"):
            return False
        if res.get("status") == "410":
            return True
        body = res.get("body") or ""
        if body:
            try:
                reason = json.loads(body).get("reason")
                if reason in DEAD_TOKEN_REASONS:
                    return True
            except (ValueError, AttributeError):
                if any(r in body for r in DEAD_TOKEN_REASONS):
                    return True
        return False

    async def send(self, device_token, payload, push_type="alert", priority=10):
        if not self.ready or not device_token:
            return {"sent": False, "why": "no apns key" if not self.ready else "no device token"}
        topic = self.cfg.get("topic", self.topic)
        if push_type == "liveactivity":
            topic += ".push-type.liveactivity"
        host = self.cfg.get("host", "api.sandbox.push.apple.com")
        t0 = time.time()
        proc = await asyncio.create_subprocess_exec(
            "curl", "-s", "--http2", "-m", "10", "-o", "-", "-w", "\n%{http_code}",
            "-H", f"authorization: bearer {self._token()}", "-H", f"apns-topic: {topic}",
            "-H", f"apns-push-type: {push_type}", "-H", f"apns-priority: {priority}",
            "--data-binary", "@-", f"https://{host}/3/device/{device_token}",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        out, _ = await proc.communicate(json.dumps(payload).encode())
        body, _, code = out.decode().rpartition("\n")
        res = {"sent": code == "200", "status": code, "ms": round((time.time() - t0) * 1000)}
        if body:
            res["body"] = body[:200]
        log.info("apns %s -> %s", push_type, res)
        return res


DAY_SETS = {"every day": [0, 1, 2, 3, 4, 5, 6], "weekdays": [0, 1, 2, 3, 4], "weekends": [5, 6]}
OPEN = ("pending", "proposed", "scheduled")


def clock(ts):
    return time.strftime("%-I:%M %p", time.localtime(ts))


def _hm(v):
    h, m = str(v).split(":")
    return int(h) * 60 + int(m)


def clean_rule(rule):
    days = rule.get("days", "every day")
    days = DAY_SETS[days] if isinstance(days, str) else sorted({int(d) for d in days})
    if not days or any(d < 0 or d > 6 for d in days):
        raise ValueError("days must be weekdays, weekends, every day or a list of 0-6 (Mon=0)")
    out = {"days": days, "charging": bool(rule.get("charging"))}
    if rule.get("start") is not None or rule.get("end") is not None:
        a, b = _hm(rule["start"]), _hm(rule["end"])
        if not (0 <= a < 1440 and 0 <= b < 1440):
            raise ValueError("times must be HH:MM")
        out.update(start=f"{a // 60:02d}:{a % 60:02d}", end=f"{b // 60:02d}:{b % 60:02d}")
    if "start" not in out and not out["charging"]:
        raise ValueError("a rule needs a time window, while charging, or both")
    return out


def rule_until(rule, now):
    lt = time.localtime(now)
    midnight = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    if "start" not in rule:
        return midnight + 86400 if lt.tm_wday in rule["days"] else None
    a, b = _hm(rule["start"]), _hm(rule["end"])
    cur = lt.tm_hour * 60 + lt.tm_min
    if a < b:
        return midnight + b * 60 if lt.tm_wday in rule["days"] and a <= cur < b else None
    if a == b:
        return midnight + 86400 if lt.tm_wday in rule["days"] else None
    if cur >= a and lt.tm_wday in rule["days"]:
        return midnight + 86400 + b * 60
    if cur < b and (lt.tm_wday - 1) % 7 in rule["days"]:
        return midnight + b * 60
    return None


def describe_rule(rule):
    days = next((k for k, v in DAY_SETS.items() if v == rule["days"]), ",".join("MTWTFSS"[d] for d in rule["days"]))
    parts = [days]
    if "start" in rule:
        parts.append(f"{rule['start']}-{rule['end']}")
    if rule["charging"]:
        parts.append("while charging")
    return " ".join(parts)


class Gate:
    def __init__(self, on_end=None, power=None, on_start=None, is_idle=None):
        self.key = bytes.fromhex(KEY_FILE.read_text().strip()) if KEY_FILE.exists() else None
        self.path = STATE / "gate.json"
        d = _load_state(self.path)
        self.mode = d.get("mode", "ask")
        self.requests = d.get("requests", {})
        self.log = d.get("log", [])
        self.tokens = d.get("tokens", {})
        self.rules = d.get("rules", {})
        self.session = None
        self.ended_via = None
        self.nonces = {}
        self.apns = Apns()
        self.on_end = on_end
        self.on_start = on_start
        self.power = power
        self.is_idle = is_idle
        self.power_checked = 0.0
        self._seq = 0
        self.changed = asyncio.Event()
        self.wake = asyncio.Event()

    def _notify(self):
        self._seq += 1
        self.changed.set()
        self.wake.set()

    async def wait_change(self, seq, timeout):
        if self._seq != seq:
            return self._seq
        self.changed.clear()
        if self._seq != seq:
            return self._seq
        try:
            await asyncio.wait_for(self.changed.wait(), timeout)
        except asyncio.TimeoutError:
            pass
        return self._seq

    def save(self):
        keep = dict(sorted(self.requests.items(), key=lambda kv: kv[1]["at"])[-100:])
        self.requests = keep
        self.log = self.log[-500:]
        _atomic_write_text(self.path, json.dumps({"mode": self.mode, "requests": keep, "log": self.log, "tokens": self.tokens,
                                                  "rules": self.rules}))

    def event(self, event, req=None, **kw):
        e = {"at": time.time(), "event": event, **kw}
        if req:
            e.update(rid=req["id"], agent=req["agent"], reason=req["reason"])
        self.log.append(e)
        self.save()
        self._notify()
        return e

    def active(self):
        return self.session is not None and time.time() < self.session["until"]

    def verify(self, method, path, headers, body):
        if not self.key:
            return "daemon has no gate key; run scripts/build-app"
        try:
            ts = int(headers.get("x-gate-ts", "0"))
        except ValueError:
            return "bad timestamp"
        nonce = headers.get("x-gate-nonce", "")
        if abs(time.time() - ts) > 60:
            return "stale signature"
        if not nonce or nonce in self.nonces:
            return "replayed or missing nonce"
        msg = f"{method}\n{path}\n{ts}\n{nonce}\n{hashlib.sha256(body).hexdigest()}"
        want = hmac.new(self.key, msg.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(want.encode(), headers.get("x-gate-sig", "").encode()):
            return "bad signature"
        now = time.time()
        self.nonces = {n: t for n, t in self.nonces.items() if now - t < 120}
        self.nonces[nonce] = now
        return None

    def req_tok(self, rid, exp):
        return hmac.new(self.key or b"", f"req|{rid}|{exp}".encode(), hashlib.sha256).hexdigest()[:32]

    def check_tok(self, req, tok, exp):
        if tok is None:
            return True
        try:
            if float(exp) != req["exp"]:
                return False
        except (TypeError, ValueError):
            return False
        return hmac.compare_digest(self.req_tok(req["id"], exp).encode(), str(tok).encode())

    async def charging(self):
        if not self.power:
            return None
        try:
            return await asyncio.wait_for(self.power(), POWER_TIMEOUT_S)
        except Exception:
            log.exception("charging check failed")
            return None

    async def rule_match(self, agent, now):
        for scope in (agent, "*"):
            rule = self.rules.get(scope)
            if not rule:
                continue
            until = rule_until(rule, now)
            if until and rule["charging"] and not await self.charging():
                until = None
            if until:
                return scope, rule, until
        return None

    async def check_idle(self):
        if not self.is_idle:
            return True, "idle"
        try:
            return await self.is_idle()
        except Exception as e:
            log.exception("idle check failed")
            return False, f"iPhone idle state unconfirmed ({type(e).__name__})"

    async def _send_token(self, token_key, payload, push_type="alert", priority=10):
        tok = self.tokens.get(token_key)
        try:
            res = await self.apns.send(tok, payload, push_type=push_type, priority=priority)
        except Exception as e:
            log.exception("apns %s failed", push_type)
            return {"sent": False, "why": f"push failed ({type(e).__name__})"}
        if tok and self.apns.is_dead_token(res) and self.tokens.get(token_key) == tok:
            self.tokens.pop(token_key, None)
            self.save()
            log.info("pruned expired apns %s", token_key)
        return res

    def _settled(self, req):
        if req["status"] != "pending":
            return {"sent": False, "why": f"request is {req['status']}"}
        if self.active():
            req["status"] = "joined"
            self.event("joined active session", req)
            return {"sent": False, "why": "session already active"}
        return None

    async def request(self, agent, reason, minutes, propose_at=None):
        minutes = max(1, min(int(minutes), MAX_MINUTES))
        rid = secrets.token_urlsafe(6)
        now = time.time()
        agent = agent or "agent"
        proposed = propose_at is not None and float(propose_at) > now + 30
        exp = round(max(now + REQUEST_TTL_S, float(propose_at) + 600) if proposed else now + REQUEST_TTL_S)
        req = {"id": rid, "agent": agent, "reason": reason or "", "minutes": minutes, "at": now,
               "status": "pending", "exp": exp, "tok": self.req_tok(rid, exp)}
        self.requests[rid] = req
        if done := self._settled(req):
            return req, done
        if self.mode == "always":
            ok, why = await self.check_idle()
            if done := self._settled(req):
                return req, done
            if not ok:
                req["status"] = "busy"
                self.event(f"blocked ({why})", req)
                return req, {"sent": False, "why": why, "busy": True}
            if self.mode == "always":
                req["status"] = "auto"
                self.event("auto-allowed (always mode)", req, minutes=minutes)
                await self.activate(req, now + minutes * 60, notify=True)
                return req, {"sent": True, "why": "always mode"}
        hit = None if proposed else await self.rule_match(agent, now)
        if done := self._settled(req):
            return req, done
        if hit:
            ok, why = await self.check_idle()
            if done := self._settled(req):
                return req, done
            if not ok:
                req["status"] = "busy"
                self.event(f"blocked ({why})", req)
                return req, {"sent": False, "why": why, "busy": True}
            scope, rule, until = hit
            if self.rules.get(scope) is not rule or time.time() >= until:
                hit = None
        if hit:
            req.update(status="auto", rule=scope)
            self.event(f"auto-allowed by rule ({describe_rule(rule)})", req, minutes=minutes)
            await self.activate(req, min(now + minutes * 60, until), notify=True, rule=scope)
            return req, {"sent": True, "why": "rule"}
        payload = {"rid": rid, "tok": req["tok"], "exp": exp, "minutes": minutes}
        if proposed:
            req.update(status="proposed", start=float(propose_at))
            self.event("proposed", req, minutes=minutes, start=req["start"])
            push = await self._send_token("device_token", {
                "aps": {"alert": {"title": f"{agent} proposes {clock(req['start'])}",
                                  "body": f"{reason} ({minutes} min). ✓ to schedule, ✗ to decline, Now to start."},
                        "category": "AGENT_PROPOSAL", "sound": "default", "thread-id": "agent-requests"},
                **payload, "start": req["start"]})
            return req, push
        self.event("requested", req, minutes=minutes)
        push = await self._send_token("device_token", {
            "aps": {"alert": {"title": "Agent request", "body": f"{agent} wants to control your iPhone: {reason}"},
                    "category": "AGENT_REQUEST", "sound": "default", "thread-id": "agent-requests"}, **payload})
        return req, push

    async def decide(self, rid, decision, minutes=None, start=None, end=None, tok=None, exp=None, via="app"):
        req = self.requests.get(rid)
        if not req:
            return "unknown request"
        if not self.check_tok(req, tok, exp):
            return "bad request token"
        if req["status"] not in OPEN:
            return f"request is {req['status']}"
        now = time.time()
        if req["status"] in ("pending", "proposed") and now > req["exp"] and decision not in ("deny", "cancel"):
            req["status"] = "expired"
            self.save()
            self._notify()
            return "request expired; ask the agent to request again"
        if decision in ("deny", "cancel"):
            req["status"] = "denied" if req["status"] != "scheduled" else "cancelled"
            self.event("cancelled" if req["status"] == "cancelled" else ("declined" if "start" in req else "denied"), req, via=via)
            return None
        if decision in ("later", "schedule", "accept"):
            when = req.get("start") if decision == "accept" else start
            if when is None:
                return "no time given"
            when = max(float(when), now)
            if when > now + 7 * 86400:
                return "pick a time within a week"
            req.update(status="scheduled", start=when, end=when + req["minutes"] * 60)
            self.event("scheduled" if decision != "accept" else "accepted proposal", req, via=via, start=when)
            return None
        if decision in ("allow", "now"):
            minutes = max(1, min(int(minutes or req["minutes"]), MAX_MINUTES))
            req["status"] = "allowed"
            self.event("allowed", req, via=via, minutes=minutes)
            await self.activate(req, now + minutes * 60)
            return None
        return f"unknown decision {decision!r}"

    async def allow_now(self, minutes=30, via="app"):
        cands = [r for r in self.requests.values() if r["status"] in OPEN]
        if not cands:
            return "nothing pending or scheduled"
        req = max(cands, key=lambda r: r["at"])
        req["status"] = "allowed"
        self.event("allowed now (override)", req, via=via, minutes=minutes)
        await self.activate(req, time.time() + max(1, min(int(minutes), MAX_MINUTES)) * 60)
        return None

    def _fire_apns(self, coro):
        if os.environ.get("IPHONE_CUA_TEST") or not self.apns.ready:
            return coro
        task = asyncio.create_task(coro)
        task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
        return None

    async def activate(self, req, until, notify=False, rule=None, title="Agent started"):
        self.session = {"rid": req["id"], "agent": req["agent"], "reason": req["reason"], "until": until,
                        "started": time.time(), "rule": rule}
        self._notify()
        if self.on_start:
            await self.on_start()
        state = {"agent": req["agent"], "reason": req["reason"], "until": until - APPLE_EPOCH}
        # Why: auto-started sessions must not wake the locked screen with a banner/sound, or backlight() trips activeOn before auto_unlock runs.
        la_aps = {
            "timestamp": int(time.time()), "event": "start", "content-state": state,
            "attributes-type": "AgentActivityAttributes", "attributes": {"title": "Agent"},
        }
        if not notify:
            la_aps["alert"] = {"title": "Agent active", "body": f"{req['agent']}: {req['reason']}"}
        c1 = self._fire_apns(self._send_token("start_token", {"aps": la_aps}, push_type="liveactivity"))
        if c1 is not None:
            await c1
        if notify:
            c2 = self._fire_apns(self._send_token("device_token", {
                "aps": {"alert": {"title": title, "body": f"{req['agent']} is using your iPhone until {clock(until)}: {req['reason']}"},
                        "category": "AGENT_ACTIVE", "interruption-level": "passive"},
                "rid": req["id"]}))
            if c2 is not None:
                await c2

    async def stop(self, why="stopped", via="app"):
        s = self.session
        self.session = None
        self._notify()
        if s:
            self.ended_via = via
            self.event(why, self.requests.get(s["rid"]) or {"id": s["rid"], "agent": s["agent"], "reason": s["reason"]}, via=via)
            c1 = self._fire_apns(self._send_token("activity_token", {"aps": {
                "timestamp": int(time.time()), "event": "end", "dismissal-date": int(time.time()),
                "content-state": {"agent": s["agent"], "reason": s["reason"], "until": time.time() - APPLE_EPOCH}}},
                push_type="liveactivity"))
            if c1 is not None:
                await c1
        if self.on_end:
            await self.on_end()

    def next_deadline(self):
        deadlines = []
        if self.session:
            deadlines.append(self.session["until"])
            rule = self.rules.get(self.session.get("rule") or "")
            if rule and rule["charging"]:
                deadlines.append(self.power_checked + 30.0)
        active = self.active()
        for r in self.requests.values():
            st = r["status"]
            if st in ("pending", "proposed"):
                deadlines.append(r["exp"])
            elif st == "scheduled":
                if not active:
                    deadlines.append(min(r["end"], max(r["start"], r.get("retry_at", 0.0))))
                deadlines.append(r["end"])
        return min(deadlines) if deadlines else None

    async def tick(self):
        now = time.time()
        if self.session and now >= self.session["until"]:
            await self.stop("session ended (time up)", via="timer")
        rule = self.rules.get(self.session.get("rule") or "") if self.session else None
        if rule and rule["charging"] and now - self.power_checked >= 30:
            self.power_checked = now
            s = self.session
            if await self.charging() is False and self.session is s:
                await self.stop("session ended (unplugged)", via="rule")
        if not self.active():
            for r in sorted(self.requests.values(), key=lambda r: r.get("start", 0)):
                if r["status"] == "scheduled" and r["start"] <= now < r["end"]:
                    if now < r.get("retry_at", 0.0):
                        continue
                    ok, why = await self.check_idle()
                    if self.active():
                        break
                    if r["status"] != "scheduled" or time.time() >= r["end"]:
                        continue
                    if not ok:
                        r["retry_at"] = now + SCHEDULE_RETRY_S
                        if r.get("deferred_why") != why:
                            r["deferred_why"] = why
                            self.event(f"scheduled start deferred ({why})", r, via="schedule")
                        else:
                            self._notify()
                        continue
                    r.pop("retry_at", None)
                    r.pop("deferred_why", None)
                    r["status"] = "allowed"
                    self.event("scheduled time arrived", r, via="schedule")
                    await self.activate(r, r["end"], notify=True, title=f"Starting now: {r['agent']}")
                    break
        now = time.time()
        for r in self.requests.values():
            if r["status"] in ("pending", "proposed") and now >= r["exp"]:
                r["status"] = "expired"
                self.event("expired unanswered", r)
            elif r["status"] == "scheduled" and now >= r["end"]:
                r["status"] = "expired"
                self.event("scheduled time passed", r)

    def set_mode(self, mode, via="app"):
        if mode not in ("ask", "always"):
            return "mode must be ask or always"
        self.mode = mode
        self.event(f"mode: {mode}", via=via)
        return None

    def set_rule(self, scope, rule, via="app"):
        scope = scope or "*"
        if rule is None:
            if self.rules.pop(scope, None) is not None:
                self.event("rule removed", via=via, scope=scope)
            return None
        try:
            r = clean_rule(rule)
        except (ValueError, KeyError, TypeError) as e:
            return str(e)
        self.rules[scope] = r
        self.event(f"rule set: {'all agents' if scope == '*' else scope} {describe_rule(r)}", via=via, scope=scope)
        return None

    def register(self, fields):
        for k in ("device_token", "start_token", "activity_token"):
            if fields.get(k):
                self.tokens[k] = fields[k]
        self.save()

    def public_state(self):
        reqs = sorted(self.requests.values(), key=lambda r: -r["at"])[:40]
        rules = [{"scope": k, "text": describe_rule(v), **v} for k, v in sorted(self.rules.items())]
        return {"mode": self.mode, "session": self.session if self.active() else None, "requests": reqs,
                "log": self.log[-80:], "now": time.time(), "rules": rules}

    def pending(self):
        return [r for r in self.requests.values() if r["status"] in ("pending", "proposed") and time.time() < r["exp"]]
