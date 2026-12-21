import sys
import time

import httpx

from iphone_cua.config import Config, agent_headers

D = "http://127.0.0.1:8765"
_cfg = Config.load()
TS = f"http://{_cfg.consent_host}:{_cfg.daemon_port}"
c = httpx.Client(timeout=120, headers=agent_headers())


def act(op, **a):
    r = c.post(f"{D}/act", json={"op": op, "args": a})
    return r.status_code, r.json()


def gate():
    out = []
    code, body = act("snapshot")
    out.append(f"agent /act snapshot without consent -> {code} {body.get('error')}")
    r = c.get(f"{TS}/consent")
    out.append(f"Mac GET /consent -> {r.status_code} {r.text[:40]}")
    r = c.post(f"{TS}/consent/allow", data={"minutes": "30", "n": "guess"})
    out.append(f"Mac POST /consent/allow -> {r.status_code} {r.text[:40]}")
    r = c.post(f"{D}/session/request", json={"reason": "consent test", "minutes": 10}).json()
    out.append(f"agent /session/request -> {r['state']} {r['consent_url']}")
    r = c.get(f"{D}/session/wait?secs=2").json()
    out.append(f"agent /session/wait 2 s -> {r}")
    return out


def phone_flow():
    out = []
    r = c.post(f"{D}/session/request", json={"reason": "consent test from the phone", "minutes": 10}).json()
    out.append(f"request -> {r['state']}")
    st = c.get(f"{D}/status").json()
    base = st["wda"]
    sid = httpx.get(f"{base}/status").json()["sessionId"]
    act("snapshot")
    httpx.post(f"{base}/session/{sid}/url", json={"url": r["consent_url"]}, timeout=60)
    time.sleep(3)
    code, body = act("snapshot")
    out.append("page: " + " | ".join(body["result"].splitlines()[:8]))
    code, body = act("tap", label="Allow for 10 min")
    time.sleep(1.5)
    st = c.get(f"{D}/status").json()
    out.append(f"after Allow: consent_until={st['consent_until']} log={st.get('consent_log', [])[-1:]}")
    code, body = act("snapshot")
    out.append("page: " + " | ".join(body["result"].splitlines()[:4]))
    httpx.post(f"{base}/session/{sid}/url", json={"url": r["consent_url"]}, timeout=60)
    time.sleep(3)
    act("snapshot")
    act("tap", label="Stop agent now", observe=False)
    time.sleep(8)
    st = c.get(f"{D}/status").json()
    out.append(f"after Stop: runner={st['runner']} consent_until={st['consent_until']} log={st.get('consent_log', [])[-1:]}")
    code, body = act("probe")
    out.append(f"probe after Stop: {body.get('result')}")
    return out


if __name__ == "__main__":
    lines = gate() if sys.argv[1] == "gate" else phone_flow()
    print("\n".join(lines))
