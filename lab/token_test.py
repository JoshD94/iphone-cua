import logging
import os
import sys
import tempfile
from pathlib import Path

tmp = Path(tempfile.mkdtemp())
os.environ["IPHONE_CUA_TEST"] = "1"
os.environ["IPHONE_CUA_HOME"] = str(tmp)

import httpx
from starlette.testclient import TestClient

from iphone_cua import config
from iphone_cua import gate as gmod

gmod.STATE = tmp
gmod.APNS_FILE = tmp / "apns.json"

from iphone_cua import daemon
from iphone_cua import mcp_server

logging.basicConfig(level=logging.ERROR, force=True)


async def fake_end():
    pass


daemon.cfg.consent_phone_ips = ["192.0.2.10"]
daemon.cfg.wda_hosts = ["192.0.2.10"]
daemon.cfg.agent_cidrs = ["127.0.0.1/32", "100.64.0.0/10"]
daemon.cfg.daemon_host = "0.0.0.0"
daemon.cfg.consent_host = "192.0.2.20"
daemon.cfg.allowed_hosts = []
daemon.gate = gmod.Gate(on_end=fake_end)
daemon.gate.path = tmp / "gate.json"
daemon.gate.set_mode("always")

BASE = "http://127.0.0.1:8765"
TOKEN = "tok-" + "a" * 40
H = {"X-Agent-Token": TOKEN}
agent = TestClient(daemon.app, client=("127.0.0.1", 5001), base_url=BASE)
remote = TestClient(daemon.app, client=("100.64.0.7", 5002), base_url="http://192.0.2.20:8765")
phone = TestClient(daemon.app, client=("192.0.2.10", 5000), base_url="http://192.0.2.20:8765")

logged = []


class Grab(logging.Handler):
    def emit(self, record):
        logged.append(record.getMessage())


logging.getLogger("iphone_cua").addHandler(Grab())
logging.getLogger("iphone_cua").setLevel(logging.INFO)

results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("PASS" if cond else "FAIL"), name, detail)


daemon.AGENT_TOKEN = None
check("no token file: agent call works as before", agent.post("/act", json={"op": "status"}).status_code == 200)
check("no token file: Host is not checked", agent.post("/act", json={"op": "status"}, headers={"Host": "rebind.example:8765"}).status_code == 200)
daemon.gate.session = None
st = agent.get("/status").json()
check("no token file: /status says no token is required", st.get("token_required") is False)
check("no token file: /status has no consent log", "consent_log" not in st)

daemon.AGENT_TOKEN = TOKEN
log_before = len(daemon.gate.log)
r = agent.post("/act", json={"op": "snapshot"})
check("token set: call without token refused", r.status_code == 403)
check("token set: refused before any other work (no auto session in always mode)",
      daemon.gate.session is None and len(daemon.gate.log) == log_before)
check("token set: wrong token refused", agent.post("/act", json={"op": "status"}, headers={"X-Agent-Token": "tok-" + "b" * 40}).status_code == 403)
check("token set: token prefix refused", agent.post("/act", json={"op": "status"}, headers={"X-Agent-Token": TOKEN[:-1]}).status_code == 403)
check("token set: right token accepted", agent.post("/act", json={"op": "status"}, headers=H).status_code == 200)
check("token set: remote agent with right token accepted", remote.post("/act", json={"op": "status"}, headers=H).status_code == 200)
check("token set: caller outside agent_cidrs still refused",
      TestClient(daemon.app, client=("198.51.100.9", 5003), base_url=BASE).post("/act", json={"op": "status"}, headers=H).status_code == 403)
pend_before = len(daemon.gate.requests)
check("token set: session request without token refused",
      agent.post("/session/request", json={"agent": "x", "reason": "r"}).status_code == 403 and len(daemon.gate.requests) == pend_before)
check("token set: session wait without token refused", agent.get("/session/wait", params={"secs": 0}).status_code == 403)
check("token set: metrics without token refused", agent.get("/metrics").status_code == 403)
check("token set: directory without token refused", agent.get("/directory").status_code == 403)
check("token set: status without token refused", agent.get("/status").status_code == 403)
check("token set: agent end-session without token refused", agent.post("/consent/revoke", json={}).status_code == 403)
check("token set: phone consent page still served", phone.get("/consent").status_code == 200)
check("token set: unsigned app call still refused by its own check", phone.get("/app/state").status_code == 401)

check("Host: foreign name refused even with the token",
      agent.post("/act", json={"op": "status"}, headers={**H, "Host": "rebind.example:8765"}).status_code == 403)
check("Host: localhost accepted", agent.post("/act", json={"op": "status"}, headers={**H, "Host": "localhost:8765"}).status_code == 200)
check("Host: consent_host accepted", agent.post("/act", json={"op": "status"}, headers={**H, "Host": "192.0.2.20:8765"}).status_code == 200)
check("Host: wildcard daemon_host does not allow any name",
      agent.post("/act", json={"op": "status"}, headers={**H, "Host": "0.0.0.0:8765"}).status_code == 403)
daemon.cfg.daemon_host = "192.0.2.50"
check("Host: daemon_host accepted", agent.post("/act", json={"op": "status"}, headers={**H, "Host": "192.0.2.50:8765"}).status_code == 200)
daemon.cfg.allowed_hosts = ["Phone-Mac.example"]
check("Host: allowed_hosts name accepted", agent.post("/act", json={"op": "status"}, headers={**H, "Host": "phone-mac.example:8765"}).status_code == 200)
daemon.cfg.allowed_hosts = []

st = agent.get("/status", headers=H)
check("status with token says a token is required", st.json().get("token_required") is True)
check("status with token keeps the consent log", "consent_log" in st.json())
check("status never shows the token", TOKEN not in st.text)
check("logs never show a token", logged and not any(TOKEN[4:] in m or "b" * 40 in m for m in logged), f"{len(logged)} lines")

daemon.AGENT_TOKEN = ""
check("empty token file refuses everyone", agent.post("/act", json={"op": "status"}, headers={"X-Agent-Token": ""}).status_code == 403
      and agent.post("/act", json={"op": "status"}).status_code == 403)
daemon.AGENT_TOKEN = TOKEN

read = getattr(config, "agent_token", None)
check("no token file reads as none", read is not None and read() is None)
f = tmp / "agent_token"
fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
os.write(fd, (TOKEN + "\n").encode())
os.close(fd)
check("token file is read and trimmed", read is not None and read() == TOKEN)

seen = []
mcp_server.client = httpx.Client(transport=httpx.MockTransport(lambda req: seen.append(dict(req.headers)) or httpx.Response(200, text="{}")),
                                 event_hooks=mcp_server.client.event_hooks)
mcp_server._get("/status")
mcp_server.client.post(f"{mcp_server.URL}/act", json={"op": "status"})
check("MCP client sends the token from the file on every call", len(seen) == 2 and all(h.get("x-agent-token") == TOKEN for h in seen))
f.unlink()
seen.clear()
mcp_server._get("/status")
check("MCP client sends no token when the file is gone", len(seen) == 1 and "x-agent-token" not in seen[0])
f.write_text(TOKEN)
real = TestClient(daemon.app, client=("127.0.0.1", 5001), base_url=BASE)
real.event_hooks = mcp_server.client.event_hooks
r = real.get(f"{mcp_server.URL}/status")
check("MCP client's header passes a token-enforcing daemon", r.status_code == 200 and r.json().get("token_required") is True)

failed = [n for n, ok in results if not ok]
print(f"{len(results) - len(failed)}/{len(results)} passed")
sys.exit(1 if failed else 0)
