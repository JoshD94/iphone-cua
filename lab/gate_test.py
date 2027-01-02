import asyncio
import hashlib
import hmac
import json
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path

tmp = Path(tempfile.mkdtemp())
os.environ["IPHONE_CUA_TEST"] = "1"

from iphone_cua import gate as gmod

gmod.STATE = tmp
gmod.APNS_FILE = tmp / "apns.json"
KEY = bytes.fromhex(gmod.KEY_FILE.read_text().strip()) if gmod.KEY_FILE.exists() else os.urandom(32)

from starlette.testclient import TestClient

from iphone_cua import daemon
from lab import clock

ended = []


async def fake_end():
    ended.append(time.time())


daemon.cfg.consent_phone_ips = ["192.0.2.10"]
daemon.cfg.wda_hosts = ["192.0.2.10"]
daemon.cfg.lan_host = "192.0.2.30"
daemon.cfg.agent_cidrs = ["127.0.0.1/32", "100.64.0.0/10"]
daemon.gate = gmod.Gate(on_end=fake_end)
daemon.gate.key = KEY
daemon.gate.path = tmp / "gate.json"
c = TestClient(daemon.app, client=("192.0.2.10", 5000), **clock.TESTCLIENT)
remote_agent = TestClient(daemon.app, client=("100.64.0.7", 5002), **clock.TESTCLIENT)
stranger = TestClient(daemon.app, client=("198.51.100.9", 5003), **clock.TESTCLIENT)
agent = TestClient(daemon.app, client=("127.0.0.1", 5001), **clock.TESTCLIENT)


def signed(method, path, body=None, key=KEY, ts=None, nonce=None):
    data = json.dumps(body).encode() if body is not None else b""
    ts = str(int(ts or time.time()))
    nonce = nonce or str(uuid.uuid4())
    msg = f"{method}\n{path}\n{ts}\n{nonce}\n{hashlib.sha256(data).hexdigest()}"
    h = {"X-Gate-TS": ts, "X-Gate-Nonce": nonce, "X-Gate-Sig": hmac.new(key, msg.encode(), hashlib.sha256).hexdigest(),
         "Content-Type": "application/json"}
    return c.request(method, path, content=data if method != "GET" else None, headers=h)


results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("PASS" if cond else "FAIL"), name, detail)


r = agent.post("/act", json={"op": "snapshot"})
check("act refused without consent", r.status_code == 403)
check("caller outside agent_cidrs is forbidden", stranger.post("/act", json={"op": "status"}).status_code == 403)
check("caller inside agent_cidrs is an agent", remote_agent.post("/act", json={"op": "snapshot"}).json().get("error") == "no consent")
check("the phone itself is never an agent", c.post("/act", json={"op": "status"}).status_code == 403)
phone_lan = TestClient(daemon.app, client=("192.0.2.30", 5004), **clock.TESTCLIENT)
daemon.cfg.agent_cidrs.append("192.0.2.0/24")
check("the phone's LAN address is never an agent, even inside agent_cidrs", phone_lan.post("/act", json={"op": "status"}).status_code == 403)
daemon.cfg.agent_cidrs.remove("192.0.2.0/24")
check("non-JSON POST is refused (no cross-site form posts)",
      agent.post("/act", content=b'{"op": "status"}', headers={"Content-Type": "text/plain"}).status_code == 403)
check("session wait is agent-only", stranger.get("/session/wait", params={"secs": 0}).status_code == 403)
check("agent end-session (JSON body) is accepted", agent.post("/consent/revoke", json={}).status_code == 200)
check("agent end-session without JSON is refused", agent.post("/consent/revoke").status_code == 403)
r = agent.post("/session/request", json={"agent": "test-agent", "reason": "unit test", "minutes": 5}).json()
rid = r["rid"]
check("request pending, apns missing reported", r["state"] == "pending" and r["notified"] is False, r["message"][:90])
check("unsigned app call refused", c.get("/app/state").status_code == 401)
check("wrong key refused", signed("GET", "/app/state", key=os.urandom(32)).status_code == 401)
check("stale ts refused", signed("GET", "/app/state", ts=time.time() - 300).status_code == 401)
n = str(uuid.uuid4())
signed("GET", "/app/state", nonce=n)
check("replayed nonce refused", signed("GET", "/app/state", nonce=n).status_code == 401)
st = signed("GET", "/app/state").json()
req = next(x for x in st["requests"] if x["id"] == rid)
check("state lists pending request", req["status"] == "pending" and st["session"] is None)
bad = signed("POST", "/app/decide", {"rid": rid, "decision": "allow", "tok": "0" * 32, "exp": req["exp"]})
check("bad request token refused", bad.status_code == 409, bad.text[:60])
ok = signed("POST", "/app/decide", {"rid": rid, "decision": "allow", "minutes": 10, "tok": req["tok"], "exp": req["exp"]})
check("allow with token", ok.status_code == 200 and ok.json()["session"]["agent"] == "test-agent")
check("consent active", daemon.consent_active())
w = agent.get("/session/wait", params={"secs": 2}).json()
check("wait returns active", w["state"] == "active")
st = signed("POST", "/app/stop", {}).json()
check("stop ends session", st["session"] is None and not daemon.consent_active())
asyncio.run(asyncio.sleep(0))
check("stop runs end hook", len(ended) >= 1)
r2 = agent.post("/session/request", json={"agent": "a2", "reason": "deny me"}).json()
signed("POST", "/app/decide", {"rid": r2["rid"], "decision": "deny"})
w = agent.get("/session/wait", params={"secs": 2, "rid": r2["rid"]}).json()
check("deny reported to waiting agent", w["state"] == "denied")
r3 = agent.post("/session/request", json={"agent": "a3", "reason": "later"}).json()
now = time.time()
signed("POST", "/app/decide", {"rid": r3["rid"], "decision": "later", "start": now + 3600})
st = signed("GET", "/app/state").json()
q = next(x for x in st["requests"] if x["id"] == r3["rid"])
check("later schedules start + request minutes", q["status"] == "scheduled" and abs(q["end"] - q["start"] - q["minutes"] * 60) < 1)
check("scheduled not active", not daemon.consent_active())
w = agent.get("/session/wait", params={"secs": 1, "rid": r3["rid"]}).json()
check("wait reports scheduled", w["state"] == "scheduled" and w["start"])
w = agent.get("/session/wait", params={"secs": 1, "rid": r3["rid"], "follow": 1}).json()
check("follow keeps waiting through scheduled", w["state"] == "scheduled" and not w["ok"])
o = signed("POST", "/app/allow_now", {"minutes": 5})
check("allow now overrides schedule", o.status_code == 200 and daemon.consent_active())
signed("POST", "/app/stop", {})
r4 = agent.post("/session/request", json={"agent": "a4", "reason": "window"}).json()
signed("POST", "/app/decide", {"rid": r4["rid"], "decision": "later", "start": time.time() - 1})
asyncio.run(daemon.gate.tick())
check("scheduled time starts session", daemon.consent_active() and daemon.gate.session["rid"] == r4["rid"])
signed("POST", "/app/stop", {})
r6 = agent.post("/session/request", json={"agent": "a6", "reason": "cancel me"}).json()
signed("POST", "/app/decide", {"rid": r6["rid"], "decision": "later", "start": time.time() + 600})
c6 = signed("POST", "/app/decide", {"rid": r6["rid"], "decision": "cancel"})
w = agent.get("/session/wait", params={"secs": 1, "rid": r6["rid"], "follow": 1}).json()
check("cancel scheduled reported", c6.status_code == 200 and w["state"] == "cancelled")
p1 = agent.post("/session/request", json={"agent": "a7", "reason": "proposal", "propose_at": time.time() + 3600}).json()
check("agent proposal pending answer", p1["state"] == "proposed" and not daemon.consent_active())
a = signed("POST", "/app/decide", {"rid": p1["rid"], "decision": "accept"})
q = next(x for x in a.json()["requests"] if x["id"] == p1["rid"])
check("accept schedules at proposed time", q["status"] == "scheduled" and abs(q["start"] - (time.time() + 3600)) < 5)
p2 = agent.post("/session/request", json={"agent": "a8", "reason": "proposal now", "propose_at": time.time() + 3600}).json()
n2 = signed("POST", "/app/decide", {"rid": p2["rid"], "decision": "now"})
check("now on proposal starts session", n2.status_code == 200 and daemon.gate.session["rid"] == p2["rid"])
signed("POST", "/app/stop", {})
p3 = agent.post("/session/request", json={"agent": "a9", "reason": "decline", "propose_at": time.time() + 3600}).json()
signed("POST", "/app/decide", {"rid": p3["rid"], "decision": "deny"})
w = agent.get("/session/wait", params={"secs": 1, "rid": p3["rid"], "follow": 1}).json()
check("decline proposal reported", w["state"] == "denied")
for r in list(daemon.gate.requests.values()):
    if r["status"] == "scheduled":
        r["status"] = "cancelled"
lt = time.localtime()
cur = lt.tm_hour * 60 + lt.tm_min
hm = lambda m: f"{(m // 60) % 24:02d}:{m % 60:02d}"
bad = signed("POST", "/app/rule", {"scope": "*", "rule": {"days": "weekdays"}})
check("rule without window refused", bad.status_code == 409)
signed("POST", "/app/rule", {"scope": "rule-agent", "rule": {"days": "every day", "start": hm(cur + 120), "end": hm(cur + 180)}})
r7 = agent.post("/session/request", json={"agent": "rule-agent", "reason": "outside window"}).json()
check("rule outside window still asks", r7["state"] == "pending")
signed("POST", "/app/decide", {"rid": r7["rid"], "decision": "deny"})
signed("POST", "/app/rule", {"scope": "rule-agent", "rule": {"days": "every day", "start": hm(cur - 10 if cur >= 10 else 0), "end": hm(min(cur + 30, 1439))}})
r8 = agent.post("/session/request", json={"agent": "rule-agent", "reason": "inside window", "minutes": 120}).json()
check("rule inside window auto-allows", r8["state"] == "active" and daemon.gate.session["until"] <= time.time() + 31 * 60)
signed("POST", "/app/stop", {})
r9 = agent.post("/session/request", json={"agent": "other-agent", "reason": "other agent"}).json()
check("agent rule does not cover others", r9["state"] == "pending")
signed("POST", "/app/decide", {"rid": r9["rid"], "decision": "deny"})
power = {"on": False}


async def fake_power():
    return power["on"]


daemon.gate.power = fake_power
signed("POST", "/app/rule", {"scope": "*", "rule": {"days": "every day", "charging": True}})
r10 = agent.post("/session/request", json={"agent": "x", "reason": "not charging"}).json()
check("charging rule asks when unplugged", r10["state"] == "pending")
signed("POST", "/app/decide", {"rid": r10["rid"], "decision": "deny"})
power["on"] = True
r11 = agent.post("/session/request", json={"agent": "x", "reason": "charging"}).json()
check("charging rule auto-allows when plugged in", r11["state"] == "active")
power["on"] = False
daemon.gate.power_checked = 0
asyncio.run(daemon.gate.tick())
check("unplugging ends a charging-rule session", daemon.gate.session is None)
st = signed("POST", "/app/rule", {"scope": "*", "rule": None}).json()
signed("POST", "/app/rule", {"scope": "rule-agent", "rule": None})
check("rules removed", st["rules"] and all(r["scope"] != "*" for r in st["rules"]))
signed("POST", "/app/mode", {"mode": "always"})
idle_state = {"ok": False, "why": "iPhone screen is activeOn (owner in use)"}


async def fake_idle():
    return idle_state["ok"], idle_state["why"]


daemon.gate.is_idle = fake_idle
r_busy = agent.post("/session/request", json={"agent": "a-busy", "reason": "while in use"})
check("always mode blocks request when owner is using phone",
      r_busy.status_code == 409 and r_busy.json().get("state") == "owner_in_use" and not daemon.consent_active())
st = signed("GET", "/app/state").json()
check("blocked owner-in-use request is logged", any(e.get("rid") == r_busy.json().get("rid") and "blocked" in e.get("event", "") for e in st["log"]))
idle_state["why"] = "iPhone is unlocked (owner in use)"
r_act_busy = agent.post("/act", json={"op": "config", "args": {}})
check("always mode /act blocks when owner is using phone",
      r_act_busy.status_code == 409 and r_act_busy.json().get("state") == "owner_in_use" and not daemon.consent_active())
signed("POST", "/app/mode", {"mode": "ask"})
signed("POST", "/app/rule", {"scope": "busy-rule", "rule": {"days": "every day", "start": hm(cur - 10 if cur >= 10 else 0), "end": hm(min(cur + 30, 1439))}})
r_rule_busy = agent.post("/session/request", json={"agent": "busy-rule", "reason": "rule while in use"})
check("rule auto-allow blocks when owner is using phone",
      r_rule_busy.status_code == 409 and r_rule_busy.json().get("state") == "owner_in_use" and not daemon.consent_active())
signed("POST", "/app/rule", {"scope": "busy-rule", "rule": None})
idle_state.update(ok=True, why="idle")
signed("POST", "/app/mode", {"mode": "always"})
r5 = agent.post("/session/request", json={"agent": "a5", "reason": "always"}).json()
check("always mode starts at once when idle", r5["state"] == "active")
daemon.gate.is_idle = None
st = signed("GET", "/app/state").json()
check("always mode still logs the request", any(e.get("rid") == r5["rid"] for e in st["log"]))
signed("POST", "/app/stop", {})
signed("POST", "/app/mode", {"mode": "always"})
r_bad_op = agent.post("/act", json={"op": "--help", "args": {}})
check("unknown op refused with 400 before auto-starting always-mode session",
      r_bad_op.status_code == 400 and not daemon.consent_active() and daemon.gate.session is None)
r_bad_op2 = agent.post("/act", json={"op": "drag", "args": {}})
check("unknown op drag refused with 400 without activating session",
      r_bad_op2.status_code == 400 and not daemon.consent_active())
r_auto = agent.post("/act", json={"op": "status"})
check("always mode /act auto-starts logged session without separate request_session", r_auto.status_code == 200)
r_act_auto = agent.post("/act", json={"op": "config", "args": {}})
check("always mode non-status /act activates session directly", r_act_auto.status_code == 200 and daemon.consent_active())
signed("POST", "/app/stop", {})
signed("POST", "/app/mode", {"mode": "ask"})
idle_state.update(ok=False, why="iPhone screen is activeOn (owner in use)")
daemon.gate.is_idle = fake_idle
r_sched_busy = agent.post("/session/request", json={"agent": "a-sched", "reason": "sched while busy"}).json()
signed("POST", "/app/decide", {"rid": r_sched_busy["rid"], "decision": "later", "start": time.time() - 1})
log_len_before = len(daemon.gate.log)
asyncio.run(daemon.gate.tick())
check("scheduled session defers when owner is actively using phone",
      not daemon.consent_active() and daemon.gate.requests[r_sched_busy["rid"]]["status"] == "scheduled"
      and daemon.gate.requests[r_sched_busy["rid"]].get("retry_at", 0) > time.time())
dl_deferred = daemon.gate.next_deadline()
check("deferred scheduled session sets finite retry deadline", dl_deferred is not None and dl_deferred > time.time())
log_len_after_one = len(daemon.gate.log)
daemon.gate.requests[r_sched_busy["rid"]]["retry_at"] = time.time() - 1
asyncio.run(daemon.gate.tick())
check("repeated defer with same reason does not spam audit log", len(daemon.gate.log) == log_len_after_one and log_len_after_one == log_len_before + 1)
idle_state.update(ok=True, why="idle")
daemon.gate.requests[r_sched_busy["rid"]]["retry_at"] = time.time() - 1
asyncio.run(daemon.gate.tick())
check("deferred scheduled session starts once owner becomes idle",
      daemon.consent_active() and daemon.gate.session["rid"] == r_sched_busy["rid"])
signed("POST", "/app/stop", {})
daemon.gate.is_idle = None
daemon.gate.tokens["activity_token"] = "expired-tok-123"
apns_calls = []


async def fake_apns_send(tok, payload, push_type="alert", priority=10):
    apns_calls.append(tok)
    if tok == "expired-tok-123":
        return {"sent": False, "status": "410", "ms": 5, "body": '{"reason":"ExpiredToken"}'}
    return {"sent": True, "status": "200", "ms": 5}


orig_apns_send = daemon.gate.apns.send
daemon.gate.apns.send = fake_apns_send
asyncio.run(daemon.gate._send_token("activity_token", {"aps": {}}, push_type="liveactivity"))
check("410 ExpiredToken automatically prunes dead APNs token",
      "activity_token" not in daemon.gate.tokens and apns_calls == ["expired-tok-123"])
daemon.gate.tokens["device_token"] = "bad-tok-456"


async def fake_apns_bad(tok, payload, push_type="alert", priority=10):
    return {"sent": False, "status": "400", "ms": 5, "body": '{"reason":"BadDeviceToken"}'}


daemon.gate.apns.send = fake_apns_bad
asyncio.run(daemon.gate._send_token("device_token", {"aps": {}}, push_type="alert"))
check("400 BadDeviceToken automatically prunes dead APNs token", "device_token" not in daemon.gate.tokens)
daemon.gate.apns.send = orig_apns_send
daemon.gate.session = {"rid": "x", "agent": "t", "reason": "", "until": time.time() - 1, "started": 0}
asyncio.run(daemon.gate.tick())
check("expiry ends session", daemon.gate.session is None)
page = c.get("/consent")
check("web fallback page still served to phone", page.status_code == 200 and "Allow for 30 min" in page.text)
check("web fallback refused off-phone", agent.get("/consent").status_code == 403)
failed = [n for n, ok in results if not ok]
print(f"{len(results) - len(failed)}/{len(results)} passed")
sys.exit(1 if failed else 0)
